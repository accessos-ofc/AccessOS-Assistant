#!/usr/bin/env bash
# Sobe o vLLM do AccessOS Assistant no MODO NATIVO (venv-vllm, sem Docker).
#
# Ordem (falha fechada em qualquer passo):
#   1. recusa se já houver um vLLM nativo rodando (--recriar para antes o atual);
#   2. preflight (deploy/scripts/preflight.sh vllm, MODO_EXECUCAO=nativo);
#   3. guarda de GPU: VLLM_GPU_UUID livre, não é a GPU 0 nem GPU_PROIBIDA_UUID;
#      CUDA_VISIBLE_DEVICES=<UUID> e CUDA_DEVICE_ORDER=PCI_BUS_ID;
#   4. "vllm serve" com os MESMOS argumentos do container (vllm/argumentos.sh), mas
#      em --host 127.0.0.1 --port VLLM_HOST_PORT, CPUs no NUMA1 (numactl ou
#      taskset), nice/ionice leves, limite de memória (cgroup do usuário ou vigia),
#      em segundo plano (setsid + nohup), offline (HF_HUB_OFFLINE=1);
#      PID em ASSISTANT_DATA_DIR/run/vllm.pid, log em ASSISTANT_DATA_DIR/logs/vllm.log (rotacionado);
#   5. inicia a vigia contínua (vigia_gpu.sh) LOGO depois do lançamento: se o
#      script for interrompido (Ctrl+C, queda do SSH) durante a espera, o vLLM
#      segue vigiado; antes de a vigia subir, uma interrupção mata a sessão;
#   6. enquanto espera /health, confere também por PID que a sessão só aparece
#      na GPU do vLLM (nunca na GPU 0); se aparecer em outra, mata e aborta;
#   7. no fim confere com "ss" que nenhum processo da sessão escuta fora do
#      loopback (127.0.0.1/::1); se escutar, mata e aborta.
#
# Uso:
#   deploy/nativo/subir_vllm.sh                 # primeira subida
#   deploy/nativo/subir_vllm.sh --recriar       # para o atual e sobe com o .env atual
#   deploy/nativo/subir_vllm.sh --timeout 1800  # espera de /health (s)
#   deploy/nativo/subir_vllm.sh --violacao-conferida   # depois de investigar uma VIOLAÇÃO registrada
#   deploy/nativo/subir_vllm.sh --so-vigia      # só religa a vigia do vLLM que já está rodando
#   ENV_FILES=.env:perfis/l4-emula-rtx4000ada.env deploy/nativo/subir_vllm.sh --recriar
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
# shellcheck source=../vllm/argumentos.sh
source "${DEPLOY_DIR}/vllm/argumentos.sh"
exigir_comando curl
exigir_comando nvidia-smi

RECRIAR=0
TIMEOUT=1200
VIOLACAO_CONFERIDA=0
SO_VIGIA=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --recriar) RECRIAR=1; shift ;;
    --timeout) [[ $# -ge 2 ]] || abortar "--timeout exige um valor."; TIMEOUT="$2"; shift 2 ;;
    --violacao-conferida) VIOLACAO_CONFERIDA=1; shift ;;
    --so-vigia) SO_VIGIA=1; shift ;;
    -h|--help) sed -n '2,32p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) abortar "Argumento desconhecido: $1" ;;
  esac
done
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || abortar "--timeout inválido."
nativo_exigir_preparado

ARQ_PID="${N_RUN}/vllm.pid"
ARQ_STATUS="${N_RUN}/vllm.status"
ARQ_INFO="${N_RUN}/vllm.info"
LOG="${N_LOGS}/vllm.log"
PORTA="${VLLM_HOST_PORT:-8000}"

# --so-vigia: religa a vigia de um vLLM nativo que ficou sem ela (status.sh avisa),
# com a GPU e o limite de memória gravados na subida (run/vllm.info), não os do .env atual.
if (( SO_VIGIA )); then
  vllm_nativo_vivo || abortar "Nenhum vLLM nativo rodando: não há o que vigiar."
  PID="$(tr -dc '0-9' < "$ARQ_PID")"
  vigia_ativa vllm && { ok "A vigia do vLLM já está ativa."; exit 0; }
  gpu_info="$(sed -n 's/^VLLM_GPU_UUID=//p' "$ARQ_INFO" 2>/dev/null | tail -1)"
  lim_info="$(sed -n 's/^MEM_VIGIA_BYTES=//p' "$ARQ_INFO" 2>/dev/null | tail -1)"
  [[ "$gpu_info" =~ $FORMATO_UUID_GPU ]] || abortar "${ARQ_INFO} sem VLLM_GPU_UUID válido: pare e suba de novo (deploy/nativo/subir_vllm.sh --recriar)."
  [[ "$lim_info" =~ ^[0-9]+$ ]] || lim_info=0
  NATIVO_VIGIA=1 iniciar_vigia vllm "$PID" "$gpu_info" "$lim_info" \
    || abortar "A vigia não subiu; o vLLM continua sem vigia. Pare-o: deploy/nativo/parar_vllm.sh"
  exit 0
