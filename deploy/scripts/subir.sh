#!/usr/bin/env bash
# Sobe (ou recria) o vLLM do AccessOS Assistant SEMPRE depois do preflight.
# É o único caminho documentado para "docker compose up": cada edição do .env
# (adaptador, variante A/B, rollback) é revalidada antes de chegar ao Docker.
#
# Uso (a partir de qualquer pasta):
#   ./scripts/subir.sh               # primeira subida (o container não pode existir)
#   ./scripts/subir.sh --recriar     # recria o container desta stack com o .env atual
#   ENV_FILES=.env:perfis/l4-emula-rtx4000ada.env ./scripts/subir.sh --recriar
#
# Depois do "up", confere de fora do container que ele enxerga exatamente
# VLLM_GPU_UUID; se não, para o container na hora. Também compara o número de
# processos da GPU 0 antes e depois.
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
carregar_env
[[ "$(modo_execucao)" == "docker" ]] \
  || abortar "MODO_EXECUCAO=nativo no .env: este script é do modo Docker. Use deploy/nativo/subir_vllm.sh (ou defina MODO_EXECUCAO=docker para usar o container)."
exigir_comando docker
exigir_comando nvidia-smi

RECRIAR=0
case "${1:-}" in
  "") ;;
  --recriar) RECRIAR=1 ;;
  -h|--help) sed -n '2,13p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) abortar "Argumento desconhecido: $1 (use --recriar ou nada)." ;;
esac

# O mesmo conjunto de arquivos vai para o preflight e para o Compose. Os valores
# lidos aqui são exportados, e o Compose dá prioridade ao ambiente sobre
# --env-file: o que o preflight aprovou é exatamente o que o Compose usa.
ENV_FILES="${ENV_FILES:-${DEPLOY_DIR}/.env}"
export ENV_FILES
carregar_env

if (( RECRIAR )); then
  "${DEPLOY_DIR}/scripts/preflight.sh" recriar || abortar "Preflight reprovado. Nada foi recriado."
else
  "${DEPLOY_DIR}/scripts/preflight.sh" vllm || abortar "Preflight reprovado. Nada foi iniciado."
fi

COMPOSE=(docker compose -p "$COMPOSE_PROJECT" -f "${DEPLOY_DIR}/docker-compose.yml")
IFS=':' read -r -a ARQS <<< "$ENV_FILES"
for a in "${ARQS[@]}"; do
  [[ "$a" = /* ]] || a="${DEPLOY_DIR}/${a}"
  COMPOSE+=(--env-file "$a")
done

procs_gpu0() {
  local u0 apps
  u0="$(nvidia-smi --query-gpu=index,uuid --format=csv,noheader | awk -F', *' '$1=="0"{print $2}')" || return 1
  apps="$(nvidia-smi --query-compute-apps=gpu_uuid --format=csv,noheader)" || return 1
  grep -c -- "$u0" <<< "$apps" || true
}
ANTES="$(procs_gpu0)" || abortar "nvidia-smi falhou ao ler a GPU 0."
info "GPU 0 antes: ${ANTES} processo(s)."

ACAO=(up -d --no-deps)
(( RECRIAR )) && ACAO+=(--force-recreate)
info "${COMPOSE[*]} ${ACAO[*]} vllm"
"${COMPOSE[@]}" "${ACAO[@]}" vllm

# Espera o container rodar (ou sair, se o entrypoint abortar) e confere a GPU de fora.
estado=""
for _ in $(seq 1 30); do
  estado="$(docker inspect -f '{{.State.Status}}' "$VLLM_CONTAINER" 2>/dev/null || echo ausente)"
  [[ "$estado" == "running" || "$estado" == "exited" || "$estado" == "dead" ]] && break
  sleep 2
done
if [[ "$estado" != "running" ]]; then
  docker logs --tail 30 "$VLLM_CONTAINER" 2>&1 | sed 's/^/        /' >&2 || true
  abortar "Container ${VLLM_CONTAINER} não está rodando (estado: ${estado}). Veja os logs acima."
fi
vistas="$(docker exec "$VLLM_CONTAINER" nvidia-smi --query-gpu=uuid --format=csv,noheader 2>/dev/null | tr -d ' \r' | grep -v '^$' || true)"
if [[ "${vistas,,}" != "${VLLM_GPU_UUID,,}" ]]; then
  docker stop -t 10 "$VLLM_CONTAINER" >/dev/null 2>&1 || true
  abortar "O container enxerga '$(paste -sd, - <<< "$vistas")' em vez de exatamente ${VLLM_GPU_UUID}. Container PARADO. Investigue antes de subir de novo."
fi
ok "Container enxerga só ${VLLM_GPU_UUID}."

DEPOIS="$(procs_gpu0)" || abortar "nvidia-smi falhou ao ler a GPU 0."
if [[ "$ANTES" != "$DEPOIS" ]]; then
  aviso "Processos na GPU 0: ${ANTES} antes, ${DEPOIS} agora. Rode a prova de isolamento (RUNBOOK, seção 10)."
else
  ok "GPU 0 com ${DEPOIS} processo(s), como antes."
fi
info "Acompanhe: docker compose -p ${COMPOSE_PROJECT} logs -f --tail 100 vllm   |   depois: ./scripts/smoke_test.sh"
