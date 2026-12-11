#!/usr/bin/env bash
# Estado do modo nativo do AccessOS Assistant (só leitura).
#   - vLLM: PID, processos da sessão, /health, /v1/models, vigia, violações;
#   - GPU por PID: em que GPU cada processo do assistente aparece (e a GPU 0);
#   - treino: PID e GPU, se houver um em execução;
#   - voz (STT): PID, GPU, vigia, health e permissão do socket, depois da 1ª subir_voz.sh;
#   - fala (TTS, principal e reserva): PID, GPU, vigia, saude, motor e socket, depois da 1ª
#     subir_fala.sh, e se o último hello do agente levou o recurso "fala";
#   - disco: espaço livre em / e no disco de ASSISTANT_DATA_DIR, tamanhos de
#     logs, venvs, modelo e caches, e caches conhecidos no disco do sistema
#     alterados depois da instalação (deve sair vazio).
#
# Funciona com qualquer MODO_EXECUCAO no .env (só lê estado).
#
# Uso: deploy/nativo/status.sh
set -euo pipefail

# shellcheck disable=SC2034  # lida por ambiente.sh
NATIVO_ACEITA_QUALQUER_MODO=1
# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
exigir_comando curl
nativo_exigir_preparado

URL="$(vllm_url)"
mapfile -t AUTH < <(curl_auth_args)
APPS=""
if command -v nvidia-smi >/dev/null 2>&1; then
  APPS="$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits 2>/dev/null || echo ERRO)"
  GPUS="$(nvidia-smi --query-gpu=index,uuid,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || true)"
else
  GPUS=""
fi
indice_da_gpu() { awk -F', *' -v u="${1,,}" 'tolower($2) == u {print $1}' <<< "$GPUS"; }

# $1 = papel; $2 = arquivo de PID.
mostrar_processo() {
  local papel="$1" arq="$2" pid pids linhas parar religar
  parar="deploy/nativo/parar_${papel}.sh"
  case "$papel" in
    vllm) religar="deploy/nativo/subir_vllm.sh --so-vigia" ;;
    voz) religar="deploy/nativo/subir_voz.sh --recriar" ;;
    fala) religar="deploy/nativo/subir_fala.sh principal --recriar"; parar="deploy/nativo/parar_fala.sh principal" ;;
    fala-reserva) religar="deploy/nativo/subir_fala.sh reserva --recriar"; parar="deploy/nativo/parar_fala.sh reserva" ;;
    *) religar="deploy/nativo/treinar.sh vigia" ;;
  esac
  echo "-- ${papel} --"
  [[ -f "${N_RUN}/${papel}.violacao" ]] && falha "   VIOLAÇÃO registrada: $(cat "${N_RUN}/${papel}.violacao") (a próxima subida exige --violacao-conferida)"
  if [[ ! -f "$arq" ]]; then echo "   não registrado (${arq})"; return 1; fi
  pid="$(tr -dc '0-9' < "$arq")"
  if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
    echo "   PID ${pid:-?} NÃO está rodando (último código de saída: $(cat "${N_RUN}/${papel}.status" 2>/dev/null || echo '?'))"
    return 1
  fi
  if ! pid_e_nosso "$pid" "$papel"; then
    echo "   PID ${pid} de ${arq} está vivo, mas NÃO é o ${papel} do assistente (PID reaproveitado, ex.: depois de um reboot); o próximo subir/parar limpa o arquivo."
    return 1
  fi
  pids="$(pids_da_sessao "$pid")"
  echo "   PID ${pid} (sessão com $(grep -c . <<< "$pids") processo(s)); desde $(ps -o lstart= -p "$pid" 2>/dev/null)"
  ps -o pid=,rss=,pcpu=,psr=,cmd= -p "$(paste -sd, - <<< "$pids")" 2>/dev/null \
    | awk '{printf "      pid=%s rss=%.1fGB cpu=%s%% núcleo=%s ", $1, $2/1048576, $3, $4; $1=$2=$3=$4=""; print substr($0, 1, 110)}'
  echo "   PSS somado da sessão: $(( $(pss_da_sessao_kib "$pid") / 1024 )) MiB"
  if [[ "$APPS" == "ERRO" ]]; then
    echo "   GPU por PID: nvidia-smi falhou"
  elif [[ -n "$GPUS" ]]; then
    linhas="$(awk -F', *' 'NR == FNR {p[$1] = 1; next} ($2 in p)' <(printf '%s\n' "$pids") <(printf '%s\n' "$APPS"))"
    if [[ -z "$linhas" ]]; then
      echo "   GPU por PID: nenhum processo da sessão em nvidia-smi (ainda carregando?)"
    else
      while IFS= read -r l; do
        u="$(awk -F', *' '{print $1}' <<< "$l")"
        echo "   GPU por PID: pid=$(awk -F', *' '{print $2}' <<< "$l") na GPU $(indice_da_gpu "$u") ${u} ($(awk -F', *' '{print $4}' <<< "$l") MiB)"
        if [[ "$(indice_da_gpu "$u")" == "0" ]]; then falha "   PROCESSO DO ASSISTENTE NA GPU 0! Pare já: ${parar}"; fi
      done <<< "$linhas"
    fi
  fi
  if vigia_ativa "$papel"; then
    echo "   vigia de GPU: ativa (${N_LOGS}/vigia-${papel}.log)"
  else
    aviso "   vigia de GPU de ${papel} NÃO está rodando. Religue: ${religar} (ou pare: ${parar})"
  fi
  echo "   parar: ${parar}"
  return 0
}

