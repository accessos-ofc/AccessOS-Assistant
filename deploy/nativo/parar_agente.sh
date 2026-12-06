#!/usr/bin/env bash
# Para o agente nativo do AccessOS Assistant pelo PID registrado em
# ASSISTANT_DATA_DIR/run/agente.pid: SIGTERM para o grupo da sessão (o agente
# fecha a conexão com o backend e encerra os pedidos), espera até
# NATIVO_PARAR_TIMEOUT segundos (padrão 20) e SIGKILL no que sobrar.
#
# Nunca usa pkill/killall nem procura processos por nome: antes de qualquer sinal
# confere que o PID é do usuário atual e foi iniciado por subir_agente.sh
# (ACCESSOS_ASSISTANT_PAPEL=agente no ambiente do processo).
#
# Uso: deploy/nativo/parar_agente.sh
set -euo pipefail

# shellcheck disable=SC2034  # lida por ambiente.sh
NATIVO_ACEITA_QUALQUER_MODO=1
# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
case "${1:-}" in
  "") ;;
  -h|--help) sed -n '2,11p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) abortar "Argumento desconhecido: $1" ;;
esac

ARQ_PID="${N_RUN}/agente.pid"
if [[ ! -f "$ARQ_PID" ]]; then
  info "Nenhum agente registrado (${ARQ_PID} não existe)."
  exit 0
fi
PID="$(tr -dc '0-9' < "$ARQ_PID")"
if [[ -z "$PID" ]] || ! kill -0 "$PID" 2>/dev/null; then
  info "O PID registrado (${PID:-vazio}) não está mais rodando; limpando ${ARQ_PID}."
  rm -f -- "$ARQ_PID"
  exit 0
fi
if ! pid_e_nosso "$PID" agente; then
  info "PID ${PID} está vivo, mas não tem a marca ACCESSOS_ASSISTANT_PAPEL=agente (ou não é de $(id -un)): nenhum sinal enviado. Arquivo velho ${ARQ_PID} apagado."
  rm -f -- "$ARQ_PID"
  exit 0
fi
info "Parando o agente (sessão ${PID})..."
if matar_sessao "$PID" "${NATIVO_PARAR_TIMEOUT:-20}"; then
  ok "Agente parado."
else
  abortar "Ainda há processos da sessão ${PID}: $(pids_da_sessao "$PID" | paste -sd' ' -). Confira com ps."
fi
rm -f -- "$ARQ_PID"
