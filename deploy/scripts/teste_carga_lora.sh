#!/usr/bin/env bash
# Teste de carga do adaptador LoRA no vLLM (RUNBOOK, seção 11). Só leitura:
# requisições HTTP em 127.0.0.1 e leitura do log do vLLM ("docker logs" no modo
# Docker; ASSISTANT_DATA_DIR/logs/vllm.log* da subida atual no modo nativo).
#
# Prova que o adaptador NÃO é um no-op. No vLLM 0.34 um módulo cujo nome não
# casa é pulado em silêncio (só aparece em log DEBUG) e o adaptador continua
# listado em /v1/models com o parent certo. Por isso este teste exige:
#   1. /v1/models lista o adaptador com parent = VLLM_SERVED_MODEL_NAME;
#   2. logprobs do 1º token diferem numericamente entre base e adaptador
#      (bem acima do ruído medido repetindo a base);
#   3. com VLLM_LOGGING_LEVEL=DEBUG: nenhum "No LoRA weights were applied",
#      nenhum módulo-alvo (qkv_proj, o_proj, gate_up_proj, down_proj) pulado, e
#      o número de módulos carregados igual ao esperado pelo adapter_model.safetensors.
#
# Uso: ./scripts/teste_carga_lora.sh [nome_do_adaptador]   (padrão: LORA_NAME do .env)
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
exigir_comando curl
exigir_comando python3
carregar_env
MODO="$(modo_execucao)"
[[ "$MODO" == "docker" ]] && exigir_comando docker