fi

# Uma VIOLAÇÃO registrada na execução anterior não é apagada sem o operador conferir.
conferir_violacao_anterior vllm "$VIOLACAO_CONFERIDA"

# 1. Um só vLLM nativo por vez.
if vllm_nativo_vivo; then
  if (( RECRIAR )); then
    info "vLLM nativo em execução; parando antes de recriar..."
    "${NATIVO_DIR}/parar_vllm.sh"
  else
    abortar "Já existe um vLLM nativo rodando (PID $(cat "$ARQ_PID")). Para recriar com o .env atual: deploy/nativo/subir_vllm.sh --recriar"
  fi
fi
# 2. Preflight (mesmo .env/ENV_FILES).
"${DEPLOY_DIR}/scripts/preflight.sh" vllm || abortar "Preflight reprovado. Nada foi iniciado."

# Pré-requisitos locais.
[[ -x "${VENV_VLLM}/bin/vllm" ]] || abortar "venv-vllm não instalado (${VENV_VLLM}). Rode: deploy/nativo/instalar.sh vllm"
[[ -f "${MODELO_DIR}/config.json" ]] || abortar "Modelo ausente em ${MODELO_DIR}. Rode: deploy/nativo/baixar_modelo.sh"
rev_local="$(cat "${MODELO_DIR}/.accessos-revision" 2>/dev/null || true)"
[[ "$rev_local" == "${BASE_MODEL_REVISION:-}" ]] \
  || abortar "Revisão do modelo em disco ('${rev_local}') difere de BASE_MODEL_REVISION ('${BASE_MODEL_REVISION:-}')."

# 3. Guarda de GPU (exporta CUDA_VISIBLE_DEVICES=<UUID>).
e_placeholder "${VLLM_GPU_UUID:-}" && abortar "VLLM_GPU_UUID não está preenchido no .env."
gpu_guard_antes vllm "$VLLM_GPU_UUID"
GPU0_ANTES="$(gpu0_qtd_processos)" || abortar "nvidia-smi falhou ao ler a GPU 0."
info "GPU 0 antes: ${GPU0_ANTES} processo(s)."

# 4. Argumentos (iguais aos do container, exceto host/porta e caminhos do host).
# montar_args_vllm recusa VLLM_EXTRA_ARGS que mude --host/--port/--uds/--config:
# no modo nativo o --host 127.0.0.1 é a única barreira (não há publicação de porta).
montar_args_vllm "$MODELO_DIR" 127.0.0.1 "$PORTA" "$ADAPTERS_ABS" \
  || abortar "VLLM_EXTRA_ARGS inválido (veja a mensagem acima). Nada foi iniciado."
if [[ -n "$VLLM_ADAPTADOR_DIR" ]]; then
  info "Adaptador LoRA: ${LORA_NAME:-accessos-lora-v1} <- ${VLLM_ADAPTADOR_DIR}"
else
  info "Nenhum adaptador em ${ADAPTERS_ABS}/${LORA_ADAPTER_VERSION:-v1}; subindo só o modelo base."
fi
numa_prefixo "${VLLM_CPUSET:-16-31,48-63}" "${VLLM_CPUSET_MEMS:-1}" preferido
memoria_prefixo vllm "${VLLM_MEM_LIMIT:-48g}"
info "CPU/NUMA: ${NUMA_MODO}"
info "Memória: ${MEM_MODO}"

