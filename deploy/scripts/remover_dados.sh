#!/usr/bin/env bash
# Remove do host o que o assistente gravou em ASSISTANT_DATA_DIR (modelo e caches).
# No modo nativo remove também ferramentas/, python/, venvs/, logs/, run/, tmp/,
# home/, config/, share/ e state/; treino/ (datasets, checkpoints e adaptadores
# treinados) só sai com --incluir-treino.
#
# - Mesmo parser (carregar_env) e mesmas validações de caminho de preparar_dados.sh.
# - Exige o marcador .accessos-assistant (só apaga o que preparar_dados.sh criou).
# - Recusa se o container do vLLM ainda existir (derrube a stack antes).
# - Apaga SÓ models/, cache/ e o marcador; depois tenta "rmdir" da raiz (que só
#   funciona se ela estiver vazia). Nunca roda "rm -rf" na raiz.
#
# Uso: ./scripts/remover_dados.sh            # pede confirmação digitada
#      ./scripts/remover_dados.sh --confirmo  # sem pergunta (para runbooks)
#      ./scripts/remover_dados.sh --confirmo --incluir-treino   # (nativo) apaga também treino/
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
# shellcheck source=dados_comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/dados_comum.sh"
carregar_env
MODO="$(modo_execucao)"
[[ "$MODO" == "docker" ]] && exigir_comando docker
validar_caminho_dados
CONFIRMO=0; INCLUIR_TREINO=0
for a in "$@"; do
  case "$a" in
    --confirmo) CONFIRMO=1 ;;
    --incluir-treino) INCLUIR_TREINO=1 ;;
    *) abortar "Argumento desconhecido: ${a}" ;;
  esac
done

[[ -d "$DADOS" ]] || { info "${DADOS} não existe. Nada a remover."; exit 0; }
[[ -f "${DADOS}/${MARCADOR}" ]] || abortar "${DADOS} não tem o marcador ${MARCADOR}: não foi criado pelos scripts do assistente. Nada foi removido."
if command -v docker >/dev/null 2>&1 && [[ -n "$(docker ps -a -q --filter "name=^${VLLM_CONTAINER}$" 2>/dev/null)" ]]; then
  abortar "O container ${VLLM_CONTAINER} ainda existe. Rode antes: docker compose -p ${COMPOSE_PROJECT} down"
fi
if vllm_nativo_vivo; then
  abortar "O vLLM nativo ainda está rodando. Rode antes: deploy/nativo/parar_vllm.sh"
fi
if treino_nativo_vivo; then
  abortar "Há um treino nativo rodando (PID $(cat "${DADOS}/run/treino.pid")). Espere terminar ou pare-o antes: deploy/nativo/parar_treino.sh"
fi

ALVOS=("${DADOS}/models" "${DADOS}/cache")
if [[ "$MODO" == "nativo" ]]; then
  for d in ferramentas python venvs logs run tmp home config share state; do ALVOS+=("${DADOS}/${d}"); done
  (( INCLUIR_TREINO )) && ALVOS+=("${DADOS}/treino")
fi
echo "Serão removidos:"
for d in "${ALVOS[@]}" "${DADOS}/${MARCADOR}"; do
  [[ -e "$d" ]] && echo "  ${d} ($(du -sh "$d" 2>/dev/null | awk '{print $1}'))"
done
[[ "$MODO" == "nativo" && -d "${DADOS}/treino" ]] && (( ! INCLUIR_TREINO )) && info "Mantido: ${DADOS}/treino (datasets, checkpoints e adaptadores). Use --incluir-treino para apagar."
if (( ! CONFIRMO )); then
  read -r -p "Digite 'remover' para confirmar: " resp
  [[ "$resp" == "remover" ]] || abortar "Cancelado. Nada foi removido."
fi

for d in "${ALVOS[@]}"; do
  [[ -e "$d" ]] || continue
  [[ -L "$d" ]] && abortar "${d} é um link simbólico; remova à mão depois de conferir para onde aponta."
  if [[ "$MODO" == "nativo" ]]; then
    # Tudo foi criado pelo próprio usuário: nada de sudo.
    chmod -R u+w -- "$d" 2>/dev/null || true
    rm -rf --one-file-system -- "$d"
  else
    # O container do vLLM roda como root: parte do cache pode ser do root.
    rm -rf --one-file-system -- "$d" 2>/dev/null || sudo rm -rf --one-file-system -- "$d"
  fi
  ok "Removido ${d}"
done
if [[ "$MODO" == "nativo" && -d "${DADOS}/treino" ]]; then
  info "Marcador mantido porque ${DADOS}/treino continua lá."
  exit 0
fi
como_dono "$DADOS" rm -f -- "${DADOS}/${MARCADOR}"
if como_dono "$(dirname "$DADOS")" rmdir -- "$DADOS" 2>/dev/null; then
  ok "Removido ${DADOS} (estava vazio)."
else
  aviso "${DADOS} não está vazio e foi mantido: confira o que sobrou com ls -la ${DADOS}."
fi
