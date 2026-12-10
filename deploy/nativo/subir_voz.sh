#!/usr/bin/env bash
# Sobe o SERVIDOR DE STT da voz (fase 1, só transcrição) no MODO NATIVO (venv-voz, sem Docker).
#
# python -m accessos_agente.voz.servidor: faster-whisper (STT_MODELO, padrão
# large-v3-turbo; CPU int8 por padrão) escutando SÓ no unix socket STT_SOCKET
# (padrão ASSISTANT_DATA_DIR/run/voz/stt.sock, permissão 0600; 0660 com
# STT_SOCKET_GRUPO). Nenhuma porta TCP. O agente conversa com ele pelo socket
# (docs/PROTOCOLO_AGENTE.md §11) e só declara "voz" no hello com o health ok.
#
# Ordem (falha fechada):
#   1. recusa se já houver um STT rodando (--recriar para antes o atual) ou uma
#      violação registrada em run/voz.violacao (--violacao-conferida);
#   2. confere o venv-voz (faster-whisper, av, numpy);
#   3. GPU: STT_DEVICE=cpu (padrão) -> CUDA_VISIBLE_DEVICES vazio, GPU nenhuma.
#      STT_DEVICE=cuda -> só STT_GPU_UUID, nunca a GPU 0 nem GPU_PROIBIDA_UUID. A GPU
#      pode ser a do vLLM (ordem fixa: o vLLM sobe antes): nela só se aceitam os
#      processos da sessão do vLLM; qualquer outro processo aborta;
#   4. lança em segundo plano com CPUs no NUMA1 (VOZ_CPUSET), nice/ionice leves e
#      limite de memória (VOZ_MEM_LIMIT); PID em run/voz.pid, log em logs/voz.log;
#   5. vigia de GPU com o papel "voz" logo depois do lançamento (cuda: só
#      STT_GPU_UUID; cpu: qualquer GPU é violação);
#   6. espera o health no socket (a 1ª subida baixa o modelo para o cache em
#      ASSISTANT_DATA_DIR e pode levar minutos);
#   7. confere a permissão do socket, que a sessão não escuta porta nenhuma e a GPU por PID.
#
# Depois: STT_HABILITADO=1 no deploy/.env e deploy/nativo/subir_agente.sh --recriar.
#
# Uso:
#   deploy/nativo/subir_voz.sh                  # primeira subida
#   deploy/nativo/subir_voz.sh --recriar        # para o atual e sobe com o .env atual
#   deploy/nativo/subir_voz.sh --timeout 900    # espera do health (s; padrão 600)
#   deploy/nativo/subir_voz.sh --violacao-conferida
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"

RECRIAR=0
TIMEOUT=600
VIOLACAO_CONFERIDA=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --recriar) RECRIAR=1; shift ;;
    --timeout) [[ $# -ge 2 ]] || abortar "--timeout exige um valor."; TIMEOUT="$2"; shift 2 ;;
    --violacao-conferida) VIOLACAO_CONFERIDA=1; shift ;;
    -h|--help) sed -n '2,32p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) abortar "Argumento desconhecido: $1" ;;
  esac
done
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || abortar "--timeout inválido."
nativo_exigir_preparado

ARQ_PID="${N_RUN}/voz.pid"
ARQ_STATUS="${N_RUN}/voz.status"
ARQ_INFO="${N_RUN}/voz.info"
LOG="${N_LOGS}/voz.log"
PY_VOZ="${VENV_VOZ}/bin/python"
AGENT_DIR="${REPO_DIR}/agent"

if nativo_vivo voz; then
  if (( RECRIAR )); then
    "${NATIVO_DIR}/parar_voz.sh"
  else
    abortar "Já há um STT rodando (PID $(tr -dc '0-9' < "$ARQ_PID")). Use --recriar para trocar."
  fi
fi
conferir_violacao_anterior voz "$VIOLACAO_CONFERIDA"

[[ -x "$PY_VOZ" ]] || abortar "venv-voz não instalado. Rode: deploy/nativo/instalar.sh voz"
"$PY_VOZ" -I -c 'import faster_whisper, av, numpy' 2>/dev/null \
  || abortar "venv-voz sem faster-whisper/av/numpy. Rode: deploy/nativo/instalar.sh voz"

