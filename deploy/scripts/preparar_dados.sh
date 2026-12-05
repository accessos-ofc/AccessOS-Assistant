#!/usr/bin/env bash
# Cria ASSISTANT_DATA_DIR (models/, cache/huggingface, cache/vllm) com segurança.
#
# - Lê o caminho com o MESMO parser dos demais scripts (carregar_env), nunca
#   com grep/cut, para agir exatamente no diretório que o preflight e o Compose usam.
# - Exige caminho absoluto, com 2+ níveis, terminado em "accessos-assistant",
#   fora de /, /srv, /opt, /home, /var, do diretório do Docker etc.
# - Recusa diretório já existente e não vazio sem o marcador .accessos-assistant
#   (proteção contra apontar para um diretório compartilhado ou do FindFace).
# - Só cria o que falta; o chown (sem -R) vale só para o que ESTE script criou.
#   Usa sudo apenas quando o diretório pai não é gravável pelo usuário.
#
# Modo Docker. No modo nativo quem prepara o diretório (sem sudo, com todas as
# subpastas de venvs/caches) é deploy/nativo/instalar.sh.
#
# Uso: ./scripts/preparar_dados.sh
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
# shellcheck source=dados_comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/dados_comum.sh"
carregar_env
[[ "$(modo_execucao)" == "docker" ]] \
  || abortar "MODO_EXECUCAO=nativo: o diretório de dados é preparado por deploy/nativo/instalar.sh (sem sudo)."
exigir_comando docker
validar_caminho_dados

if [[ -e "$DADOS" && ! -d "$DADOS" ]]; then
  abortar "${DADOS} existe e não é diretório."
fi
if [[ -d "$DADOS" && ! -f "${DADOS}/${MARCADOR}" ]]; then
  if [[ -n "$(ls -A "$DADOS" 2>/dev/null)" ]]; then
    abortar "${DADOS} já existe, não está vazio e não tem o marcador ${MARCADOR}: pode ser de outro serviço. Escolha outro ASSISTANT_DATA_DIR."
  fi
fi

USUARIO="$(id -u):$(id -g)"
CRIADOS=()
for d in "$DADOS" "$DADOS/models" "$DADOS/cache" "$DADOS/cache/huggingface" "$DADOS/cache/vllm"; do
  [[ -d "$d" ]] && continue
  pai="$(dirname "$d")"
  como_dono "$pai" mkdir -- "$d"
  CRIADOS+=("$d")
  if [[ "$(stat -c '%u:%g' "$d")" != "$USUARIO" ]]; then
    sudo chown -- "$USUARIO" "$d"
  fi
  ok "Criado ${d}"
done
if [[ ! -f "${DADOS}/${MARCADOR}" ]]; then
  printf 'Diretório de dados do AccessOS Assistant. Criado por deploy/scripts/preparar_dados.sh em %s.\n' \
    "$(date -Iseconds)" > "${DADOS}/${MARCADOR}"
  ok "Marcador ${DADOS}/${MARCADOR} gravado."
fi
(( ${#CRIADOS[@]} == 0 )) && info "Nada a criar: ${DADOS} já estava preparado."
ls -ld "$DADOS" "$DADOS"/models "$DADOS"/cache/*
