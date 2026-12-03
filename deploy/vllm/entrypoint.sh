#!/usr/bin/env bash
# Entrypoint do container vLLM do AccessOS Assistant.
# 1. Guarda de GPU: aborta se o container não enxergar EXATAMENTE a GPU de
#    VLLM_GPU_UUID ou se enxergar a GPU proibida (GPU 0, FindFace).
# 2. Monta os argumentos de "vllm serve" a partir das variáveis de ambiente do
#    docker-compose.yml. O adaptador LoRA é opcional: se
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

args=(
  "${MODELO_DIR}"
  --served-model-name "${VLLM_SERVED_MODEL_NAME}"
  --host 0.0.0.0
  --port 8000
  --language-model-only
  --quantization "${VLLM_QUANTIZATION}"
  --kv-cache-dtype "${VLLM_KV_CACHE_DTYPE}"
  --max-model-len "${VLLM_MAX_MODEL_LEN}"
  --gpu-memory-utilization "${VLLM_GPU_MEMORY_UTILIZATION}"
  --max-num-seqs "${VLLM_MAX_NUM_SEQS}"
  --max-cudagraph-capture-size "${VLLM_MAX_CUDAGRAPH_CAPTURE_SIZE}"
  --generation-config vllm
  --enable-auto-tool-choice
  --tool-call-parser "${VLLM_TOOL_CALL_PARSER}"
  --reasoning-parser "${VLLM_REASONING_PARSER}"
  --default-chat-template-kwargs '{"enable_thinking": false}'
  --enable-lora
  --max-lora-rank "${VLLM_MAX_LORA_RANK}"
  --max-loras 1
  --max-cpu-loras 2
)

if [[ -f "${ADAPTADOR_DIR}/adapter_config.json" ]]; then
  lora_json="$(printf '{"name":"%s","path":"%s","base_model_name":"%s"}' \
    "${LORA_NAME}" "${ADAPTADOR_DIR}" "${VLLM_SERVED_MODEL_NAME}")"
  args+=(--lora-modules "${lora_json}")
  echo "[entrypoint] Adaptador LoRA: ${LORA_NAME} <- ${ADAPTADOR_DIR}"
else
  echo "[entrypoint] Nenhum adaptador em ${ADAPTADOR_DIR}; subindo só o modelo base (${VLLM_SERVED_MODEL_NAME})."
fi

# Variantes de avaliação A/B (ex.: "--kv-cache-dtype fp8"); separadas por espaço.
if [[ -n "${VLLM_EXTRA_ARGS:-}" ]]; then
  read -r -a extras <<< "${VLLM_EXTRA_ARGS}"
  args+=("${extras[@]}")
fi

echo "[entrypoint] vllm serve ${args[*]}"
exec vllm serve "${args[@]}"
