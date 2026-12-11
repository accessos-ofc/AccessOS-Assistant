#!/usr/bin/env bash
# Roda o fine-tuning LoRA do AccessOS Assistant em container, no servidor GPU
# (modo Docker). Com MODO_EXECUCAO=nativo no deploy/.env (padrão), repassa o
# comando para deploy/nativo/treinar.sh, que roda o mesmo train.py no venv-treino.
#
# Uso (a partir de qualquer pasta):
#   training/run_train.sh gerar [N]               # gera e valida o dataset no host (Python 3, só stdlib)
#   training/run_train.sh destilar [N]            # replay geral PT-BR: respostas da BASE servida no vLLM (host, só stdlib)
#   training/run_train.sh ambiente                # versões da imagem de treino (sem GPU, sem rede)
#   training/run_train.sh tokens [nome]           # mede tamanhos e mostra a máscara de loss (sem GPU)
#   training/run_train.sh carga [nome]            # 20 passos: adaptador para o teste de carga no vLLM
#   training/run_train.sh smoke [nome]            # 40 passos: VRAM de pico, tokens/s, h/época
#   training/run_train.sh completo <nome> [--retomar] [--sem-mistura]
#
# Variáveis (lidas de deploy/.env sem executar o arquivo; as do shell têm prioridade):
#   TRAIN_GPU_UUID (obrigatória), TRAIN_GPU_UUID_2 (só backend trl/FSDP2),
#   TRAIN_CPUSET, TRAIN_CPUSET_MEMS, UNSLOTH_IMAGE, TRL_IMAGE, ASSISTANT_DATA_DIR,
#   BASE_MODEL_DIRNAME, BASE_MODEL_REVISION.
# Opcionais só deste script:
#   TREINO_BACKEND=unsloth|trl      (padrão: backend do config.yaml, unsloth)
#   TRAIN_DATA_DIR=<dir>            (padrão: training/data)
#   TRAIN_OUTPUT_DIR=<dir>          (padrão: training/output)
#   TRAIN_MEM_LIMIT=96g TRAIN_SHM_SIZE=16g
#   TRAIN_CONTAINER_USER=<uid:gid>  (padrão: o usuário que roda o script; "imagem" = usuário da imagem)
#
# Regras: GPU fixada por UUID (o runtime padrão "nvidia" entregaria todas as GPUs,
# inclusive a GPU 0 do FindFace); CPU e memória no nó NUMA1; --network none;
# --rm; --pull=never (imagem baixada antes, de forma explícita, depois do
# preflight); logs do Docker rotacionados; nome de projeto próprio
# (accessos-assistant-treino); preflight antes de tudo o que usa GPU.
set -euo pipefail

TRAINING_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${TRAINING_DIR}/.." && pwd)"
# shellcheck source=../deploy/scripts/lib.sh
source "${REPO_ROOT}/deploy/scripts/lib.sh"

PROJETO_TREINO="accessos-assistant-treino"
CMD="${1:-}"
[[ -n "$CMD" ]] || { sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 1; }
shift || true

# Modo nativo (MODO_EXECUCAO=nativo no deploy/.env, o padrão): delega tudo para
# deploy/nativo/treinar.sh (venv-treino em ASSISTANT_DATA_DIR, sem Docker). Sem
# deploy/.env, "gerar" continua funcionando aqui (só Python, em training/data).
if [[ -n "${ENV_FILES:-}" || -f "${DEPLOY_DIR}/.env" ]]; then
  carregar_env
  if [[ "$(modo_execucao)" == "nativo" ]]; then
    exec "${REPO_ROOT}/deploy/nativo/treinar.sh" "$CMD" "$@"
  fi
fi

DATA_DIR="${TRAIN_DATA_DIR:-${TRAINING_DIR}/data}"
OUTPUT_DIR="${TRAIN_OUTPUT_DIR:-${TRAINING_DIR}/output}"

