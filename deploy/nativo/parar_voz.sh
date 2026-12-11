#!/usr/bin/env bash
# Para o servidor de STT da voz (nativo) pelo PID registrado em
# ASSISTANT_DATA_DIR/run/voz.pid: para antes a vigia de GPU do papel "voz",
# manda SIGTERM ao grupo da sessão (o servidor fecha e apaga o socket), espera
# até NATIVO_PARAR_TIMEOUT segundos (padrão 20) e SIGKILL no que sobrar.
#
# Nunca usa pkill/killall nem procura processos por nome: antes de qualquer sinal
# confere que o PID é do usuário atual e foi iniciado por subir_voz.sh
# (ACCESSOS_ASSISTANT_PAPEL=voz no ambiente do processo).
#
# O agente segue no ar: com o STT fora, ele responde STT_INDISPONIVEL a cada áudio
# até o STT voltar (e só deixa de declarar "voz" no próximo hello).
#
# Uso: deploy/nativo/parar_voz.sh
set -euo pipefail

# shellcheck disable=SC2034  # lida por ambiente.sh
NATIVO_ACEITA_QUALQUER_MODO=1
# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
case "${1:-}" in
  "") ;;
  -h|--help) sed -n '2,14p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) abortar "Argumento desconhecido: $1" ;;
esac

ARQ_PID="${N_RUN}/voz.pid"
SOCK="$(sed -n 's/^STT_SOCKET=//p' "${N_RUN}/voz.info" 2>/dev/null | tail -1) || true)"
limpar_socket() {
  # Só um socket (nunca outro tipo de arquivo) deixado por um STT que morreu.
  if [[ -n "$SOCK" && -S "$SOCK" && ! -L "$SOCK" ]]; then
    rm -f -- "$SOCK" && info "Socket velho ${SOCK} removido."
  fi
  return 0
}
if [[ ! -f "$ARQ_PID" ]]; then
  info "Nenhum STT registrado (${ARQ_PID} não existe)."
  parar_vigia voz
  exit 0
fi
PID="$(tr -dc '0-9' < "$ARQ_PID")"
if [[ -z "$PID" ]] || ! kill -0 "$PID" 2>/dev/null; then
  info "O PID registrado (${PID:-vazio}) não está mais rodando; limpando ${ARQ_PID}."
  rm -f -- "$ARQ_PID"
  parar_vigia voz
  limpar_socket
  exit 0
fi
if ! pid_e_nosso "$PID" voz; then
  info "PID ${PID} está vivo, mas não tem a marca ACCESSOS_ASSISTANT_PAPEL=voz (ou não é de $(id -un)): nenhum sinal enviado. Arquivo velho ${ARQ_PID} apagado."
  rm -f -- "$ARQ_PID"
  exit 0
fi
# A vigia sai antes, para não registrar o encerramento como violação.
parar_vigia voz
info "Parando o STT (sessão ${PID})..."
if matar_sessao "$PID" "${NATIVO_PARAR_TIMEOUT:-20}"; then
  ok "STT parado."
else
  abortar "Ainda há processos da sessão ${PID}: $(pids_da_sessao "$PID" | paste -sd' ' -). Confira com ps."
fi
rm -f -- "$ARQ_PID"
limpar_socket
