#!/usr/bin/env bash
# Remove do host o que o assistente gravou em ASSISTANT_DATA_DIR (modelo e caches).
#
# - Mesmo parser (carregar_env) e mesmas validações de caminho de preparar_dados.sh.
# - Exige o marcador .accessos-assistant (só apaga o que preparar_dados.sh criou).
# - Recusa se o container do vLLM ainda existir (derrube a stack antes).
# - Apaga SÓ models/, cache/ e o marcador; depois tenta "rmdir" da raiz (que só
#   funciona se ela estiver vazia). Nunca roda "rm -rf" na raiz.
#
# Uso: ./scripts/remover_dados.sh            # pede confirmação digitada
#      ./scripts/remover_dados.sh --confirmo  # sem pergunta (para runbooks)
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
# shellcheck source=dados_comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/dados_comum.sh"
exigir_comando docker
carregar_env
validar_caminho_dados

[[ -d "$DADOS" ]] || { info "${DADOS} não existe. Nada a remover."; exit 0; }
[[ -f "${DADOS}/${MARCADOR}" ]] || abortar "${DADOS} não tem o marcador ${MARCADOR}: não foi criado por preparar_dados.sh. Nada foi removido."
if [[ -n "$(docker ps -a -q --filter "name=^${VLLM_CONTAINER}$")" ]]; then
  abortar "O container ${VLLM_CONTAINER} ainda existe. Rode antes: docker compose -p ${COMPOSE_PROJECT} down"
fi

echo "Serão removidos:"
for d in "${DADOS}/models" "${DADOS}/cache" "${DADOS}/${MARCADOR}"; do
  [[ -e "$d" ]] && echo "  ${d} ($(du -sh "$d" 2>/dev/null | awk '{print $1}'))"
done
if [[ "${1:-}" != "--confirmo" ]]; then
  read -r -p "Digite 'remover' para confirmar: " resp
  [[ "$resp" == "remover" ]] || abortar "Cancelado. Nada foi removido."
fi

for d in "${DADOS}/models" "${DADOS}/cache"; do
  [[ -e "$d" ]] || continue
  [[ -L "$d" ]] && abortar "${d} é um link simbólico; remova à mão depois de conferir para onde aponta."
  # O container do vLLM roda como root: parte do cache pode ser do root.
  rm -rf --one-file-system -- "$d" 2>/dev/null || sudo rm -rf --one-file-system -- "$d"
  ok "Removido ${d}"
done
como_dono "$DADOS" rm -f -- "${DADOS}/${MARCADOR}"
if como_dono "$(dirname "$DADOS")" rmdir -- "$DADOS" 2>/dev/null; then
  ok "Removido ${DADOS} (estava vazio)."
else
  aviso "${DADOS} não está vazio e foi mantido: confira o que sobrou com ls -la ${DADOS}."
fi