# ---------------------------------------------------------------------------
# gerar: não precisa de Docker nem de GPU
# ---------------------------------------------------------------------------
if [[ "$CMD" == "gerar" ]]; then
  N="${1:-20000}"  # rodada 5: 20.000 (seed 3407, padrão do generate.py)
  exigir_comando python3
  mkdir -p "$DATA_DIR"
  python3 "${TRAINING_DIR}/dataset/generate.py" --n "$N" --saida "$DATA_DIR"
  python3 "${TRAINING_DIR}/dataset/validate.py" --max-erros 5 "${DATA_DIR}/train.jsonl" "${DATA_DIR}/valid.jsonl" > "${DATA_DIR}/validacao.json" \
    || { falha "Validação reprovou: veja ${DATA_DIR}/validacao.json"; exit 1; }
  ok "Dataset em ${DATA_DIR} (estatísticas em stats.json, validação em validacao.json)."
  exit 0
fi

# ---------------------------------------------------------------------------
# destilar: replay geral PT-BR gerado pela BASE (sem LoRA) servida no vLLM.
# Não usa Docker nem GPU diretamente: só HTTP para 127.0.0.1 (deploy/ no ar,
# LORA desligado ou servindo também a base pelo nome VLLM_SERVED_MODEL_NAME).
# ---------------------------------------------------------------------------
if [[ "$CMD" == "destilar" ]]; then
  N="${1:-2200}"
  exigir_comando python3
  carregar_env
  mkdir -p "$DATA_DIR"
  python3 "${TRAINING_DIR}/dataset/destilar_geral.py" --n "$N" --saida "${DATA_DIR}/geral_ptbr.jsonl" \
    --url "$(vllm_url)/v1" --modelo "${VLLM_SERVED_MODEL_NAME:-accessos-assistant}"
  exit 0
fi

exigir_comando docker
carregar_env

NOME=""
EXTRA=()
case "$CMD" in
  ambiente) ;;
  tokens) NOME="${1:-tokens-$(date +%Y%m%d-%H%M%S)}" ;;
  carga)  NOME="${1:-carga-$(date +%Y%m%d-%H%M%S)}"; EXTRA+=(--carga) ;;
  smoke)  NOME="${1:-smoke-$(date +%Y%m%d-%H%M%S)}"; EXTRA+=(--smoke) ;;
  completo)
    NOME="${1:-}"; [[ -n "$NOME" ]] || abortar "Informe o nome do experimento: run_train.sh completo accessos-lora-v1"
    for opc in "${@:2}"; do
      case "$opc" in
        --retomar) EXTRA+=(--retomar) ;;
        --sem-mistura) EXTRA+=(--sem-mistura) ;;
        *) abortar "Opção desconhecida para completo: ${opc}" ;;
      esac
    done
    if [[ " ${EXTRA[*]} " != *" --sem-mistura "* && ! -f "${DATA_DIR}/geral_ptbr.jsonl" ]]; then
      abortar "Falta o replay geral PT-BR (${DATA_DIR}/geral_ptbr.jsonl). Rode antes: training/run_train.sh destilar (com o vLLM base no ar), ou use --sem-mistura conscientemente."
    fi
    ;;
  *) abortar "Comando desconhecido '${CMD}'. Use: gerar, destilar, ambiente, tokens, carga, smoke ou completo." ;;
esac
[[ -z "$NOME" || "$NOME" =~ ^[A-Za-z0-9._-]+$ ]] || abortar "Nome inválido: ${NOME}"

BACKEND="${TREINO_BACKEND:-unsloth}"
case "$BACKEND" in
  unsloth) IMAGEM="${UNSLOTH_IMAGE:-}" ;;
  trl)     IMAGEM="${TRL_IMAGE:-}" ;;
  *) abortar "TREINO_BACKEND inválido: ${BACKEND} (use unsloth ou trl)." ;;
esac
# Aceita repo@sha256:<digest> (registro) ou sha256:<id> (imagem local construída com Dockerfile.train).
[[ "$IMAGEM" == *"@sha256:"* || "$IMAGEM" =~ ^sha256:[0-9a-f]{64}$ ]] \
  || abortar "Imagem de treino sem digest (UNSLOTH_IMAGE/TRL_IMAGE no deploy/.env precisam de @sha256: ou ser um ID sha256: local)."