# Ambiente só do processo do vLLM (offline: nenhum acesso ao Hugging Face em execução).
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export VLLM_ALLOW_RUNTIME_LORA_UPDATING="${VLLM_ALLOW_RUNTIME_LORA_UPDATING:-0}"
export VLLM_LOGGING_LEVEL="${VLLM_LOGGING_LEVEL:-INFO}"
# A chave (opcional) vai pelo ambiente (o vLLM lê VLLM_API_KEY), nunca na linha de comando.
if [[ -n "${VLLM_API_KEY:-}" ]]; then export VLLM_API_KEY; else unset VLLM_API_KEY; fi
unset HF_TOKEN
# bin/ do venv no PATH: o FlashInfer sem os kernels pré-compilados procura
# "ninja" no PATH (vllm/utils/flashinfer.py::has_flashinfer).
export PATH="${VENV_VLLM}/bin:${PATH}"

CMD=("${NUMA_PREFIXO[@]}" nice -n "${NATIVO_NICE:-5}" ionice -c2 -n7 "${VENV_VLLM}/bin/vllm" serve "${VLLM_ARGS[@]}")
info "vllm serve ${VLLM_ARGS[*]}"
# Diretório de trabalho do processo no disco de dados (core dump já zerado em ambiente.sh).
cd "$N_RUN"
# Interrupção (Ctrl+C, SIGHUP da queda do SSH, SIGTERM) daqui em diante: sem
# vigia ativa a sessão é morta; com vigia, o vLLM segue vigiado.
SESSAO_PID=""
trap_interrupcao vllm "$ARQ_PID"
lancar_segundo_plano vllm "$ARQ_PID" "$LOG" "$ARQ_STATUS" "${CMD[@]}"
PID="$LANCADO_PID"
# shellcheck disable=SC2034  # lida por interrompido_durante_subida (ambiente.sh)
SESSAO_PID="$PID"
# Aborta matando a sessão (a vigia sai antes, para não registrar o encerramento como violação).
abortar_matando() {
  local msg="$1" espera="${2:-15}"
  parar_vigia vllm
  matar_sessao "$PID" "$espera" || true
  rm -f -- "$ARQ_PID"
  abortar "$msg"
}
# 5. Vigia contínua já agora (o vigia_gpu.sh tolera o processo ainda fora da GPU).
iniciar_vigia vllm "$PID" "$VLLM_GPU_UUID" \
  || abortar_matando "A vigia de GPU não pôde ser iniciada: vLLM parado (falha fechada)."
{
  echo "PID=${PID}"
  echo "INICIO=$(date -Iseconds)"
  echo "VLLM_GPU_UUID=${VLLM_GPU_UUID}"
  echo "PORTA=${PORTA}"
  echo "VLLM_LOGGING_LEVEL=${VLLM_LOGGING_LEVEL}"
  echo "VLLM_ALLOW_RUNTIME_LORA_UPDATING=${VLLM_ALLOW_RUNTIME_LORA_UPDATING}"
  echo "LORA_NAME=${LORA_NAME:-accessos-lora-v1}"
  echo "ADAPTADOR_DIR=${VLLM_ADAPTADOR_DIR}"
  echo "NUMA=${NUMA_MODO}"
  echo "MEMORIA=${MEM_MODO}"
  echo "MEM_VIGIA_BYTES=$(limite_mem_vigia)"
  echo "LOG=${LOG}"
} > "$ARQ_INFO"
ok "vLLM iniciado: PID ${PID} (sessão própria), log ${LOG}"

registrar_violacao() {
  printf '%s %s (detectada por subir_vllm.sh na sessão %s)\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$1" "$PID" > "${N_RUN}/vllm.violacao"
}

# 6. Espera /health conferindo a GPU por PID a cada 5 s (a vigia confere em paralelo).
URL="http://127.0.0.1:${PORTA}"
inicio=$(date +%s)
info "Esperando ${URL}/health (até ${TIMEOUT}s). Acompanhe: tail -F ${LOG}"
while :; do
  if ! kill -0 "$PID" 2>/dev/null; then
    parar_vigia vllm
    tail -n 40 "$LOG" 2>/dev/null | sed 's/^/        /' >&2 || true
    if [[ -f "${N_RUN}/vllm.violacao" ]]; then
      abortar "A vigia matou o vLLM durante a subida: $(cat "${N_RUN}/vllm.violacao"). Log: ${N_LOGS}/vigia-vllm.log"
    fi
    abortar "O vLLM terminou durante a subida (código $(cat "$ARQ_STATUS" 2>/dev/null || echo '?')). Log: ${LOG}"
  fi
  set +e
  gpu_conferir_sessao "$PID" "$VLLM_GPU_UUID"
  rc=$?
  set -e
  if (( rc == 2 )); then
    registrar_violacao "violação de GPU: processo fora de ${VLLM_GPU_UUID}"
    abortar_matando "VIOLAÇÃO: o vLLM apareceu fora de ${VLLM_GPU_UUID}. Processo MORTO. Investigue antes de subir de novo."
  fi
  if curl -fsS --max-time 5 "${URL}/health" >/dev/null 2>&1; then
    break
  fi
  if (( $(date +%s) - inicio > TIMEOUT )); then
    abortar_matando "/health não respondeu em ${TIMEOUT}s; vLLM parado. Log: ${LOG}" 60
  fi
  sleep 5
