# shellcheck shell=bash
# Variáveis definidas aqui são lidas por quem carrega este arquivo.
# shellcheck disable=SC2034
# Montagem ÚNICA dos argumentos de "vllm serve" do AccessOS Assistant, usada nos
# dois modos de execução:
#   - Docker: vllm/entrypoint.sh (dentro do container);
#   - nativo: nativo/subir_vllm.sh (venv-vllm em ASSISTANT_DATA_DIR).
# Uso: source argumentos.sh; montar_args_vllm <modelo_dir> <host> <porta> <adaptadores_dir>
# Resultado no array VLLM_ARGS. Lê as variáveis VLLM_* / LORA_* do ambiente (os
# padrões abaixo são os mesmos do docker-compose.yml e do .env.example).
# O adaptador LoRA é opcional: se <adaptadores_dir>/<LORA_ADAPTER_VERSION>/adapter_config.json
# não existir, o serviço sobe só com o modelo base (linha de base da avaliação).
# Define também VLLM_ADAPTADOR_DIR (vazio se não houver adaptador).
# Retorna 1 (com a mensagem em stderr) se VLLM_EXTRA_ARGS tentar mudar host/porta.

montar_args_vllm() {
  local modelo_dir="$1" host="$2" porta="$3" adaptadores="$4"
  local adaptador_dir="${adaptadores%/}/${LORA_ADAPTER_VERSION:-v1}"
  local servido="${VLLM_SERVED_MODEL_NAME:-accessos-assistant}"
  VLLM_ARGS=(
    "${modelo_dir}"
    --served-model-name "${servido}"
    --host "${host}"
    --port "${porta}"
    --language-model-only
    --quantization "${VLLM_QUANTIZATION:-fp8_per_tensor}"
    --kv-cache-dtype "${VLLM_KV_CACHE_DTYPE:-auto}"
    --max-model-len "${VLLM_MAX_MODEL_LEN:-32768}"
    --gpu-memory-utilization "${VLLM_GPU_MEMORY_UTILIZATION:-0.85}"
    --max-num-seqs "${VLLM_MAX_NUM_SEQS:-16}"
    --max-cudagraph-capture-size "${VLLM_MAX_CUDAGRAPH_CAPTURE_SIZE:-32}"
    --generation-config vllm
    --enable-auto-tool-choice
    --tool-call-parser "${VLLM_TOOL_CALL_PARSER:-qwen3_coder}"
    --reasoning-parser "${VLLM_REASONING_PARSER:-qwen3}"
    --default-chat-template-kwargs '{"enable_thinking": false}'
    --enable-lora
    --max-lora-rank "${VLLM_MAX_LORA_RANK:-16}"
    --max-loras 1
    --max-cpu-loras 2
  )
  VLLM_ADAPTADOR_DIR=""
  if [[ -f "${adaptador_dir}/adapter_config.json" ]]; then
    local lora_json
    lora_json="$(printf '{"name":"%s","path":"%s","base_model_name":"%s"}' \
      "${LORA_NAME:-accessos-lora-v1}" "${adaptador_dir}" "${servido}")"
    VLLM_ARGS+=(--lora-modules "${lora_json}")
    VLLM_ADAPTADOR_DIR="${adaptador_dir}"
  fi
  # Variantes de avaliação A/B (ex.: "--kv-cache-dtype fp8"); separadas por espaço.
  # Vêm depois dos demais argumentos (a última ocorrência vence no argparse), por
  # isso NÃO podem mexer em onde o servidor escuta: --host, --port, --uds e
  # --config (um YAML pode trazer host/port) são recusados, inclusive abreviados
  # (o argparse aceita prefixos únicos, como "--hos"). No modo nativo o
  # --host 127.0.0.1 é a única barreira; no Docker há também a publicação da porta.
  if [[ -n "${VLLM_EXTRA_ARGS:-}" ]]; then
    local extras tok nome protegida
    read -r -a extras <<< "${VLLM_EXTRA_ARGS}"
    for tok in "${extras[@]}"; do
      [[ "$tok" == --?* ]] || continue
      nome="${tok%%=*}"
      (( ${#nome} >= 4 )) || continue
      for protegida in --host --port --uds --config; do
        if [[ "$protegida" == "$nome"* ]]; then
          echo "[argumentos] VLLM_EXTRA_ARGS não pode conter '${tok}': host, porta, socket e arquivo de config do servidor são fixados pelos scripts (127.0.0.1:VLLM_HOST_PORT no nativo)." >&2
          return 1
        fi
      done
    done
    VLLM_ARGS+=("${extras[@]}")
  fi
}