# Socket no disco de dados (o servidor cria o diretório 0700/0750 e recusa link simbólico).
export STT_SOCKET="${STT_SOCKET:-${DADOS}/run/voz/stt.sock}"
[[ "$STT_SOCKET" == /* ]] || abortar "STT_SOCKET precisa ser absoluto."
(( ${#STT_SOCKET} <= 100 )) || abortar "STT_SOCKET longo demais (${#STT_SOCKET} > 100 bytes; limite do unix socket)."
if mesmo_fs_da_raiz "$(existente_mais_proximo "$(dirname "$STT_SOCKET")")"; then
  abortar "STT_SOCKET (${STT_SOCKET}) no disco do sistema: use um caminho dentro de ${DADOS}."
fi
if [[ -n "${STT_SOCKET_GRUPO:-}" ]]; then
  getent group "$STT_SOCKET_GRUPO" >/dev/null || abortar "STT_SOCKET_GRUPO=${STT_SOCKET_GRUPO} não existe."
  id -nG | tr ' ' '\n' | grep -qx -- "$STT_SOCKET_GRUPO" || abortar "$(id -un) não está no grupo ${STT_SOCKET_GRUPO}."
fi
export STT_DEVICE="${STT_DEVICE:-cpu}" STT_MODELO="${STT_MODELO:-large-v3-turbo}"
export PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# Regra da casa: GPU 0 (FindFace) antes de qualquer subida.
if command -v nvidia-smi >/dev/null 2>&1; then
  info "GPU 0 antes: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null || echo '?')"
fi

# 3. GPU.
GPU_PERMITIDAS=""
case "$STT_DEVICE" in
  cpu)
    export CUDA_VISIBLE_DEVICES=""
    unset NVIDIA_VISIBLE_DEVICES ROCR_VISIBLE_DEVICES HIP_VISIBLE_DEVICES GPU_DEVICE_ORDINAL
    GPU_MODO="nenhuma (STT_DEVICE=cpu)"
    ;;
  cuda)
    e_placeholder "${STT_GPU_UUID:-}" && abortar "STT_DEVICE=cuda exige STT_GPU_UUID no .env (UUID de nvidia-smi -L; nunca a GPU 0)."
    [[ "$STT_GPU_UUID" =~ $FORMATO_UUID_GPU ]] || abortar "STT_GPU_UUID não tem formato de UUID de GPU."
    GPU_VLLM=""
    if nativo_vivo vllm; then
      GPU_VLLM="$(sed -n 's/^VLLM_GPU_UUID=//p' "${N_RUN}/vllm.info" 2>/dev/null | tail -1)"
    fi
    if [[ -n "$GPU_VLLM" && "${GPU_VLLM,,}" == "${STT_GPU_UUID,,}" ]]; then
      # GPU compartilhada com o vLLM da própria stack: as mesmas checagens da guarda,
      # aceitando só os processos da sessão do vLLM.
      e_placeholder "${GPU_PROIBIDA_UUID:-}" && abortar "GPU_PROIBIDA_UUID não está preenchido no .env."
      gpus="$(nvidia-smi --query-gpu=index,uuid --format=csv,noheader)" || abortar "nvidia-smi falhou."
      uuid0="$(awk -F', *' '$1 == "0" {print $2}' <<< "$gpus")"
      [[ -n "$uuid0" && "${STT_GPU_UUID,,}" != "${uuid0,,}" ]] || abortar "STT_GPU_UUID é a GPU de índice 0 (FindFace). Abortado."
      [[ "${STT_GPU_UUID,,}" != "${GPU_PROIBIDA_UUID,,}" ]] || abortar "STT_GPU_UUID é a GPU PROIBIDA. Abortado."
      vllm_pids="$(pids_da_sessao "$(tr -dc '0-9' < "${N_RUN}/vllm.pid")")"
      apps="$(nvidia-smi --query-compute-apps=gpu_uuid,pid --format=csv,noheader,nounits)" || abortar "nvidia-smi --query-compute-apps falhou."
      while IFS= read -r linha; do
        [[ -z "$linha" ]] && continue
        u="$(awk -F', *' '{print tolower($1)}' <<< "$linha")"; p="$(awk -F', *' '{print $2}' <<< "$linha")"
        [[ "$u" == "${STT_GPU_UUID,,}" ]] || continue
        grep -qx -- "$p" <<< "$vllm_pids" || abortar "A GPU ${STT_GPU_UUID} tem o processo ${p}, que não é do vLLM do assistente. Abortado."
      done <<< "$apps"
      export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES="$STT_GPU_UUID"
      unset NVIDIA_VISIBLE_DEVICES ROCR_VISIBLE_DEVICES HIP_VISIBLE_DEVICES GPU_DEVICE_ORDINAL
      ok "[guarda voz] GPU ${STT_GPU_UUID} compartilhada só com o vLLM do assistente."
    else
      [[ -z "$GPU_VLLM" ]] && aviso "vLLM nativo não está rodando: a ordem recomendada é subir_vllm.sh antes do STT na GPU."
      gpu_guard_antes voz "$STT_GPU_UUID"
    fi
    GPU_PERMITIDAS="$STT_GPU_UUID"
    GPU_MODO="${STT_GPU_UUID} (STT_DEVICE=cuda)"
    ;;
  *) abortar "STT_DEVICE=${STT_DEVICE} inválido (cpu ou cuda)." ;;
esac

# 4. Lançamento.
numa_prefixo "${VOZ_CPUSET:-16-31,48-63}" "${VOZ_CPUSET_MEMS:-1}" preferido
memoria_prefixo voz "${VOZ_MEM_LIMIT:-6g}"
# shellcheck disable=SC2016  # $1/$2 expandem no bash filho
CMD=("${NUMA_PREFIXO[@]}" nice -n "${NATIVO_NICE:-5}" ionice -c2 -n7 bash -c 'cd "$1" && exec "$2" -s -B -u -m accessos_agente.voz.servidor' _ "$AGENT_DIR" "$PY_VOZ")
info "STT ${STT_MODELO} | CPU: ${NUMA_MODO} | memória: ${MEM_MODO} | GPU: ${GPU_MODO} | socket: ${STT_SOCKET}"
cd "$N_RUN"
SESSAO_PID=""
trap_interrupcao voz "$ARQ_PID"
lancar_segundo_plano voz "$ARQ_PID" "$LOG" "$ARQ_STATUS" "${CMD[@]}"
PID="$LANCADO_PID"
# shellcheck disable=SC2034  # lida por interrompido_durante_subida (ambiente.sh)
SESSAO_PID="$PID"
abortar_matando() {
  parar_vigia voz
  matar_sessao "$PID" 15 || true
  rm -f -- "$ARQ_PID"
  abortar "$1"
}

# 5. Vigia (papel "voz"): com nvidia-smi no host, sempre; sem ele, só faz sentido no CPU.
if command -v nvidia-smi >/dev/null 2>&1; then
  iniciar_vigia voz "$PID" "$GPU_PERMITIDAS" \
    || abortar_matando "A vigia de GPU não pôde ser iniciada: STT parado (falha fechada)."
elif [[ "$STT_DEVICE" == "cuda" ]]; then
  abortar_matando "STT_DEVICE=cuda sem nvidia-smi: não dá para vigiar a GPU."
else
  aviso "Sem nvidia-smi: STT no CPU sem vigia de GPU (limite de memória: ${MEM_MODO})."
fi
{
  echo "PID=${PID}"
  echo "INICIO=$(date -Iseconds)"
  echo "STT_MODELO=${STT_MODELO}"
  echo "STT_DEVICE=${STT_DEVICE}"
  echo "STT_GPU_UUID=${GPU_PERMITIDAS}"
  echo "STT_SOCKET=${STT_SOCKET}"
  echo "NUMA=${NUMA_MODO}"
  echo "MEMORIA=${MEM_MODO}"
  echo "LOG=${LOG}"
} > "$ARQ_INFO"
info "STT lançado (sessão ${PID}); log: ${LOG}"

# 6. Espera o health (o socket só aparece depois de o modelo carregar e aquecer).
pronto=0
for (( t = 0; t < TIMEOUT; t += 2 )); do
  if (cd "$AGENT_DIR" && "$PY_VOZ" -s -B -m accessos_agente.voz.servidor saude > "${N_TMP}/voz-saude.json" 2>/dev/null); then
    pronto=1; break
  fi
  if ! kill -0 "$PID" 2>/dev/null; then
    parar_vigia voz
    [[ -f "${N_RUN}/voz.violacao" ]] && abortar "A vigia matou o STT durante a subida: $(cat "${N_RUN}/voz.violacao"). Log: ${N_LOGS}/vigia-voz.log"
    tail -n 20 "$LOG" >&2 || true
    abortar "O STT saiu durante a subida (status $(cat "$ARQ_STATUS" 2>/dev/null || echo '?'))."
  fi
  sleep 2
done
(( pronto )) || abortar_matando "STT sem health em ${TIMEOUT}s (log: ${LOG}). Processo parado."
ok "STT pronto: $(cat "${N_TMP}/voz-saude.json")"

# 7. Conferências finais.
modo_sock="$(stat -c %a "$STT_SOCKET" 2>/dev/null || echo '?')"
esperado="600"; [[ -n "${STT_SOCKET_GRUPO:-}" ]] && esperado="660"
[[ "$modo_sock" == "$esperado" ]] || abortar_matando "Socket ${STT_SOCKET} com permissão ${modo_sock} (esperado ${esperado}). STT parado."
if command -v ss >/dev/null 2>&1; then
  for p in $(pids_da_sessao "$PID"); do
    if ss -Hltnp 2>/dev/null | grep -q "pid=${p},"; then
      abortar_matando "O STT abriu uma porta TCP de escuta (não deveria). STT parado."
    fi
  done
fi
if command -v nvidia-smi >/dev/null 2>&1; then
  rc=0
  gpu_conferir_sessao "$PID" "$GPU_PERMITIDAS" || rc=$?
  if (( rc == 2 )); then
    printf '%s violação de GPU na conferência final (sessão %s)\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$PID" > "${N_RUN}/voz.violacao"
    abortar_matando "VIOLAÇÃO: o STT apareceu fora de '${GPU_PERMITIDAS:-nenhuma GPU}'. Processo MORTO."
  fi
  info "GPU 0 depois: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null || echo '?')"
fi
trap - INT HUP TERM
ok "STT no ar: socket ${STT_SOCKET} (${modo_sock}), sem porta TCP, GPU: ${GPU_MODO}."
if [[ "${STT_HABILITADO:-0}" == "1" ]]; then
  info "Para o agente declarar \"voz\" no hello: deploy/nativo/subir_agente.sh --recriar (se ele já estava no ar)."
else
  info "STT_HABILITADO não é 1 no .env: o agente não vai declarar \"voz\". Ligue e rode deploy/nativo/subir_agente.sh --recriar."
fi
