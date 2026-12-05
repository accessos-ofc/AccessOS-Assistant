#!/usr/bin/env bash
# Baixa o snapshot BF16 do modelo base, na revisão fixada em BASE_MODEL_REVISION,
# para ASSISTANT_DATA_DIR/models/BASE_MODEL_DIRNAME.
#
# Roda dentro da própria imagem do vLLM (nada é instalado no host), SEM GPU:
# runtime runc + NVIDIA_VISIBLE_DEVICES=void, CPU fixada no NUMA1.
# É o único passo que acessa a internet; o serviço roda com HF_HUB_OFFLINE=1.
#
# No modo nativo (MODO_EXECUCAO=nativo, padrão) delega para nativo/baixar_modelo.sh,
# que usa o huggingface_hub do venv-vllm (sem Docker).
#
# Uso: ./scripts/download_model.sh
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
carregar_env
if [[ "$(modo_execucao)" == "nativo" ]]; then
  exec "${DEPLOY_DIR}/nativo/baixar_modelo.sh" "$@"
fi
exigir_comando docker

e_placeholder "${ASSISTANT_DATA_DIR:-}" && abortar "Preencha ASSISTANT_DATA_DIR no .env."
e_placeholder "${BASE_MODEL_ID:-}" && abortar "Preencha BASE_MODEL_ID no .env."
[[ "${BASE_MODEL_REVISION:-}" =~ ^[0-9a-f]{40}$ ]] \
  || abortar "BASE_MODEL_REVISION precisa ser um hash de commit de 40 caracteres (ver comentário no .env.example)."
[[ "${VLLM_IMAGE:-}" == *"@sha256:"* ]] || abortar "VLLM_IMAGE precisa ter digest (@sha256:...)."

DIRNAME="${BASE_MODEL_DIRNAME:-Qwen3.5-9B}"
MODELS_DIR="${ASSISTANT_DATA_DIR}/models"
DESTINO="${MODELS_DIR}/${DIRNAME}"

for d in "$MODELS_DIR" "${ASSISTANT_DATA_DIR}/cache/huggingface" "${ASSISTANT_DATA_DIR}/cache/vllm"; do
  [[ -d "$d" ]] || abortar "Diretório ${d} não existe. Rode antes scripts/preparar_dados.sh."
done
[[ -f "${ASSISTANT_DATA_DIR}/.accessos-assistant" ]] || abortar "${ASSISTANT_DATA_DIR} não foi preparado por scripts/preparar_dados.sh."

if [[ -f "${DESTINO}/.accessos-revision" ]] && [[ "$(cat "${DESTINO}/.accessos-revision")" == "$BASE_MODEL_REVISION" ]]; then
  ok "Modelo já baixado em ${DESTINO} (revisão ${BASE_MODEL_REVISION}). Nada a fazer."
  exit 0
fi

# Disco: o download grava ~19 GB (+ SHA256SUMS). Precisa sobrar a reserva da produção.
RESERVA_GB="${PREFLIGHT_RESERVA_PRODUCAO_GB:-40}"
PREVISTO_GB=25
livre="$(df -P -B1G "$MODELS_DIR" | awk 'NR == 2 {print $4}')"
[[ "$livre" =~ ^[0-9]+$ ]] || abortar "Não foi possível medir o disco livre em ${MODELS_DIR}."
if (( livre - PREVISTO_GB < RESERVA_GB )); then
  abortar "Disco de ${MODELS_DIR}: ${livre} GB livres; o download precisa de ~${PREVISTO_GB} GB e deixaria menos que a reserva da produção (${RESERVA_GB} GB)."
fi
ok "Disco de ${MODELS_DIR}: ${livre} GB livres (download ~${PREVISTO_GB} GB, reserva ${RESERVA_GB} GB)."

