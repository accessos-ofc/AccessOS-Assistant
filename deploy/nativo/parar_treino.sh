#!/usr/bin/env bash
# Para o TREINO nativo do AccessOS Assistant pelo PID registrado em
# ASSISTANT_DATA_DIR/run/treino.pid: SIGTERM para o grupo da sessão (setsid),
# espera até NATIVO_PARAR_TIMEOUT segundos (padrão 60) e SIGKILL no que sobrar.
#
# Nunca usa pkill/killall nem procura processos por nome: antes de qualquer
# sinal confere que o PID é do usuário atual e que foi iniciado por
# treinar.sh (variável ACCESSOS_ASSISTANT_PAPEL=treino no ambiente do processo).
# Também para a vigia de GPU do treino. O que o treino já gravou fica em
# <saída>/<nome>/ (checkpoints salvos podem ser retomados com
# "treinar.sh completo <nome> --retomar"). Um PID vivo SEM a marca (número
# reaproveitado depois de um reboot) não recebe sinal: o arquivo velho é limpo.
# Funciona com qualquer MODO_EXECUCAO no .env (para parar um treino nativo que
# ficou rodando depois de trocar para o modo Docker).
#
# Uso: deploy/nativo/parar_treino.sh
set -euo pipefail

# shellcheck disable=SC2034  # lida por ambiente.sh
NATIVO_ACEITA_QUALQUER_MODO=1
# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
case "${1:-}" in
  "") ;;
  -h|--help) sed -n '2,18p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) abortar "Argumento desconhecido: $1" ;;
esac

ARQ_PID="${N_RUN}/treino.pid"
if [[ ! -f "$ARQ_PID" ]]; then
  parar_vigia treino
  info "Nenhum treino nativo registrado (${ARQ_PID} não existe)."
  exit 0
fi
PID="$(tr -dc '0-9' < "$ARQ_PID")"
if [[ -z "$PID" ]] || ! kill -0 "$PID" 2>/dev/null; then
  info "O PID registrado (${PID:-vazio}) não está mais rodando; limpando ${ARQ_PID}."
  rm -f -- "$ARQ_PID"
  parar_vigia treino
  exit 0
fi
if ! pid_e_nosso "$PID" treino; then
  # Número reaproveitado por outro processo (ex.: run/treino.pid de antes de um reboot).
  info "PID ${PID} está vivo, mas não tem a marca ACCESSOS_ASSISTANT_PAPEL=treino (ou não é de $(id -un)): não é o treino do assistente, nenhum sinal enviado. Arquivo velho ${ARQ_PID} apagado."
  rm -f -- "$ARQ_PID"
  parar_vigia treino
  exit 0
fi

# A vigia sai antes, para não confundir o encerramento com violação.
parar_vigia treino
info "Parando o treino (sessão ${PID}: $(pids_da_sessao "$PID" | grep -c .) processo(s))..."
if matar_sessao "$PID" "${NATIVO_PARAR_TIMEOUT:-60}"; then
  ok "Treino parado. Saídas e checkpoints ficam onde estavam (log: ${N_LOGS}/treino-atual.log)."
else
  abortar "Ainda há processos da sessão ${PID}: $(pids_da_sessao "$PID" | paste -sd' ' -). Confira com ps."
fi
rm -f -- "$ARQ_PID"
if command -v nvidia-smi >/dev/null 2>&1 && ! e_placeholder "${TRAIN_GPU_UUID:-}"; then
  nvidia-smi --query-gpu=index,uuid,memory.used --format=csv,noheader 2>/dev/null \
    | awk -F', *' -v u="${TRAIN_GPU_UUID,,}" 'tolower($2) == u {print "[INFO] GPU " $1 " (treino) agora com " $3}' || true
fi
