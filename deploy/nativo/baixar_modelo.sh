#!/usr/bin/env bash
# Baixa o snapshot BF16 do modelo base no MODO NATIVO, na revisão fixada
# (BASE_MODEL_REVISION), para ASSISTANT_DATA_DIR/models/BASE_MODEL_DIRNAME, com o
# huggingface_hub do venv-vllm. Mesmo resultado do download do modo Docker:
# SHA256SUMS dos pesos e .accessos-revision (conferido pelo preflight, pelo
# subir_vllm.sh e pelo treinar.sh).
#
# Sem GPU (CUDA_VISIBLE_DEVICES vazio), CPUs no NUMA1, caches do Hugging Face e do
# Xet dentro de ASSISTANT_DATA_DIR. É o único passo que acessa o Hugging Face; o
# serviço e o treino rodam com HF_HUB_OFFLINE=1.
#
# O token (opcional, HF_TOKEN no .env) nunca vai na linha de comando nem no
# ambiente do processo: vai num arquivo 0600 em ASSISTANT_DATA_DIR/tmp, indicado
# por HF_TOKEN_PATH, apagado no fim.
#
# Uso: deploy/nativo/baixar_modelo.sh   (também chamado por scripts/download_model.sh no modo nativo)
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
nativo_exigir_preparado

e_placeholder "${BASE_MODEL_ID:-}" && abortar "Preencha BASE_MODEL_ID no .env."
[[ "${BASE_MODEL_REVISION:-}" =~ ^[0-9a-f]{40}$ ]] \
  || abortar "BASE_MODEL_REVISION precisa ser um hash de commit de 40 caracteres (ver comentário no .env.example)."
[[ -x "${VENV_VLLM}/bin/python" ]] || abortar "venv-vllm não instalado. Rode: deploy/nativo/instalar.sh vllm"

DESTINO="$MODELO_DIR"
if [[ -f "${DESTINO}/.accessos-revision" ]] && [[ "$(cat "${DESTINO}/.accessos-revision")" == "$BASE_MODEL_REVISION" ]]; then
  ok "Modelo já baixado em ${DESTINO} (revisão ${BASE_MODEL_REVISION}). Nada a fazer."
  exit 0
fi

PREVISTO_GB=25
RESERVA_GB="${PREFLIGHT_RESERVA_DADOS_GB:-20}"
livre="$(df -P -B1G "$N_MODELS" | awk 'NR == 2 {print $4}')"
[[ "$livre" =~ ^[0-9]+$ ]] || abortar "Não foi possível medir o disco livre em ${N_MODELS}."
(( livre - PREVISTO_GB >= RESERVA_GB )) \
  || abortar "Disco de dados: ${livre} GB livres; o download precisa de ~${PREVISTO_GB} GB e deixaria menos que PREFLIGHT_RESERVA_DADOS_GB=${RESERVA_GB} GB."
ok "Disco de ${N_MODELS}: ${livre} GB livres (download ~${PREVISTO_GB} GB)."

export CUDA_VISIBLE_DEVICES=""
unset HF_HUB_OFFLINE TRANSFORMERS_OFFLINE
if [[ -n "${HF_TOKEN:-}" ]]; then
  ARQ_TOKEN="$(mktemp "${N_TMP}/hf_token.XXXXXX")"
  trap 'rm -f "$ARQ_TOKEN"' EXIT
  chmod 600 "$ARQ_TOKEN"
  printf '%s' "$HF_TOKEN" > "$ARQ_TOKEN"
  export HF_TOKEN_PATH="$ARQ_TOKEN"
fi
unset HF_TOKEN

numa_prefixo "${VLLM_CPUSET:-16-31,48-63}" "${VLLM_CPUSET_MEMS:-1}" preferido
info "Baixando ${BASE_MODEL_ID}@${BASE_MODEL_REVISION} para ${DESTINO} (~19 GB) | ${NUMA_MODO}"
MODELO="$BASE_MODEL_ID" REVISAO="$BASE_MODEL_REVISION" DESTINO="$DESTINO" \
  "${NUMA_PREFIXO[@]}" nice -n 10 ionice -c2 -n7 "${VENV_VLLM}/bin/python" -I - <<'PY'
import hashlib, json, os, sys
from huggingface_hub import snapshot_download

destino = snapshot_download(
    repo_id=os.environ["MODELO"],
    revision=os.environ["REVISAO"],
    local_dir=os.environ["DESTINO"],
)
cfg = json.load(open(os.path.join(destino, "config.json")))
arqs = cfg.get("architectures") or []
print("[download] architectures:", arqs)
if "Qwen3_5ForConditionalGeneration" not in arqs:
    print("[download] AVISO: arquitetura inesperada para o vLLM 0.34", file=sys.stderr)
for f in ("tokenizer_config.json", "chat_template.jinja"):
    print("[download]", f, "presente" if os.path.exists(os.path.join(destino, f)) else "AUSENTE")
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
PY

ok "Modelo em ${DESTINO}."
info "Tamanho: $(du -sh "$DESTINO" | awk '{print $1}') | hashes dos pesos: ${DESTINO}/SHA256SUMS"
