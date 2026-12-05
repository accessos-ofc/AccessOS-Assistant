# shellcheck shell=bash
# Variáveis definidas aqui são lidas por quem carrega este arquivo.
# shellcheck disable=SC2034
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

# Modo de execução lido do .env (MODO_EXECUCAO): "nativo" (padrão; vLLM e treino
# em venvs dentro de ASSISTANT_DATA_DIR, sem Docker, ver deploy/nativo/) ou
# "docker" (alternativa: docker-compose.yml e training/run_train.sh).
modo_execucao() {
  local m="${MODO_EXECUCAO:-nativo}"
  case "$m" in
    nativo|docker) printf '%s' "$m" ;;
    *) abortar "MODO_EXECUCAO='${m}' inválido no .env (use nativo ou docker)." ;;
  esac
}

# Arquivo de PID do vLLM nativo (deploy/nativo/subir_vllm.sh).
vllm_pid_nativo_arquivo() {
  printf '%s/run/vllm.pid' "${ASSISTANT_DATA_DIR:-/nao-definido}"
}

# Confere que o PID $1 é um processo nosso, iniciado com a marca de papel $2
# (ACCESSOS_ASSISTANT_PAPEL no ambiente do processo, gravada por lancar_segundo_plano).
# Um PID que só passa no "kill -0" pode ser outro processo que reaproveitou o
# número depois de um reboot: sem a marca, não é nosso.
pid_e_nosso() {
  local pid="$1" papel="$2"
  [[ "$pid" =~ ^[0-9]+$ ]] && (( pid > 1 )) || return 1
  [[ -r "/proc/${pid}/environ" ]] || return 1
  [[ "$(stat -c %u "/proc/${pid}" 2>/dev/null)" == "$(id -u)" ]] || return 1
  tr '\0' '\n' < "/proc/${pid}/environ" 2>/dev/null | grep -qx "ACCESSOS_ASSISTANT_PAPEL=${papel}"
}

# Verdadeiro se o processo nativo do papel $1 (vllm, treino) registrado em
# ASSISTANT_DATA_DIR/run/<papel>.pid está vivo E é nosso (marca de papel).
# PID vivo sem a marca = arquivo velho (ex.: de antes de um reboot): o arquivo é
# apagado com uma mensagem e a função responde "não está rodando".
nativo_vivo() {
  local papel="$1" arq pid
  arq="${ASSISTANT_DATA_DIR:-/nao-definido}/run/${papel}.pid"
  [[ -f "$arq" ]] || return 1
  pid="$(tr -dc '0-9' < "$arq")"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null || return 1
  pid_e_nosso "$pid" "$papel" && return 0
  info "PID ${pid} de ${arq} está vivo, mas não é o ${papel} do assistente (PID reaproveitado, ex.: depois de um reboot). Arquivo velho apagado." >&2
  rm -f -- "$arq" 2>/dev/null || true
  return 1
}

# Verdadeiro se o vLLM nativo registrado no arquivo de PID está vivo (e é nosso).
vllm_nativo_vivo() { nativo_vivo vllm; }

# Verdadeiro se o treino nativo registrado em run/treino.pid está vivo (e é nosso).
treino_nativo_vivo() { nativo_vivo treino; }

# Compilador C que o Triton vai usar no modo nativo (mesma ordem de
# triton/runtime/build.py::_find_compiler): $CC; senão o "zig cc" instalado por
# deploy/nativo/instalar.sh quando o host não tem compilador utilizável
# (marcador ferramentas/usar-zig-cc); senão gcc; senão clang. Imprime o caminho.
compilador_c_nativo() {
  local f="${ASSISTANT_DATA_DIR:-/nao-definido}/ferramentas"
  if [[ -n "${CC:-}" ]]; then printf '%s' "$CC"; return 0; fi
  if [[ -f "${f}/usar-zig-cc" && -x "${f}/bin/zig-cc" ]]; then printf '%s' "${f}/bin/zig-cc"; return 0; fi
  command -v gcc 2>/dev/null || command -v clang 2>/dev/null || return 1
}

# Compila de verdade uma biblioteca compartilhada de teste com o compilador $1,
# com as mesmas opções do Triton (-O3 -shared -fPIC -Wno-psabi) e cabeçalhos da
# libc que o driver.c do Triton usa. Arquivos temporários num diretório novo
# dentro de $2 (o tmp/ do disco de dados), apagado no fim. Em falha, as últimas
# linhas do compilador ficam em TESTE_CC_SAIDA.
testar_compilador_c() {
  local cc="$1" base="$2" d rc libcuda
  local -a ligar=()
  TESTE_CC_SAIDA=""
  # O Triton liga com "-L<dir> -l:libcuda.so.1"; o teste repete essa forma
  # quando o driver está no host (o lld do zig não aceita -l: sem o wrapper).
  libcuda="$(ldconfig -p 2>/dev/null | awk '/libcuda\.so\.1 .*x86-64/ {print $NF; exit}')"
  [[ -n "$libcuda" && -e "$libcuda" ]] && ligar=("-L${libcuda%/*}" "-l:libcuda.so.1")
  d="$(mktemp -d "${base}/teste-cc.XXXXXX" 2>/dev/null)" || { TESTE_CC_SAIDA="não deu para criar diretório temporário em ${base}"; return 1; }
  printf '#include <stdlib.h>\n#include <stdbool.h>\n#include <dlfcn.h>\nint accessos_teste(void) { return dlopen("libc.so.6", RTLD_NOW) != NULL ? 0 : 1; }\n' > "${d}/t.c"
  TMPDIR="$d" "$cc" "${d}/t.c" -O3 -shared -fPIC -Wno-psabi "${ligar[@]}" -o "${d}/t.so" > "${d}/saida.txt" 2>&1
  rc=$?
  (( rc == 0 )) && [[ -s "${d}/t.so" ]] || { rc=1; TESTE_CC_SAIDA="$(tail -n 5 "${d}/saida.txt" 2>/dev/null)"; }
  rm -rf -- "$d"
  return "$rc"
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