# Nada de pull implícito (o docker run usa --pull=never): o pull de ~15-20 GB é
# um passo explícito, feito depois do preflight, que mede o disco do Docker.
if ! docker image inspect "$IMAGEM" >/dev/null 2>&1; then
  abortar "Imagem ${IMAGEM%%@*} não está no host. Rode: deploy/scripts/preflight.sh treino (com TREINO_BACKEND=${BACKEND}) e, aprovado, docker pull \"${IMAGEM}\"."
fi
if [[ "$BACKEND" == "trl" && "$CMD" =~ ^(carga|smoke|completo)$ ]] && e_placeholder "${TRAIN_GPU_UUID_2:-}"; then
  # Sem a CE em blocos da Unsloth e com os pesos BF16 do 9B (~19 GB) numa L4 só, o
  # plano B não cabe: ele existe para rodar com FSDP2 em duas GPUs (3 e 4).
  abortar "TREINO_BACKEND=trl exige TRAIN_GPU_UUID_2 preenchido (FSDP2 em 2 GPUs). Numa GPU só, os pesos BF16 do 9B quase enchem a L4."
fi
export TREINO_BACKEND="$BACKEND" TRAIN_OUTPUT_DIR="$OUTPUT_DIR"

e_placeholder "${ASSISTANT_DATA_DIR:-}" && abortar "Preencha ASSISTANT_DATA_DIR no deploy/.env."
MODELO_DIR="${ASSISTANT_DATA_DIR}/models/${BASE_MODEL_DIRNAME:-Qwen3.5-9B}"
if [[ "$CMD" != "ambiente" ]]; then
  [[ -f "${MODELO_DIR}/config.json" ]] || abortar "Modelo base não encontrado em ${MODELO_DIR}. Rode deploy/scripts/download_model.sh."
  rev_local="$(cat "${MODELO_DIR}/.accessos-revision" 2>/dev/null || true)"
  [[ "$rev_local" == "${BASE_MODEL_REVISION:-}" ]] \
    || abortar "Revisão do modelo em disco ('${rev_local}') difere de BASE_MODEL_REVISION ('${BASE_MODEL_REVISION:-}')."
  [[ -f "${DATA_DIR}/train.jsonl" && -f "${DATA_DIR}/valid.jsonl" ]] \
    || abortar "Dataset não encontrado em ${DATA_DIR}. Rode: training/run_train.sh gerar"
fi

# ---------------------------------------------------------------------------
# GPU: só para carga/smoke/completo
# ---------------------------------------------------------------------------
USA_GPU=0
if [[ "$CMD" == "carga" || "$CMD" == "smoke" || "$CMD" == "completo" ]]; then USA_GPU=1; fi

GPU_ARGS=()
UUIDS=""
if (( USA_GPU )); then
  e_placeholder "${TRAIN_GPU_UUID:-}" && abortar "TRAIN_GPU_UUID não está preenchido no deploy/.env."
  UUIDS="$TRAIN_GPU_UUID"
  if [[ "$BACKEND" == "trl" ]] && ! e_placeholder "${TRAIN_GPU_UUID_2:-}"; then
    UUIDS="${TRAIN_GPU_UUID},${TRAIN_GPU_UUID_2}"
  fi
  info "Preflight de treino (deploy/scripts/preflight.sh treino)..."
  "${REPO_ROOT}/deploy/scripts/preflight.sh" treino || abortar "Preflight reprovado. Nada foi iniciado."
  GPU_ARGS=(--runtime nvidia --gpus "\"device=${UUIDS}\""
            -e "NVIDIA_VISIBLE_DEVICES=${UUIDS}" -e "NVIDIA_DRIVER_CAPABILITIES=compute,utility")