echo "== Estado do modo nativo ($(date '+%Y-%m-%d %H:%M:%S')) =="
if mostrar_processo vllm "${N_RUN}/vllm.pid"; then
  if curl -fsS --max-time 5 "${URL}/health" >/dev/null 2>&1; then
    echo "   /health: OK (${URL})"
    curl -fsS --max-time 10 "${AUTH[@]}" "${URL}/v1/models" 2>/dev/null | "$PY_HOST" -I -c '
import json, sys
for m in json.load(sys.stdin).get("data", []):
    print("   /v1/models: %-28s parent=%s max_model_len=%s" % (m["id"], m.get("parent"), m.get("max_model_len")))
' || echo "   /v1/models: falhou"
  else
    echo "   /health: sem resposta em ${URL} (subindo ou com erro; veja ${N_LOGS}/vllm.log)"
  fi
  [[ -f "${N_RUN}/vllm.info" ]] && sed 's/^/   info: /' "${N_RUN}/vllm.info" | grep -E 'INICIO|LOGGING|LORA_NAME|ADAPTADOR|NUMA|MEMORIA'
fi
mostrar_processo treino "${N_RUN}/treino.pid" || true
# STT da voz (fase 1): só aparece depois da primeira subir_voz.sh.
if [[ -f "${N_RUN}/voz.info" || -f "${N_RUN}/voz.pid" ]] && mostrar_processo voz "${N_RUN}/voz.pid"; then
  sock="$(sed -n 's/^STT_SOCKET=//p' "${N_RUN}/voz.info" 2>/dev/null | tail -1) || true)"
  if [[ -n "$sock" ]] && saude="$(cd "${REPO_DIR}/agent" && STT_SOCKET="$sock" "$PY_HOST" -s -B -m accessos_agente.voz.servidor saude 2>/dev/null)"; then
    echo "   health: OK ${saude}"
  else
    echo "   health: sem resposta em ${sock:-?} (carregando o modelo ou com erro; veja ${N_LOGS}/voz.log)"
  fi
  [[ -n "$sock" && -S "$sock" ]] && echo "   socket: ${sock} ($(stat -c '%a %U:%G' "$sock" 2>/dev/null))"
  [[ -f "${N_RUN}/voz.info" ]] && sed 's/^/   info: /' "${N_RUN}/voz.info" | grep -E 'INICIO|STT_MODELO|STT_DEVICE|STT_GPU|NUMA|MEMORIA'
fi

