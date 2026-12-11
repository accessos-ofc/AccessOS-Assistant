#!/usr/bin/env bash
# Para servidor(es) de fala (nativo) pelo PID registrado em ASSISTANT_DATA_DIR/run/fala.pid
# (principal) e run/fala-reserva.pid (reserva): para antes a vigia de GPU do papel, manda
# SIGTERM ao grupo da sessão (o servidor fecha e apaga o socket), espera até
# NATIVO_PARAR_TIMEOUT segundos (padrão 20) e SIGKILL no que sobrar. Libera a GPU do principal.
#
# Nunca usa pkill/killall nem procura processos por nome: antes de qualquer sinal confere que
# o PID é do usuário atual e foi iniciado por subir_fala.sh (ACCESSOS_ASSISTANT_PAPEL=fala ou
# fala-reserva no ambiente do processo).
#
# O agente segue no ar: com um servidor fora, usa o outro; com os dois fora, responde
# TTS_INDISPONIVEL a cada síntese (o PWA usa a voz do aparelho) e só deixa de declarar
# "fala" no próximo hello.
#
# Uso: deploy/nativo/parar_fala.sh [principal|reserva|tudo]   (padrão: tudo)
set -euo pipefail

# shellcheck disable=SC2034  # lida por ambiente.sh
NATIVO_ACEITA_QUALQUER_MODO=1
# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
case "${1:-tudo}" in
  principal) PAPEIS=(fala) ;;
  reserva) PAPEIS=(fala-reserva) ;;
  tudo) PAPEIS=(fala fala-reserva) ;;
  -h|--help) sed -n '2,15p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) abortar "Argumento desconhecido: $1 (principal, reserva ou tudo)" ;;
esac

parar_papel() {
  local papel="$1" arq_pid sock pid
  arq_pid="${N_RUN}/${papel}.pid"
  sock="$(sed -n 's/^FALA_SOCKET=//p' "${N_RUN}/${papel}.info" 2>/dev/null | tail -1 || true)"
  limpar_socket() {
    # Só um socket (nunca outro tipo de arquivo) deixado por um servidor que morreu.
    if [[ -n "$sock" && -S "$sock" && ! -L "$sock" ]]; then
      rm -f -- "$sock" && info "Socket velho ${sock} removido."
    fi
    return 0
  }
  if [[ ! -f "$arq_pid" ]]; then
    info "Nenhum ${papel} registrado (${arq_pid} não existe)."
    parar_vigia "$papel"
    return 0
  fi
  pid="$(tr -dc '0-9' < "$arq_pid")"
  if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
    info "O PID registrado de ${papel} (${pid:-vazio}) não está mais rodando; limpando ${arq_pid}."
    rm -f -- "$arq_pid"
    parar_vigia "$papel"
    limpar_socket
    return 0
  fi
  if ! pid_e_nosso "$pid" "$papel"; then
    info "PID ${pid} está vivo, mas não tem a marca ACCESSOS_ASSISTANT_PAPEL=${papel} (ou não é de $(id -un)): nenhum sinal enviado. Arquivo velho ${arq_pid} apagado."
    rm -f -- "$arq_pid"
    return 0
  fi
  # A vigia sai antes, para não registrar o encerramento como violação.
  parar_vigia "$papel"
  info "Parando ${papel} (sessão ${pid})..."
  if matar_sessao "$pid" "${NATIVO_PARAR_TIMEOUT:-20}"; then
    ok "${papel} parado."
  else
    abortar "Ainda há processos da sessão ${pid}: $(pids_da_sessao "$pid" | paste -sd' ' -). Confira com ps."
  fi
  rm -f -- "$arq_pid"
  limpar_socket
}

for papel in "${PAPEIS[@]}"; do
  parar_papel "$papel"
done
