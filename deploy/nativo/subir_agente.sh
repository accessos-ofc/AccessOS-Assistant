#!/usr/bin/env bash
# Sobe o AGENTE do AccessOS Assistant no MODO NATIVO (venv-agente, sem Docker, SEM GPU).
#
# O agente (agent/accessos_agente) abre uma conexão de SAÍDA Socket.IO para
# ${ASSISTANT_BACKEND_URL}/assistant (docs/PROTOCOLO_AGENTE.md) e usa o vLLM local
# (VLLM_BASE_URL, padrão http://127.0.0.1:${VLLM_HOST_PORT}/v1). Não escuta porta
# nenhuma e não usa GPU.
#
# Ordem (falha fechada):
#   1. recusa se já houver um agente rodando (--recriar para antes o atual);
#   2. confere venv-agente, ASSISTANT_BACKEND_URL e ASSISTANT_AGENT_TOKEN (sem imprimir o token);
#   3. confere o vLLM e o modelo (python -m accessos_agente saude) e, com
#      STT_HABILITADO=1, o STT da voz (só avisa: sem STT o agente sobe sem "voz") e, com
#      FALA_HABILITADO=1, os servidores de fala (só avisa: sem eles o agente sobe sem "fala");
#   4. lança em segundo plano com CUDA_VISIBLE_DEVICES vazio, CPUs no NUMA1,
#      nice/ionice leves e limite de memória; PID em run/agente.pid, log em
#      logs/agente.log (rotacionado);
#   5. espera o "hello aceito" no log (ou a falha) e confere por PID que a sessão
#      não aparece em GPU nenhuma e não escuta porta nenhuma.
#
# Uso:
#   deploy/nativo/subir_agente.sh                # primeira subida
#   deploy/nativo/subir_agente.sh --recriar      # para o atual e sobe com o .env atual
#   deploy/nativo/subir_agente.sh --timeout 60   # espera do hello (s)
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"