# A imagem já precisa estar no host (pull explícito, depois do preflight): nada de pull implícito.
docker image inspect "$VLLM_IMAGE" >/dev/null 2>&1 \
  || abortar "Imagem ${VLLM_IMAGE%%@*} não está no host. Rode ./scripts/preflight.sh e depois: docker pull \"\$VLLM_IMAGE\" (RUNBOOK, seção 6)."

# O token (opcional) nunca vai na linha de comando (ps, /proc/<pid>/cmdline) nem
# no ambiente do container (docker inspect): vai num arquivo temporário 0600,
# montado somente leitura e apagado no fim.
TOKEN_ARGS=()
if [[ -n "${HF_TOKEN:-}" ]]; then
  ARQ_TOKEN="$(mktemp)"
  trap 'rm -f "$ARQ_TOKEN"' EXIT
  chmod 600 "$ARQ_TOKEN"
  printf '%s' "$HF_TOKEN" > "$ARQ_TOKEN"
  TOKEN_ARGS=(-v "${ARQ_TOKEN}:/run/secrets/hf_token:ro")
fi
unset HF_TOKEN

info "Baixando ${BASE_MODEL_ID}@${BASE_MODEL_REVISION} para ${DESTINO} (~19 GB)..."
docker run --rm --pull=never \
  --name accessos-assistant-download \
  --runtime runc \
  -e NVIDIA_VISIBLE_DEVICES=void \
  --cpuset-cpus "${VLLM_CPUSET:-16-31,48-63}" \
  --memory 8g \
  --user "$(id -u):$(id -g)" \
  -e HOME=/tmp \
  -e HF_HOME=/tmp/hf \
  --label br.com.accessos.componente=assistant-download \
  --log-opt max-size=10m --log-opt max-file=2 \
  "${TOKEN_ARGS[@]}" \
  -e HF_HUB_DISABLE_TELEMETRY=1 \
  -e DO_NOT_TRACK=1 \
  -e MODELO="$BASE_MODEL_ID" \
  -e REVISAO="$BASE_MODEL_REVISION" \
  -e DESTINO="/models/${DIRNAME}" \
  -v "${MODELS_DIR}:/models" \
  --entrypoint python3 \
  "$VLLM_IMAGE" -c '
import json, os, sys
from huggingface_hub import snapshot_download
destino = snapshot_download(
    repo_id=os.environ["MODELO"],
    revision=os.environ["REVISAO"],
    local_dir=os.environ["DESTINO"],
    token=(open("/run/secrets/hf_token").read().strip() if os.path.exists("/run/secrets/hf_token") else None),
)
cfg = json.load(open(os.path.join(destino, "config.json")))
arqs = cfg.get("architectures") or []
print("[download] architectures:", arqs)
if "Qwen3_5ForConditionalGeneration" not in arqs:
    print("[download] AVISO: arquitetura inesperada para o vLLM 0.34", file=sys.stderr)
for f in ("tokenizer_config.json", "chat_template.jinja"):
    print("[download]", f, "presente" if os.path.exists(os.path.join(destino, f)) else "AUSENTE")
import hashlib
linhas = []
for f in sorted(os.listdir(destino)):
    if f.endswith(".safetensors"):
        h = hashlib.sha256()
        with open(os.path.join(destino, f), "rb") as fh:
            for bloco in iter(lambda: fh.read(1 << 24), b""):
                h.update(bloco)
        linhas.append(h.hexdigest() + "  " + f)
with open(os.path.join(destino, "SHA256SUMS"), "w") as fh:
    fh.write("\n".join(linhas) + "\n")
print("[download] SHA256SUMS com", len(linhas), "arquivos")
with open(os.path.join(destino, ".accessos-revision"), "w") as fh:
    fh.write(os.environ["REVISAO"])
print("[download] concluído em", destino)
'

ok "Modelo em ${DESTINO}."
info "Tamanho: $(du -sh "$DESTINO" | awk '{print $1}')"
info "Hashes dos pesos (registro do experimento): ${DESTINO}/SHA256SUMS"
