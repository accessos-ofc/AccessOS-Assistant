# shellcheck shell=bash
# Funções comuns dos scripts de deploy do AccessOS Assistant.
# Uso: source "$(dirname "$0")/lib.sh" (nunca executar diretamente).
#
# Nada aqui altera o host: só lê arquivos e consulta comandos.

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_DIR="$(cd "${DEPLOY_DIR}/.." && pwd)"
COMPOSE_PROJECT="accessos-assistant"
VLLM_CONTAINER="accessos-assistant-vllm"

if [[ -t 1 ]]; then
  _c_vermelho=$'\033[31m'; _c_verde=$'\033[32m'; _c_amarelo=$'\033[33m'; _c_fim=$'\033[0m'
else
  _c_vermelho=""; _c_verde=""; _c_amarelo=""; _c_fim=""
fi

ok()    { printf '%s[ OK ]%s %s\n' "$_c_verde" "$_c_fim" "$*"; }
aviso() { printf '%s[AVISO]%s %s\n' "$_c_amarelo" "$_c_fim" "$*"; }
falha() { printf '%s[FALHA]%s %s\n' "$_c_vermelho" "$_c_fim" "$*" >&2; }
info()  { printf '[INFO] %s\n' "$*"; }
abortar() { falha "$*"; exit 1; }

# Lê arquivos .env no formato CHAVE=valor sem executar nada (não usa "source").
# ENV_FILES: lista separada por ":" (padrão: deploy/.env). Arquivos posteriores
# sobrescrevem os anteriores, como em "docker compose --env-file A --env-file B".
# Variáveis já exportadas no shell têm prioridade sobre os arquivos, como no Compose.
carregar_env() {
  local lista="${ENV_FILES:-${DEPLOY_DIR}/.env}"
  local -A valores=()
  local arquivo linha chave valor
  local IFS_ANTIGO="$IFS"
  IFS=':'
  # shellcheck disable=SC2206
  local arquivos=($lista)
  IFS="$IFS_ANTIGO"
  for arquivo in "${arquivos[@]}"; do
    [[ "$arquivo" = /* ]] || arquivo="${DEPLOY_DIR}/${arquivo}"
    [[ -f "$arquivo" ]] || abortar "Arquivo de ambiente não encontrado: ${arquivo}. Copie deploy/.env.example para deploy/.env e preencha."
    while IFS= read -r linha || [[ -n "$linha" ]]; do
      linha="${linha%$'\r'}"
      [[ "$linha" =~ ^[[:space:]]*(#|$) ]] && continue
      linha="${linha#export }"
      if [[ ! "$linha" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
        abortar "Linha inválida em ${arquivo}: ${linha}"
      fi
      chave="${BASH_REMATCH[1]}"
      valor="${BASH_REMATCH[2]}"
      if [[ "$valor" =~ ^\"(.*)\"$ ]] || [[ "$valor" =~ ^\'(.*)\'$ ]]; then
        valor="${BASH_REMATCH[1]}"
      else
        valor="${valor%%[[:space:]]#*}"
        valor="${valor%"${valor##*[![:space:]]}"}"
      fi
      valores["$chave"]="$valor"
    done < "$arquivo"
  done
  for chave in "${!valores[@]}"; do
    if [[ -z "${!chave+x}" ]]; then
      export "$chave=${valores[$chave]}"
    fi
  done
}

# Verdadeiro quando o valor é vazio ou ainda é o placeholder do .env.example.
e_placeholder() {
  local v="${1:-}"
  [[ -z "$v" || "$v" == *"xxxxxxxx"* || "$v" == *"PREENCHER"* || "$v" == *"<"*">"* ]]
}

exigir_comando() {
  command -v "$1" >/dev/null 2>&1 || abortar "Comando '$1' não encontrado no host. ${2:-}"
}

# URL base do vLLM publicada no host (sempre 127.0.0.1).
vllm_url() {
  printf 'http://127.0.0.1:%s' "${VLLM_HOST_PORT:-8000}"
}

# Cabeçalho de autenticação para curl, se VLLM_API_KEY estiver definido.
curl_auth_args() {
  if [[ -n "${VLLM_API_KEY:-}" ]]; then
    printf '%s\n' "-H" "Authorization: Bearer ${VLLM_API_KEY}"
  fi
}
