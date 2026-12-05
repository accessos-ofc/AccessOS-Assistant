#!/usr/bin/env bash
# Smoke test do vLLM do AccessOS Assistant (só leitura: faz requisições HTTP
# em 127.0.0.1 e não altera nada).
#
# 1. Espera /health responder 200.
# 2. Lista /v1/models (base e adaptadores LoRA com o campo parent).
# 3. Envia uma pergunta em PT-BR com tools=shared/tools.json e o system prompt
#    de shared/system_prompt.md, e valida que a resposta trouxe tool_calls
#    válidos (nome existente, argumentos JSON aceitos pelo schema, sem <think>).
#
# Funciona nos dois modos (MODO_EXECUCAO): só o diagnóstico de "processo morreu"
# muda (container no Docker; PID de ASSISTANT_DATA_DIR/run/vllm.pid no nativo).
# O Python é o do host (só biblioteca padrão) ou o do venv-eval no modo nativo.
#
# Uso:
#   ./scripts/smoke_test.sh                           # modelo base
#   ./scripts/smoke_test.sh --modelo accessos-lora-v1 # adaptador LoRA
#   ./scripts/smoke_test.sh --pergunta "Última passagem da placa BRA2E19?"
#   ./scripts/smoke_test.sh --timeout 1800            # espera de /health em segundos
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
exigir_comando curl
exigir_comando python3 "Python 3 do host (só biblioteca padrão)."
carregar_env
MODO="$(modo_execucao)"
PY="python3"
if [[ "$MODO" == "nativo" && -x "${ASSISTANT_DATA_DIR:-/nao-definido}/venvs/venv-eval/bin/python" ]]; then
  PY="${ASSISTANT_DATA_DIR}/venvs/venv-eval/bin/python"
fi
if [[ "$MODO" == "nativo" ]]; then
  DICA_LOGS="tail -n 200 ${ASSISTANT_DATA_DIR:-<ASSISTANT_DATA_DIR>}/logs/vllm.log"
else
  DICA_LOGS="docker compose -p ${COMPOSE_PROJECT} logs --tail 200 vllm"
fi
# Verdadeiro se o processo/container do vLLM terminou.
vllm_morreu() {
  if [[ "$MODO" == "nativo" ]]; then
    if vllm_nativo_vivo; then return 1; fi
    return 0
  else
    [[ "$(docker inspect -f '{{.State.Status}}' "$VLLM_CONTAINER" 2>/dev/null || echo ausente)" =~ ^(exited|dead|ausente)$ ]]
  fi
}

MODELO="${VLLM_SERVED_MODEL_NAME:-accessos-assistant}"
PERGUNTA="Quantas vezes a placa ABC1D23 passou hoje?"
TIMEOUT=1200
while [[ $# -gt 0 ]]; do
  case "$1" in
    --modelo) MODELO="$2"; shift 2 ;;
    --pergunta) PERGUNTA="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    -h|--help) sed -n '2,17p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) abortar "Argumento desconhecido: $1" ;;
  esac
done

URL="$(vllm_url)"
mapfile -t AUTH < <(curl_auth_args)
TOOLS="${REPO_DIR}/shared/tools.json"
PROMPT="${REPO_DIR}/shared/system_prompt.md"
[[ -f "$TOOLS" && -f "$PROMPT" ]] || abortar "shared/tools.json ou shared/system_prompt.md não encontrados em ${REPO_DIR}/shared."

# 1. /health
info "Esperando ${URL}/health (até ${TIMEOUT}s)..."
inicio=$(date +%s)
until curl -fsS --max-time 5 "${URL}/health" >/dev/null 2>&1; do
  if (( $(date +%s) - inicio > TIMEOUT )); then
    abortar "/health não respondeu em ${TIMEOUT}s. Veja: ${DICA_LOGS}"
  fi
  if vllm_morreu; then
    abortar "O vLLM (modo ${MODO}) não está rodando. Veja: ${DICA_LOGS}"
  fi
  sleep 10
done
ok "/health respondeu após $(( $(date +%s) - inicio ))s."

# 2. /v1/models
MODELOS_JSON="$(curl -fsS --max-time 10 "${AUTH[@]}" "${URL}/v1/models")" || abortar "GET /v1/models falhou."
"$PY" -I -c '
import json, sys
dados = json.loads(sys.argv[1])
for m in dados.get("data", []):
    print("[INFO] modelo: %-28s parent=%s max_model_len=%s" % (m["id"], m.get("parent"), m.get("max_model_len")))
ids = [m["id"] for m in dados.get("data", [])]
if sys.argv[2] not in ids:
    print("[FALHA] modelo %r não está em /v1/models: %s" % (sys.argv[2], ids), file=sys.stderr)
    sys.exit(1)
' "$MODELOS_JSON" "$MODELO"
ok "Modelo '${MODELO}' disponível."

# 3. Chamada com ferramentas
RESULTADO="$("$PY" -I - "$URL" "$MODELO" "$PERGUNTA" "$TOOLS" "$PROMPT" "${VLLM_API_KEY:-}" "${REPO_DIR}/eval" <<'PY'
import datetime, json, sys, time, urllib.error, urllib.request

