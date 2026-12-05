#!/usr/bin/env bash
# Roda a avaliação de ponta a ponta (eval/run_eval.py) contra o vLLM nativo.
# eval/ só usa a biblioteca padrão e fala HTTP com 127.0.0.1: roda com o Python
# do venv-eval (3.12, em ASSISTANT_DATA_DIR) ou, se ele não existir, com o
# python3 do host (3.10). Os relatórios vão para eval/results/ no repositório
# (que, no modo nativo, fica no disco de dados).
#
# Uso (os argumentos vão direto para eval/run_eval.py):
#   deploy/nativo/avaliar.sh --rotulo base --modelo accessos-assistant
#   deploy/nativo/avaliar.sh --rotulo lora-v1 --modelo accessos-lora-v1
#   deploy/nativo/avaliar.sh --dry-run
#   deploy/nativo/avaliar.sh comparar eval/results/base.json eval/results/lora-v1.json --saida eval/results/base_vs_lora-v1.md
#   deploy/nativo/avaliar.sh testes          # eval/testes.py (offline)
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
nativo_exigir_preparado

PY="$PY_HOST"
[[ -x "${VENV_EVAL}/bin/python" ]] && PY="${VENV_EVAL}/bin/python"
info "Python da avaliação: ${PY} ($("$PY" -c 'import sys; print(sys.version.split()[0])'))"

export ACCESSOS_EVAL_URL="${ACCESSOS_EVAL_URL:-$(vllm_url)/v1}"
export VLLM_SERVED_MODEL_NAME="${VLLM_SERVED_MODEL_NAME:-accessos-assistant}"
if [[ -n "${VLLM_API_KEY:-}" ]]; then export VLLM_API_KEY; fi
# A avaliação nunca usa GPU.
export CUDA_VISIBLE_DEVICES=""

cd "$REPO_DIR"
case "${1:-}" in
  comparar) shift; exec "$PY" eval/compare.py "$@" ;;
  testes)   shift; exec "$PY" eval/testes.py "$@" ;;
  -h|--help) sed -n '2,14p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) exec "$PY" eval/run_eval.py "$@" ;;
esac