NOME="${1:-${LORA_NAME:-accessos-lora-v1}}"
BASE="${VLLM_SERVED_MODEL_NAME:-accessos-assistant}"
URL="$(vllm_url)"
ADAPTERS="${ADAPTERS_DIR:-./adapters}"
[[ "$ADAPTERS" = /* ]] || ADAPTERS="${DEPLOY_DIR}/${ADAPTERS#./}"
ST="${ADAPTERS}/${LORA_ADAPTER_VERSION:-v1}/adapter_model.safetensors"
[[ -f "$ST" ]] || abortar "Não achei ${ST} (LORA_ADAPTER_VERSION=${LORA_ADAPTER_VERSION:-v1})."

if [[ "$MODO" == "nativo" ]]; then
  # Nível com que o vLLM nativo atual subiu (gravado por nativo/subir_vllm.sh).
  INFO_NATIVO="${ASSISTANT_DATA_DIR:-/nao-definido}/run/vllm.info"
  vllm_nativo_vivo || abortar "O vLLM nativo não está rodando (deploy/nativo/subir_vllm.sh)."
  nivel="$(awk -F= '$1=="VLLM_LOGGING_LEVEL"{print $2}' "$INFO_NATIVO" 2>/dev/null || true)"
  RECRIAR_CMD="deploy/nativo/subir_vllm.sh --recriar"
else
  nivel="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$VLLM_CONTAINER" 2>/dev/null | awk -F= '$1=="VLLM_LOGGING_LEVEL"{print $2}')"
  RECRIAR_CMD="./scripts/subir.sh --recriar"
fi
if [[ "${nivel^^}" != "DEBUG" ]]; then
  abortar "O vLLM não está com VLLM_LOGGING_LEVEL=DEBUG (está '${nivel:-INFO}'). Defina no .env e rode ${RECRIAR_CMD}: sem DEBUG o vLLM não avisa módulos pulados."
fi
curl -fsS --max-time 5 "${URL}/health" >/dev/null || abortar "vLLM não responde em ${URL}/health."

python3 -I - "$URL" "$BASE" "$NOME" "${VLLM_API_KEY:-}" <<'PY' || abortar "Teste de carga REPROVADO (parent ou logprobs)."
import json, sys, urllib.request

url, base, nome, chave = sys.argv[1:5]
cab = {"Content-Type": "application/json"}
if chave:
    cab["Authorization"] = "Bearer " + chave

def chamar(caminho, corpo=None):
    req = urllib.request.Request(url + caminho, data=None if corpo is None else json.dumps(corpo).encode(), headers=cab)
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)

modelos = {m["id"]: m for m in chamar("/v1/models")["data"]}
if nome not in modelos:
    print("[FALHA] %s não está em /v1/models: %s" % (nome, sorted(modelos)), file=sys.stderr); sys.exit(1)
if modelos[nome].get("parent") != base:
    print("[FALHA] parent de %s é %r, esperado %r" % (nome, modelos[nome].get("parent"), base), file=sys.stderr); sys.exit(1)
print("[ OK ] %s em /v1/models com parent=%s" % (nome, base))

PERGUNTAS = [
    "Explique em duas frases o que é o livro do posto.",
    "Quantas vezes a placa ABC1D23 passou hoje?",
    "O que significa acesso negado por antipassback?",
]

def top(modelo, pergunta):
    r = chamar("/v1/chat/completions", {
        "model": modelo, "messages": [{"role": "user", "content": pergunta}],
        "temperature": 0, "max_tokens": 1, "logprobs": True, "top_logprobs": 5,
        "chat_template_kwargs": {"enable_thinking": False},
    })
    c = r["choices"][0]["logprobs"]["content"][0]
    return {t["token"]: t["logprob"] for t in c["top_logprobs"]}

def dif(a, b):
    comuns = set(a) & set(b)
    d = max((abs(a[t] - b[t]) for t in comuns), default=0.0)
    return d, set(a) != set(b)

maior, ruido = 0.0, 0.0
for p in PERGUNTAS:
    b1, b2, l = top(base, p), top(base, p), top(nome, p)
    r, _ = dif(b1, b2)
    d, outros = dif(b1, l)
    ruido = max(ruido, r)
    maior = max(maior, d if not outros else max(d, 1.0))
    print("[INFO] %-55s ruído base=%.2e | base x adaptador=%.2e%s" % (p[:55], r, d, " (top-5 diferente)" if outros else ""))
limiar = max(1e-3, 10 * ruido)
if maior <= limiar:
    print("[FALHA] logprobs do adaptador iguais aos da base (maior diferença %.2e <= %.2e): o LoRA não está sendo aplicado." % (maior, limiar), file=sys.stderr)
    sys.exit(1)
print("[ OK ] logprobs mudam com o adaptador (maior diferença %.2e > %.2e)." % (maior, limiar))
PY

# Módulos esperados: nomes do safetensors -> módulos empacotados do vLLM.
ESPERADOS="$(python3 -I - "$ST" <<'PY'
import json, re, struct, sys
with open(sys.argv[1], "rb") as fh:
    n = struct.unpack("<Q", fh.read(8))[0]
    chaves = [k for k in json.loads(fh.read(n)) if k != "__metadata__"]
pac = {"q_proj": "qkv_proj", "k_proj": "qkv_proj", "v_proj": "qkv_proj", "gate_proj": "gate_up_proj", "up_proj": "gate_up_proj"}
mods = set()
for k in chaves:
    m = re.search(r"\.layers\.(\d+)\.(.+)\.lora_[AB]", k)
    if m:
        partes = m.group(2).split(".")
        partes[-1] = pac.get(partes[-1], partes[-1])
        mods.add((m.group(1), ".".join(partes)))
print(len(mods))
PY
)"
# Log inteiro da subida atual (recriada para este teste): o vLLM só registra a
# ativação do adaptador na primeira vez que ele entra num slot de GPU.
if [[ "$MODO" == "nativo" ]]; then
  # Arquivos rotacionados do mais antigo ao mais novo; vale o trecho depois do
  # último marcador de início gravado por nativo/rotacionar_log.py.
  LOG_BASE="${ASSISTANT_DATA_DIR}/logs/vllm.log"
  ARQS_LOG=()
  for (( i = ${NATIVO_LOG_ARQUIVOS:-5}; i >= 1; i-- )); do
    [[ -f "${LOG_BASE}.${i}" ]] && ARQS_LOG+=("${LOG_BASE}.${i}")
  done
  [[ -f "$LOG_BASE" ]] && ARQS_LOG+=("$LOG_BASE")
  (( ${#ARQS_LOG[@]} > 0 )) || abortar "Log do vLLM não encontrado em ${LOG_BASE}."
  inicio_linha="$(cat "${ARQS_LOG[@]}" | grep -n '^=== accessos-assistant: início ' | tail -1 | cut -d: -f1)"
  LOGS="$(cat "${ARQS_LOG[@]}" | tail -n +"${inicio_linha:-1}")"
else
  LOGS="$(docker logs "$VLLM_CONTAINER" 2>&1 || true)"
fi
FALHOU=0
if grep -q "No LoRA weights were applied" <<< "$LOGS"; then
  falha "Log: 'No LoRA weights were applied' (o adaptador virou no-op)."; FALHOU=1
fi
pulados="$(grep -oE "No LoRA weights found for module [^ ,]+" <<< "$LOGS" | awk '{print $NF}' | grep -E '\.(qkv_proj|o_proj|gate_up_proj|down_proj)$' | sort -u || true)"
if [[ -n "$pulados" ]]; then
  falha "Módulos-alvo pulados pelo vLLM (nome não casou):"; sed 's/^/        /' <<< "$pulados" | head -10 >&2; FALHOU=1
fi
# O vLLM 0.34 registra "Successfully loaded" para TODO módulo com suporte a LoRA,
# inclusive os que o adaptador não treina (ele avisa antes "No LoRA weights found"
# e os deixa zerados: linear_attn do DeltaNet, embed_tokens...). Só contam os
# carregados que NÃO aparecem como sem pesos.
sem_pesos="$(grep -oE "No LoRA weights found for module [^ ,]+" <<< "$LOGS" | awk '{print $NF}' | sed 's/\.$//' | sort -u || true)"
todos_carregados="$(grep -oE "Successfully loaded LoRA weights for module [^ ,]+" <<< "$LOGS" | awk '{print $NF}' | sed 's/\.$//' | sort -u || true)"
carregados="$(comm -23 <(printf '%s\n' "$todos_carregados" | grep . || true) <(printf '%s\n' "$sem_pesos" | grep . || true) | grep -c . || true)"
n_sem_pesos="$(printf '%s\n' "$sem_pesos" | grep -c . || true)"
if [[ "$carregados" != "$ESPERADOS" ]]; then
  falha "Módulos com pesos LoRA carregados no vLLM: ${carregados}; esperados pelo adaptador: ${ESPERADOS} (${n_sem_pesos} módulo(s) sem pesos ignorados)."; FALHOU=1
else
  ok "Módulos com pesos LoRA carregados no vLLM: ${carregados} (= esperados pelo adaptador; ${n_sem_pesos} módulo(s) não treinados ficaram zerados)."
fi
(( FALHOU )) && abortar "Teste de carga REPROVADO (logs do vLLM). Confira o prefixo das chaves (load_adapter.sh --so-validar)."
ok "Teste de carga APROVADO para ${NOME}. Volte VLLM_LOGGING_LEVEL=INFO no .env e rode ${RECRIAR_CMD}."