url, modelo, pergunta, caminho_tools, caminho_prompt, chave, dir_eval = sys.argv[1:8]
# Mesmo formatador do prompt usado na avaliação (eval/run_eval.py), que segue as
# convenções do dataset de treino: "quinta-feira, 03/12/2026 16:10 (2026-12-03T16:10:00-03:00)",
# "America/Sao_Paulo (UTC-03:00)" e usuário "Nome (Papel)".
sys.path.insert(0, dir_eval)
from run_eval import preencher_prompt  # noqa: E402

tools = json.load(open(caminho_tools, encoding="utf-8"))
fuso = datetime.timezone(datetime.timedelta(hours=-3))
agora = datetime.datetime.now(fuso).replace(second=0, microsecond=0)
prompt = preencher_prompt(open(caminho_prompt, encoding="utf-8").read(), agora.isoformat(),
                          "Condomínio Exemplo", "Marina Quintela (Operador de portaria)")

corpo = {
    "model": modelo,
    "messages": [
        {"role": "system", "content": prompt},
        {"role": "user", "content": pergunta},
    ],
    "tools": tools,
    "tool_choice": "auto",
    "temperature": 0,
    "max_tokens": 512,
}
cab = {"Content-Type": "application/json"}
if chave:
    cab["Authorization"] = "Bearer " + chave
req = urllib.request.Request(url + "/v1/chat/completions", data=json.dumps(corpo).encode(), headers=cab)
t0 = time.time()
try:
    with urllib.request.urlopen(req, timeout=300) as r:
        resp = json.load(r)
except urllib.error.HTTPError as e:
    print("[FALHA] HTTP %s: %s" % (e.code, e.read().decode(errors="replace")[:2000]), file=sys.stderr)
    sys.exit(1)
dt = time.time() - t0

msg = resp["choices"][0]["message"]
uso = resp.get("usage") or {}
print("[INFO] pergunta: %s" % pergunta)
print("[INFO] latência: %.1fs | prompt_tokens=%s (prefixo system+tools) | completion_tokens=%s | finish_reason=%s"
      % (dt, uso.get("prompt_tokens"), uso.get("completion_tokens"), resp["choices"][0].get("finish_reason")))

erros = []
conteudo = msg.get("content") or ""
raciocinio = msg.get("reasoning_content") or msg.get("reasoning") or ""
if "<think>" in conteudo or "</think>" in conteudo or raciocinio:
    erros.append("resposta trouxe pensamento (<think>/reasoning); enable_thinking deveria estar desligado")
if "<tool_call>" in conteudo or "<function=" in conteudo:
    erros.append("chamada de ferramenta veio como texto em content (parser não reconheceu)")

por_nome = {t["function"]["name"]: t["function"]["parameters"] for t in tools}

def tipo_ok(valor, esquema):
    tipos = esquema.get("type")
    if tipos is None:
        return True
    tipos = tipos if isinstance(tipos, list) else [tipos]
    mapa = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
            "object": dict, "array": list, "null": type(None)}
    for t in tipos:
        if t in ("integer", "number") and isinstance(valor, bool):
            continue
        if isinstance(valor, mapa.get(t, object)):
            return True
    return False

chamadas = msg.get("tool_calls") or []
if not chamadas:
    erros.append("nenhum tool_call na resposta (content=%r)" % conteudo[:300])
for c in chamadas:
    f = c.get("function", {})
    nome = f.get("name")
    print("[INFO] tool_call: %s(%s)" % (nome, f.get("arguments")))
    if nome not in por_nome:
        erros.append("ferramenta inexistente: %r" % nome)
        continue
    try:
        args = json.loads(f.get("arguments") or "{}")
    except json.JSONDecodeError as e:
        erros.append("%s: argumentos não são JSON válido (%s)" % (nome, e))
        continue
    if not isinstance(args, dict):
        erros.append("%s: argumentos não são objeto" % nome)
        continue
    esquema = por_nome[nome]
    props = esquema.get("properties", {})
    for req_ in esquema.get("required", []):
        if req_ not in args:
            erros.append("%s: falta parâmetro obrigatório %r" % (nome, req_))
    for k, v in args.items():
        if k not in props:
            if esquema.get("additionalProperties") is False:
                erros.append("%s: parâmetro desconhecido %r" % (nome, k))
            continue
        p = props[k]
        if not tipo_ok(v, p):
            erros.append("%s.%s: tipo inesperado (%r)" % (nome, k, v))
        if "enum" in p and v not in p["enum"]:
            erros.append("%s.%s: valor %r fora do enum" % (nome, k, v))

if erros:
    for e in erros:
        print("[FALHA] " + e, file=sys.stderr)
    sys.exit(1)
print("[ OK ] %d tool_call(s) válidos." % len(chamadas))
PY
)" || { printf '%s\n' "${RESULTADO:-}"; abortar "Smoke test REPROVADO."; }
printf '%s\n' "$RESULTADO"
ok "Smoke test APROVADO (${MODELO})."