done
ok "/health respondeu após $(( $(date +%s) - inicio ))s."

# Conferência final por PID: o vLLM tem que estar na GPU certa (e só nela).
set +e
gpu_conferir_sessao "$PID" "$VLLM_GPU_UUID"; rc=$?
set -e
if (( rc == 2 )); then
  registrar_violacao "violação de GPU na conferência final: processo fora de ${VLLM_GPU_UUID}"
  abortar_matando "VIOLAÇÃO na conferência final. vLLM MORTO."
elif (( rc == 1 )); then
  aviso "Não foi possível conferir a GPU por PID agora (nvidia-smi falhou); a vigia repete a conferência."
elif (( GPU_CONF_LINHAS_CERTAS == 0 )); then
  aviso "Nenhum processo da sessão ${PID} apareceu em nvidia-smi --query-compute-apps (esperado na GPU ${VLLM_GPU_UUID}). Confira: deploy/nativo/status.sh"
else
  ok "Processo(s) do vLLM só na GPU ${VLLM_GPU_UUID} (${GPU_CONF_LINHAS_CERTAS})."
fi
gpu_conferir_ambiente_sessao "$PID" "$VLLM_GPU_UUID"
GPU0_DEPOIS="$(gpu0_qtd_processos)" || GPU0_DEPOIS="?"
if [[ "$GPU0_ANTES" != "$GPU0_DEPOIS" ]]; then
  aviso "Processos na GPU 0: ${GPU0_ANTES} antes, ${GPU0_DEPOIS} agora (a conferência por PID não achou o vLLM lá; pode ser o FindFace). Rode deploy/nativo/status.sh."
else
  ok "GPU 0 com ${GPU0_DEPOIS} processo(s), como antes."
fi

# 7. Nenhuma porta da sessão fora do loopback (o --host 127.0.0.1 da API, o gloo
# e o rendezvous do torch; ver GLOO_SOCKET_IFNAME/VLLM_HOST_IP em ambiente.sh).
if command -v ss >/dev/null 2>&1; then
  pids_sessao="$(pids_da_sessao "$PID")"
  expostas="$( { ss -Hltnp 2>/dev/null; ss -Hlunp 2>/dev/null; } | awk -v lista="$(paste -sd' ' - <<< "$pids_sessao")" '
    BEGIN { n = split(lista, a, " "); for (i = 1; i <= n; i++) nosso[a[i]] = 1 }
    {
      local_ = $4; dono = 0; resto = $0
      while (match(resto, /pid=[0-9]+/)) {
        if (substr(resto, RSTART + 4, RLENGTH - 4) in nosso) dono = 1
        resto = substr(resto, RSTART + RLENGTH)
      }
      if (!dono) next
      end = local_; sub(/:[^:]*$/, "", end); gsub(/[][]/, "", end); sub(/%.*$/, "", end)
      if (end ~ /^127\./ || end == "::1" || end == "::ffff:127.0.0.1") next
      print "        " $0
    }')"
  if [[ -n "$expostas" ]]; then
    falha "Processo(s) do vLLM escutando fora do loopback:"
    printf '%s\n' "$expostas" >&2
    registrar_violacao "porta de rede fora do loopback"
    abortar_matando "VIOLAÇÃO de rede: o vLLM nativo só pode escutar em 127.0.0.1/::1. vLLM MORTO."
  fi
  ok "Sockets da sessão só no loopback (ss)."
else
  aviso "Sem o comando ss: não deu para conferir que nenhuma porta do vLLM está fora do loopback. Confira: ss -ltnp | grep vllm"
fi

trap - INT HUP TERM
info "Vigia de GPU ativa desde o lançamento (log: ${N_LOGS}/vigia-vllm.log)."
info "Próximos passos: deploy/scripts/smoke_test.sh  |  estado: deploy/nativo/status.sh  |  parar: deploy/nativo/parar_vllm.sh"
