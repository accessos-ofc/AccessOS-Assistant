#!/usr/bin/env bash
# Carrega ou troca um adaptador LoRA no vLLM do AccessOS Assistant.
#
# O adaptador precisa estar em ADAPTERS_DIR/<versao>/ (padrão deploy/adapters/<versao>/)
# com adapter_config.json + adapter_model.safetensors (formato PEFT).
#
# Dois modos:
# - Em tempo de execução (VLLM_ALLOW_RUNTIME_LORA_UPDATING=1 no .env e o
#   container recriado com esse valor): chama /v1/load_lora_adapter e, com
#   --descarregar, /v1/unload_lora_adapter do adaptador antigo. Não reinicia nada.
#   Atenção: o que é carregado assim some quando o container reinicia; para
#   tornar permanente, atualize LORA_ADAPTER_VERSION/LORA_NAME no .env.
# - Sem troca em tempo de execução (padrão): valida o adaptador e mostra os
#   comandos para recriar só o serviço desta stack com a nova versão
#   (sempre via scripts/subir.sh --recriar, que roda o preflight antes).
#
# Nos dois modos (MODO_EXECUCAO): no Docker o caminho enviado ao vLLM é o do
# container (/adapters/<versao>); no nativo é o caminho absoluto no host, e
# "recriar" é deploy/nativo/subir_vllm.sh --recriar.
#
# Uso:
#   ./scripts/load_adapter.sh v2                          # nome padrão accessos-lora-v2
#   ./scripts/load_adapter.sh v2 --nome accessos-lora-v2 --descarregar accessos-lora-v1
#   ./scripts/load_adapter.sh v2 --so-validar
#
# Sempre use um diretório NOVO por versão (v1, v2, ...): recarregar pesos
# diferentes no mesmo caminho reaproveita o prefix cache antigo no vLLM 0.34.
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
exigir_comando curl
exigir_comando python3
carregar_env
MODO="$(modo_execucao)"

[[ $# -ge 1 && "$1" != -* ]] || { sed -n '2,27p' "${BASH_SOURCE[0]}"; exit 1; }
VERSAO="$1"; shift
NOME="accessos-lora-${VERSAO}"
DESCARREGAR=""
SO_VALIDAR=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --nome) NOME="$2"; shift 2 ;;
    --descarregar) DESCARREGAR="$2"; shift 2 ;;
    --so-validar) SO_VALIDAR=1; shift ;;
    *) abortar "Argumento desconhecido: $1" ;;
  esac
done
[[ "$VERSAO" =~ ^[A-Za-z0-9._-]+$ ]] || abortar "Versão inválida: ${VERSAO} (use algo como v2)."
[[ "$NOME" =~ ^[A-Za-z0-9._-]+$ ]] || abortar "Nome inválido: ${NOME}."