else
  # Sem GPU: runtime runc e NVIDIA_VISIBLE_DEVICES=void (a imagem pode trazer "all").
  GPU_ARGS=(--runtime runc -e "NVIDIA_VISIBLE_DEVICES=void")
fi

CONTAINER="${PROJETO_TREINO}-${CMD}${NOME:+-${NOME}}"
CONTAINER="${CONTAINER:0:120}"
[[ -z "$(docker ps -a -q --filter "name=^${CONTAINER}$")" ]] || abortar "Já existe um container ${CONTAINER}. Remova-o ou use outro nome."

USUARIO_ARGS=()
case "${TRAIN_CONTAINER_USER:-}" in
  "")     USUARIO_ARGS=(--user "$(id -u):$(id -g)") ;;
  imagem) USUARIO_ARGS=() ;;
  *)      USUARIO_ARGS=(--user "${TRAIN_CONTAINER_USER}") ;;
esac

mkdir -p "$OUTPUT_DIR"
if [[ -n "$NOME" ]]; then mkdir -p "${OUTPUT_DIR}/${NOME}/logs"; fi

DOCKER_ARGS=(
  run --rm --pull=never --name "$CONTAINER"
  --log-opt max-size=50m --log-opt max-file=3
  --label "com.docker.compose.project=${PROJETO_TREINO}"
  --label "br.com.accessos.componente=assistant-treino"
  "${GPU_ARGS[@]}"
  --cpuset-cpus "${TRAIN_CPUSET:-16-31,48-63}"
  --cpuset-mems "${TRAIN_CPUSET_MEMS:-1}"
  --memory "${TRAIN_MEM_LIMIT:-96g}"
  --shm-size "${TRAIN_SHM_SIZE:-16g}"
  --oom-score-adj 500
  --pids-limit 4096
  --security-opt no-new-privileges:true
  --network none
  "${USUARIO_ARGS[@]}"
  -e HOME=/tmp -e HF_HOME=/tmp/hf -e PYTHONUNBUFFERED=1
  -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -e HF_HUB_DISABLE_TELEMETRY=1 -e HF_DATASETS_OFFLINE=1
  -e DO_NOT_TRACK=1 -e WANDB_DISABLED=true -e WANDB_MODE=disabled
  -e UNSLOTH_COMPILE_LOCATION=/tmp/unsloth_compiled_cache
  -e "TREINO_BACKEND=${BACKEND}"
  -e "BASE_MODEL_REVISION=${BASE_MODEL_REVISION:-}"
  -e "GPUS_ESPERADAS=${UUIDS}"
  -v "${TRAINING_DIR}:/workspace/training:ro"
  -v "${REPO_ROOT}/shared:/workspace/shared:ro"
  -v "${OUTPUT_DIR}:/workspace/output"
  -w /workspace/output
  --entrypoint /bin/bash
)
if [[ "$CMD" != "ambiente" ]]; then
  DOCKER_ARGS+=(-v "${MODELO_DIR}:/models/base:ro" -v "${DATA_DIR}:/workspace/data:ro")
fi

# Script executado dentro do container. Confere as GPUs visíveis ANTES de tudo.
read -r -d '' DENTRO <<'SH' || true
set -euo pipefail
PY="$(command -v python || command -v python3)"
if [[ -n "${GPUS_ESPERADAS:-}" ]]; then
  vistas="$(nvidia-smi --query-gpu=uuid --format=csv,noheader | sort | paste -sd, -)"
  esperadas="$(tr ',' '\n' <<< "$GPUS_ESPERADAS" | sort | paste -sd, -)"
  if [[ "$vistas" != "$esperadas" ]]; then
    echo "[treino] ABORTADO: GPUs visíveis no container ($vistas) diferem das esperadas ($esperadas)." >&2
    exit 3
  fi
  echo "[treino] GPUs no container: $vistas"
fi
case "$1" in
  ambiente)
    "$PY" -m pip list 2>/dev/null
    echo "---"
    "$PY" - <<'PYEOF'
