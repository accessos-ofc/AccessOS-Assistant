#!/usr/bin/env bash
# Entrypoint do container vLLM do AccessOS Assistant.
# 1. Guarda de GPU: aborta se o container não enxergar EXATAMENTE a GPU de
#    VLLM_GPU_UUID ou se enxergar a GPU proibida (GPU 0, FindFace).
# 2. Monta os argumentos de "vllm serve" (vllm/argumentos.sh, o mesmo do modo
#    nativo) a partir das variáveis de ambiente do docker-compose.yml. O
#    adaptador LoRA é opcional: se
#    /adapters/<LORA_ADAPTER_VERSION>/adapter_config.json não existir, o serviço
#    sobe apenas com o modelo base (útil para a linha de base da avaliação).
set -euo pipefail

MODELO_DIR="/models/base"
ADAPTADOR_DIR="/adapters/${LORA_ADAPTER_VERSION:-v1}"

erro() { echo "[entrypoint] ERRO: $*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# Guarda de GPU. Roda ANTES de qualquer import de torch/vLLM (só NVML via
# nvidia-smi, que não cria contexto CUDA). Falha fechada: sem nvidia-smi, sem
# as variáveis ou com qualquer divergência, o container sai sem tocar a GPU.
# ---------------------------------------------------------------------------
formato_uuid='^GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
esperada="${VLLM_GPU_UUID_ESPERADA:-}"
proibida="${GPU_PROIBIDA_UUID:-}"
[[ "$esperada" =~ $formato_uuid ]] || erro "VLLM_GPU_UUID_ESPERADA ausente ou sem formato de UUID ('${esperada}'). Confira VLLM_GPU_UUID no .env."
# "nenhuma" só existe para máquina dedicada com uma única GPU (o preflight confere isso).
if [[ "$proibida" != "nenhuma" ]]; then
  [[ "$proibida" =~ $formato_uuid ]] || erro "GPU_PROIBIDA_UUID ausente ou sem formato de UUID ('${proibida}'). Preencha com o UUID da GPU 0 no .env."
  [[ "${esperada,,}" != "${proibida,,}" ]] || erro "VLLM_GPU_UUID é a GPU proibida (GPU 0, FindFace). Abortado sem usar a GPU."
fi
command -v nvidia-smi >/dev/null 2>&1 || erro "nvidia-smi não existe no container: sem ele não dá para provar qual GPU está visível. Abortado."
vistas="$(nvidia-smi --query-gpu=uuid --format=csv,noheader 2>&1)" || erro "nvidia-smi --query-gpu falhou: ${vistas}"
vistas="$(tr -d ' \r' <<< "$vistas" | grep -v '^$' || true)"
if [[ "$proibida" != "nenhuma" ]] && grep -qiFx -- "$proibida" <<< "$vistas"; then
  erro "o container enxerga a GPU proibida ${proibida} (GPU 0, FindFace). Abortado antes de carregar o vLLM."
fi
if [[ "${vistas,,}" != "${esperada,,}" ]]; then
  erro "GPUs visíveis no container ($(paste -sd, - <<< "$vistas")) diferem de exatamente VLLM_GPU_UUID=${esperada}. Abortado."
fi
echo "[entrypoint] GPU visível conferida: ${vistas} (única, igual a VLLM_GPU_UUID; GPU proibida ausente)."

if [[ ! -f "${MODELO_DIR}/config.json" ]]; then
  erro "${MODELO_DIR}/config.json não existe. Rode deploy/scripts/download_model.sh antes de subir."
fi

# Mesma montagem de argumentos do modo nativo (nativo/subir_vllm.sh).
# shellcheck source=argumentos.sh
source "$(dirname "${BASH_SOURCE[0]}")/argumentos.sh"
montar_args_vllm "${MODELO_DIR}" 0.0.0.0 8000 /adapters || erro "VLLM_EXTRA_ARGS inválido (veja acima)."
args=("${VLLM_ARGS[@]}")
if [[ -n "${VLLM_ADAPTADOR_DIR}" ]]; then
  echo "[entrypoint] Adaptador LoRA: ${LORA_NAME} <- ${VLLM_ADAPTADOR_DIR}"
else
  echo "[entrypoint] Nenhum adaptador em ${ADAPTADOR_DIR}; subindo só o modelo base (${VLLM_SERVED_MODEL_NAME})."
fi

echo "[entrypoint] vllm serve ${args[*]}"
exec vllm serve "${args[@]}"