ADAPTERS="${ADAPTERS_DIR:-./adapters}"
[[ "$ADAPTERS" = /* ]] || ADAPTERS="${DEPLOY_DIR}/${ADAPTERS#./}"
DIR_HOST="${ADAPTERS}/${VERSAO}"
# Caminho que o processo do vLLM enxerga.
if [[ "$MODO" == "nativo" ]]; then
  DIR_VLLM="$DIR_HOST"
  RECRIAR_CMD="${DEPLOY_DIR}/nativo/subir_vllm.sh --recriar"
  DICA_LOGS="tail -n 100 ${ASSISTANT_DATA_DIR:-<ASSISTANT_DATA_DIR>}/logs/vllm.log"
else
  DIR_VLLM="/adapters/${VERSAO}"
  RECRIAR_CMD="./scripts/subir.sh --recriar"
  DICA_LOGS="docker compose -p ${COMPOSE_PROJECT} logs --tail 100 vllm"
fi

# 1. Validação local do adaptador contra as restrições do vLLM 0.34
[[ -f "${DIR_HOST}/adapter_config.json" ]] || abortar "Não existe ${DIR_HOST}/adapter_config.json."
ls "${DIR_HOST}"/adapter_model.safetensors >/dev/null 2>&1 || abortar "Não existe ${DIR_HOST}/adapter_model.safetensors."
python3 -I - "${DIR_HOST}/adapter_config.json" "${VLLM_MAX_LORA_RANK:-16}" "${DIR_HOST}/adapter_model.safetensors" <<'PY'
import json, struct, sys
cfg = json.load(open(sys.argv[1]))
rank_max = int(sys.argv[2])
erros, avisos = [], []
# Cabeçalho do safetensors (8 bytes de tamanho + JSON), lido só com a biblioteca padrão.
# O vLLM 0.34 PULA EM SILÊNCIO módulos cujo nome não casa: um prefixo errado vira
# um adaptador que "carrega" e não muda nada. O prefixo do checkpoint VL é este:
PREFIXO = "base_model.model.model.language_model.layers."
with open(sys.argv[3], "rb") as fh:
    n = struct.unpack("<Q", fh.read(8))[0]
    chaves = [k for k in json.loads(fh.read(n)) if k != "__metadata__"]
fora = sorted({k.split(".layers.")[0] for k in chaves if not k.startswith(PREFIXO)})
if not chaves:
    erros.append("adapter_model.safetensors sem tensores")
elif fora:
    erros.append("chaves fora do prefixo %r (o vLLM ignoraria esses módulos): %s" % (PREFIXO, fora[:3]))
print("[INFO] tensores: %d, todos com prefixo %s" % (len(chaves), PREFIXO) if not fora and chaves else "[INFO] tensores: %d" % len(chaves))
if cfg.get("peft_type", "LORA") != "LORA":
    erros.append("peft_type=%r (esperado LORA)" % cfg.get("peft_type"))
if int(cfg.get("r", 0)) > rank_max:
    erros.append("r=%s maior que VLLM_MAX_LORA_RANK=%s" % (cfg.get("r"), rank_max))
if cfg.get("use_dora"):
    erros.append("use_dora=true não é suportado")
if cfg.get("modules_to_save"):
    erros.append("modules_to_save=%r não é suportado" % cfg.get("modules_to_save"))
alvos = cfg.get("target_modules")
alvos_txt = json.dumps(alvos)
if isinstance(alvos, list):
    for proibido in ("embed_tokens", "lm_head", "visual"):
        if any(proibido in a for a in alvos):
            erros.append("target_modules inclui %r" % proibido)
else:
    # Regex do PEFT (ex.: exclui a torre de visão): só dá para checar o óbvio.
    for proibido in ("embed_tokens", "lm_head"):
        if proibido in alvos_txt:
            erros.append("target_modules inclui %r" % proibido)
    avisos.append("target_modules é regex; o teste de carga no vLLM é quem confirma os módulos")
if cfg.get("use_rslora"):
    avisos.append("use_rslora=true: confira a escala no vLLM")
print("[INFO] adaptador: r=%s alpha=%s base=%s" % (cfg.get("r"), cfg.get("lora_alpha"), cfg.get("base_model_name_or_path")))
print("[INFO] target_modules: %s" % alvos_txt)
for a in avisos:
    print("[AVISO] " + a)
if erros:
    for e in erros:
        print("[FALHA] " + e, file=sys.stderr)
    sys.exit(1)
PY
ok "Adaptador ${DIR_HOST} compatível com as restrições do vLLM."

(( SO_VALIDAR )) && exit 0

instrucoes_recriar() {
  cat <<EOF

Para servir ${NOME} recriando só o vLLM do assistente (modo ${MODO}; o modelo
base fica indisponível por alguns minutos durante a subida):

  1. Edite deploy/.env:
       LORA_ADAPTER_VERSION=${VERSAO}
       LORA_NAME=${NOME}
  2. Recrie (o preflight revalida o .env antes de subir):
       cd ${DEPLOY_DIR}
       ${RECRIAR_CMD}
       ./scripts/smoke_test.sh --modelo ${NOME}

Rollback: volte LORA_ADAPTER_VERSION/LORA_NAME para os valores anteriores e
repita o passo 2.
EOF
}

if [[ "${VLLM_ALLOW_RUNTIME_LORA_UPDATING:-0}" != "1" && "${VLLM_ALLOW_RUNTIME_LORA_UPDATING:-0}" != "true" ]]; then
  info "VLLM_ALLOW_RUNTIME_LORA_UPDATING está desligado: troca em tempo de execução indisponível."
  instrucoes_recriar
  exit 0
fi

# 2. Troca em tempo de execução
URL="$(vllm_url)"
mapfile -t AUTH < <(curl_auth_args)
curl -fsS --max-time 5 "${URL}/health" >/dev/null || abortar "vLLM não responde em ${URL}/health."

corpo="$(python3 -I -c 'import json,sys; print(json.dumps({"lora_name": sys.argv[1], "lora_path": sys.argv[2]}))' "$NOME" "$DIR_VLLM")"
info "POST /v1/load_lora_adapter ${corpo}"
codigo="$(curl -sS -o /dev/stderr -w '%{http_code}' --max-time 300 "${AUTH[@]}" \
  -H 'Content-Type: application/json' -d "$corpo" "${URL}/v1/load_lora_adapter")" || true
echo >&2
case "$codigo" in
  200) ok "Adaptador ${NOME} carregado." ;;
  404)
    falha "Endpoint /v1/load_lora_adapter não existe neste vLLM (VLLM_ALLOW_RUNTIME_LORA_UPDATING só vale depois de recriar: ${RECRIAR_CMD})."
    instrucoes_recriar
    exit 1 ;;
  *) abortar "Falha ao carregar ${NOME} (HTTP ${codigo}). Veja: ${DICA_LOGS}" ;;
esac

if [[ -n "$DESCARREGAR" ]]; then
  corpo="$(python3 -I -c 'import json,sys; print(json.dumps({"lora_name": sys.argv[1]}))' "$DESCARREGAR")"
  info "POST /v1/unload_lora_adapter ${corpo}"
  curl -fsS --max-time 60 "${AUTH[@]}" -H 'Content-Type: application/json' \
    -d "$corpo" "${URL}/v1/unload_lora_adapter" >/dev/null \
    || abortar "Falha ao descarregar ${DESCARREGAR}; ${NOME} continua carregado."
  ok "Adaptador ${DESCARREGAR} descarregado."
fi

curl -fsS --max-time 10 "${AUTH[@]}" "${URL}/v1/models" | python3 -I -c '
import json, sys
for m in json.load(sys.stdin)["data"]:
    print("[INFO] modelo: %-28s parent=%s" % (m["id"], m.get("parent")))
'
info "Teste: ./scripts/smoke_test.sh --modelo ${NOME}"
aviso "Troca feita só em memória. Para persistir após reinício, atualize LORA_ADAPTER_VERSION=${VERSAO} e LORA_NAME=${NOME} no .env (e recrie: ${RECRIAR_CMD})."