import importlib.util as u
for m in ("torch", "transformers", "trl", "peft", "unsloth", "bitsandbytes", "fla", "causal_conv1d", "accelerate", "yaml", "safetensors"):
    print(f"{m:15s}", "OK" if u.find_spec(m) else "AUSENTE")
PYEOF
    ;;
  fsdp2)
    shift
    exec "$PY" -m accelerate.commands.launch --config_file /workspace/training/accelerate_fsdp2.yaml \
      --num_processes "$(tr ',' '\n' <<< "$GPUS_ESPERADAS" | grep -c .)" /workspace/training/train.py "$@"
    ;;
  treino)
    shift
    exec "$PY" /workspace/training/train.py "$@"
    ;;
  *)
    echo "[treino] modo interno desconhecido: $1" >&2
    exit 2
    ;;
esac
SH

# Estado da GPU 0 (FindFace) antes, para comparar depois. Falha do nvidia-smi
# aborta (não vira "0 processos" em silêncio).
estado_gpu0() {
  local u0 apps
  u0="$(nvidia-smi --query-gpu=index,uuid --format=csv,noheader | awk -F', *' '$1=="0"{print $2}')" || return 1
  [[ -n "$u0" ]] || return 1
  apps="$(nvidia-smi --query-compute-apps=gpu_uuid --format=csv,noheader)" || return 1
  printf '%s procs=%s' "$u0" "$(grep -c -- "$u0" <<< "$apps" || true)"
}
ANTES=""
if (( USA_GPU )); then
  exigir_comando nvidia-smi
  ANTES="$(estado_gpu0)" || abortar "nvidia-smi falhou ao ler a GPU 0; não é seguro iniciar o treino."
  info "GPU 0 antes: ${ANTES}"
fi

case "$CMD" in
  ambiente)
    ARQ="${OUTPUT_DIR}/ambiente-${BACKEND}-$(date +%Y%m%d-%H%M%S).txt"
    docker "${DOCKER_ARGS[@]}" "$IMAGEM" -c "$DENTRO" bash ambiente | tee "$ARQ"
    ok "Versões salvas em ${ARQ}. Confira fla e causal_conv1d (kernels do Gated DeltaNet)."
    exit 0
    ;;
  tokens) ARGS_TREINO=(--config /workspace/training/config.yaml --nome "$NOME" --so-tokenizar) ;;
  *)      ARGS_TREINO=(--config /workspace/training/config.yaml --nome "$NOME" "${EXTRA[@]}") ;;
esac

MODO_DENTRO="treino"
if [[ "$BACKEND" == "trl" && "$UUIDS" == *","* ]]; then
  MODO_DENTRO="fsdp2"
fi

info "Container ${CONTAINER} | imagem ${IMAGEM%%@*} | backend ${BACKEND} | GPU(s) ${UUIDS:-nenhuma}"
info "Saída em ${OUTPUT_DIR}/${NOME}"
set +e
docker "${DOCKER_ARGS[@]}" "$IMAGEM" -c "$DENTRO" bash "$MODO_DENTRO" "${ARGS_TREINO[@]}" 2>&1 \
  | tee -a "${OUTPUT_DIR}/${NOME}/logs/console.log"
STATUS="${PIPESTATUS[0]}"
set -e

if [[ -n "$ANTES" ]]; then
  DEPOIS="$(estado_gpu0)" || DEPOIS="(nvidia-smi falhou)"
  info "GPU 0 depois: ${DEPOIS}"
  [[ "$ANTES" == "$DEPOIS" ]] || aviso "O número de processos na GPU 0 mudou (antes: ${ANTES}; depois: ${DEPOIS}). Confira com nvidia-smi se não foi o treino (não deveria: o container só enxerga ${UUIDS})."
fi
if (( STATUS != 0 )); then
  abortar "Treino terminou com código ${STATUS}. Log: ${OUTPUT_DIR}/${NOME}/logs/console.log"
fi
ok "Concluído. Relatório: ${OUTPUT_DIR}/${NOME}/ (adaptador em adapter/ quando houver treino)."