RECRIAR=0
TIMEOUT=60
while [[ $# -gt 0 ]]; do
  case "$1" in
    --recriar) RECRIAR=1; shift ;;
    --timeout) [[ $# -ge 2 ]] || abortar "--timeout exige um valor."; TIMEOUT="$2"; shift 2 ;;
    -h|--help) sed -n '2,23p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) abortar "Argumento desconhecido: $1" ;;
  esac
done
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || abortar "--timeout inválido."
nativo_exigir_preparado

ARQ_PID="${N_RUN}/agente.pid"
ARQ_STATUS="${N_RUN}/agente.status"
LOG="${N_LOGS}/agente.log"
PY_AGENTE="${VENV_AGENTE}/bin/python"
AGENT_DIR="${REPO_DIR}/agent"

if nativo_vivo agente; then
  if (( RECRIAR )); then
    "${NATIVO_DIR}/parar_agente.sh"
  else
    abortar "Já há um agente rodando (PID $(tr -dc '0-9' < "$ARQ_PID")). Use --recriar para trocar."
  fi
fi

[[ -x "$PY_AGENTE" ]] || abortar "venv-agente não instalado. Rode: deploy/nativo/instalar.sh agente"
"$PY_AGENTE" -I -c 'import socketio, aiohttp' 2>/dev/null || abortar "venv-agente sem python-socketio/aiohttp. Rode: deploy/nativo/instalar.sh agente"
e_placeholder "${ASSISTANT_BACKEND_URL:-}" && abortar "Defina ASSISTANT_BACKEND_URL no deploy/.env (wss://<host do backend>; o agente acrescenta /assistant)."
[[ "${ASSISTANT_BACKEND_URL}" =~ ^(wss?|https?):// ]] || abortar "ASSISTANT_BACKEND_URL precisa começar com wss://, ws://, https:// ou http://."
e_placeholder "${ASSISTANT_AGENT_TOKEN:-}" && abortar "Defina ASSISTANT_AGENT_TOKEN no deploy/.env (o mesmo do backend; openssl rand -base64 32)."
(( ${#ASSISTANT_AGENT_TOKEN} >= 32 )) || abortar "ASSISTANT_AGENT_TOKEN curto demais (>= 32 caracteres)."
if [[ -n "${ASSISTANT_TLS_CA_FILE:-}" && ! -r "${ASSISTANT_TLS_CA_FILE}" ]]; then
  abortar "ASSISTANT_TLS_CA_FILE=${ASSISTANT_TLS_CA_FILE} não existe ou não pode ser lido."
fi
export VLLM_MODEL="${VLLM_MODEL:-${LORA_NAME:-accessos-lora-v2}}"

# Nenhuma GPU: o agente não importa torch nem CUDA; o vazio garante.
export CUDA_VISIBLE_DEVICES=""
export PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# Regra da casa: GPU 0 (FindFace) antes de qualquer subida.
if command -v nvidia-smi >/dev/null 2>&1; then
  info "GPU 0 antes: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null || echo '?')"
fi

info "Conferindo o vLLM e o modelo ${VLLM_MODEL}..."
(cd "$AGENT_DIR" && "$PY_AGENTE" -s -B -m accessos_agente saude > "${N_TMP}/agente-saude.json" 2>&1) \
  || { sed 's/^/        /' "${N_TMP}/agente-saude.json" >&2; abortar "vLLM ou modelo ${VLLM_MODEL} indisponível (deploy/nativo/status.sh)."; }
ok "vLLM pronto com ${VLLM_MODEL}."

# Voz (fase 1): o agente só declara "voz" no hello com STT_HABILITADO=1 e o STT respondendo.
export STT_SOCKET="${STT_SOCKET:-${DADOS}/run/voz/stt.sock}"
if [[ "${STT_HABILITADO:-0}" == "1" ]]; then
  if (cd "$AGENT_DIR" && "$PY_AGENTE" -s -B -m accessos_agente.voz.servidor saude > /dev/null 2>&1); then
    ok "STT da voz respondendo em ${STT_SOCKET}: o agente vai declarar \"voz\" no hello."
  else
    aviso "STT_HABILITADO=1, mas o STT não respondeu em ${STT_SOCKET} (deploy/nativo/subir_voz.sh): o agente sobe SEM voz; depois de subir o STT, rode subir_agente.sh --recriar."
  fi
fi

# Fala (fase 3): o agente só declara "fala" no hello com FALA_HABILITADO=1 e o principal ou o
# reserva respondendo ao saude (ordem de subida: servidores de fala, depois o agente).
export FALA_SOCKET="${FALA_SOCKET:-${DADOS}/run/voz/fala.sock}"
export FALA_SOCKET_RESERVA="${FALA_SOCKET_RESERVA:-${DADOS}/run/voz/fala-reserva.sock}"
if [[ "${FALA_HABILITADO:-0}" == "1" ]]; then
  fala_no_ar=""
  for papel_fala in principal reserva; do
    if (cd "$AGENT_DIR" && "$PY_AGENTE" -s -B -m accessos_agente.voz.servidor_fala saude --papel "$papel_fala" > /dev/null 2>&1); then
      fala_no_ar+="${papel_fala} "
    fi
  done
  if [[ -n "$fala_no_ar" ]]; then
    ok "Servidor de fala respondendo (${fala_no_ar% }): o agente vai declarar \"fala\" no hello."
  else
    aviso "FALA_HABILITADO=1, mas nenhum servidor de fala respondeu (deploy/nativo/subir_fala.sh reserva e principal): o agente sobe SEM fala; depois de subir a fala, rode subir_agente.sh --recriar."
  fi
fi

numa_prefixo "${AGENTE_CPUSET:-16-31,48-63}" "${AGENTE_CPUSET_MEMS:-1}" preferido
memoria_prefixo agente "${AGENTE_MEM_LIMIT:-2g}"
# O agente não usa a vigia de GPU; sem cgroup do usuário, fica só o oom_score_adj=500
# (o processo usa ~40 MB de RSS).
(( ${#MEM_PREFIXO[@]} )) || MEM_MODO="sem cgroup do usuário: só oom_score_adj=500 (RSS típico ~40 MB)"
CMD=("${NUMA_PREFIXO[@]}" nice -n "${NATIVO_NICE:-5}" ionice -c2 -n7 bash -c 'cd "$1" && exec "$2" -s -B -u -m accessos_agente servir' _ "$AGENT_DIR" "$PY_AGENTE")
info "CPU: ${NUMA_MODO} | memória: ${MEM_MODO} | GPU: nenhuma"
(cd "$N_TMP" && lancar_segundo_plano agente "$ARQ_PID" "$LOG" "$ARQ_STATUS" "${CMD[@]}")
PID="$(tr -dc '0-9' < "$ARQ_PID")"
info "Agente lançado (sessão ${PID}); log: ${LOG}"

# Espera o hello aceito (ou falha), sem imprimir nada do log além das linhas de estado.
for (( t = 0; t < TIMEOUT; t++ )); do
  if grep -q "hello aceito" "$LOG" 2>/dev/null; then break; fi
  if ! kill -0 "$PID" 2>/dev/null; then
    tail -n 20 "$LOG" >&2 || true
    abortar "O agente saiu durante a subida (status $(cat "$ARQ_STATUS" 2>/dev/null || echo '?'))."
  fi
  sleep 1
done
if ! grep -q "hello aceito" "$LOG" 2>/dev/null; then
  grep -E "sem conexão|hello|FALHA|ERROR" "$LOG" | tail -n 5 >&2 || true
  aviso "Sem 'hello aceito' em ${TIMEOUT}s. O agente segue tentando reconectar (backoff até 30 s); confira ${LOG}."
else
  ok "Backend aceitou o hello do agente."
fi

# Prova de isolamento: nenhum processo da sessão em GPU e nenhum socket de escuta.
if command -v nvidia-smi >/dev/null 2>&1; then
  pids="$(pids_da_sessao "$PID" | paste -sd'|' -)"
  if [[ -n "$pids" ]] && nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null | grep -Eqx "$pids"; then
    "${NATIVO_DIR}/parar_agente.sh" || true
    abortar "Um processo do agente apareceu numa GPU. Agente parado."
  fi
  info "GPU 0 depois: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null || echo '?')"
fi
if command -v ss >/dev/null 2>&1; then
  for p in $(pids_da_sessao "$PID"); do
    if ss -Hltnp 2>/dev/null | grep -q "pid=${p},"; then
      "${NATIVO_DIR}/parar_agente.sh" || true
      abortar "O agente abriu uma porta de escuta (não deveria). Agente parado."
    fi
  done
fi
ok "Agente no ar: sem GPU, sem porta de escuta, conexão de saída para o backend."