# Fala (fase 3): cada papel só aparece depois da primeira subir_fala.sh.
fala_vista=0
for papel_fala in principal reserva; do
  arq_papel="fala"; [[ "$papel_fala" == "reserva" ]] && arq_papel="fala-reserva"
  [[ -f "${N_RUN}/${arq_papel}.info" || -f "${N_RUN}/${arq_papel}.pid" ]] || continue
  fala_vista=1
  mostrar_processo "$arq_papel" "${N_RUN}/${arq_papel}.pid" || continue
  sock="$(sed -n 's/^FALA_SOCKET=//p' "${N_RUN}/${arq_papel}.info" 2>/dev/null | tail -1 || true)"
  if [[ -n "$sock" ]] && saude="$(cd "${REPO_DIR}/agent" && FALA_SOCKET="$sock" FALA_SOCKET_RESERVA="$sock" "$PY_HOST" -s -B -m accessos_agente.voz.servidor_fala saude --papel "$papel_fala" 2>/dev/null)"; then
    echo "   saude: OK ${saude}"
  else
    echo "   saude: sem resposta em ${sock:-?} (carregando/aquecendo o modelo ou com erro; veja ${N_LOGS}/${arq_papel}.log)"
  fi
  [[ -n "$sock" && -S "$sock" ]] && echo "   socket: ${sock} ($(stat -c '%a %U:%G' "$sock" 2>/dev/null))"
  [[ -f "${N_RUN}/${arq_papel}.info" ]] && sed 's/^/   info: /' "${N_RUN}/${arq_papel}.info" | grep -E 'INICIO|FALA_MOTOR|FALA_GPU|NUMA|MEMORIA'
done
if (( fala_vista )); then
  # O recurso só entra no hello: TTS que subiu depois do agente fica de fora até subir_agente.sh --recriar.
  hello="$(grep -h "hello aceito" "${N_LOGS}"/agente.log 2>/dev/null | tail -1 || true)"
  if [[ -z "$hello" ]]; then
    echo "   agente: nenhum \"hello aceito\" em ${N_LOGS}/agente.log"
  elif grep -q "'fala'" <<< "$hello"; then
    echo "   agente: o último hello aceito levou o recurso \"fala\""
  else
    aviso "   agente: o último hello aceito NÃO levou \"fala\" (FALA_HABILITADO=0 ou servidor de fala fora na hora): a fala entra no próximo hello (deploy/nativo/subir_agente.sh --recriar)."
  fi
fi

echo "-- GPUs --"
if [[ -n "$GPUS" ]]; then
  awk -F', *' '{printf "   GPU %s %s  %s/%s MiB  util %s%%\n", $1, $2, $3, $4, $5}' <<< "$GPUS"
  u0="$(awk -F', *' '$1 == "0" {print $2}' <<< "$GPUS")"
  echo "   GPU 0 (FindFace, proibida): $(grep -ciF -- "$u0" <<< "$APPS" || true) processo(s) de computação"
else
  echo "   nvidia-smi indisponível"
fi

echo "-- Disco --"
df -P -h / "$DADOS" | awk 'NR == 1 {next} {printf "   %-22s %-28s livre %-6s usado %s\n", $6, $1, $4, $5}'
alerta="${PREFLIGHT_ALERTA_RAIZ_GB:-15}"
livre_raiz="$(df -P -B1G / | awk 'NR == 2 {print $4}')"
(( livre_raiz < alerta )) && aviso "   Disco do sistema com ${livre_raiz} GB livres (< ${alerta} GB): a produção está enchendo o disco; o assistente não grava lá."
du -sh "$N_LOGS" "$N_VENVS" "$N_MODELS" "$N_CACHE" "$N_TREINO" 2>/dev/null | awk '{printf "   %-8s %s\n", $1, $2}'
for l in "$N_LOGS"/vllm.log* "$N_LOGS"/treino*.log* "$N_LOGS"/voz.log* "$N_LOGS"/fala*.log* "$N_LOGS"/vigia-*.log; do
  [[ -e "$l" ]] && printf '   log %-8s %s\n' "$(du -shL "$l" 2>/dev/null | awk '{print $1}')" "$l"
done
vaz="$(verificar_vazamentos)"
if [[ -n "$vaz" ]]; then
  aviso "Caches no disco do sistema alterados depois da instalação (confira se foi o assistente):"
  printf '        %s\n' "$vaz"
else
  ok "Nenhum cache conhecido no disco do sistema foi alterado depois da instalação."
fi
