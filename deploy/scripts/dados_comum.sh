# shellcheck shell=bash
# Variáveis definidas aqui são lidas por quem carrega este arquivo.
# shellcheck disable=SC2034
# Validação do caminho ASSISTANT_DATA_DIR, comum a preparar_dados.sh e
# remover_dados.sh. Uso: source "$(dirname "$0")/dados_comum.sh" (depois de lib.sh).
# Nada aqui altera o host.

MARCADOR=".accessos-assistant"

# Valida ASSISTANT_DATA_DIR (já lido por carregar_env) e define DADOS.
validar_caminho_dados() {
  local d="${ASSISTANT_DATA_DIR:-}" raiz_docker proibido base
  e_placeholder "$d" && abortar "ASSISTANT_DATA_DIR não está preenchido no .env."
  [[ "$d" = /* ]] || abortar "ASSISTANT_DATA_DIR precisa ser caminho absoluto: '${d}'."
  [[ "$d" != *"/../"* && "$d" != *"/./"* && "$d" != *"/.." && "$d" != *"/." && "$d" != *"//"* ]] \
    || abortar "ASSISTANT_DATA_DIR não pode ter '.', '..' ou '//': '${d}'."
  [[ "$d" =~ ^/[A-Za-z0-9._/-]+$ ]] || abortar "ASSISTANT_DATA_DIR só pode ter letras, números, '.', '_', '-' e '/': '${d}'."
  d="${d%/}"
  local -a partes
  IFS='/' read -r -a partes <<< "${d#/}"
  (( ${#partes[@]} >= 2 )) || abortar "ASSISTANT_DATA_DIR precisa ter pelo menos 2 níveis (ex.: /srv/accessos-assistant): '${d}'."
  base="$(basename "$d")"
  [[ "$base" == "accessos-assistant" ]] || abortar "O último componente de ASSISTANT_DATA_DIR precisa ser 'accessos-assistant' (é '${base}')."
  raiz_docker="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"
  for proibido in / /srv /opt /home /var /var/lib /var/lib/docker "$raiz_docker" /usr /etc /boot /root /tmp /mnt /data; do
    proibido="${proibido%/}"
    [[ -z "$proibido" ]] && proibido="/"
    [[ "$d" == "$proibido" ]] && abortar "ASSISTANT_DATA_DIR não pode ser ${proibido}."
  done
  for proibido in /var/lib/docker "$raiz_docker" /usr /etc /boot /proc /sys /dev; do
    [[ "$d" == "${proibido%/}/"* ]] && abortar "ASSISTANT_DATA_DIR não pode ficar dentro de ${proibido}: '${d}'."
  done
  [[ "${raiz_docker%/}/" == "$d/"* ]] && abortar "O diretório do Docker (${raiz_docker}) fica dentro de ${d}; escolha outro ASSISTANT_DATA_DIR."
  DADOS="$d"
}

# Executa com sudo só quando o usuário atual não tem permissão de escrita.
como_dono() {  # $1 = diretório pai a testar; resto = comando
  local pai="$1"; shift
  if [[ -w "$pai" ]]; then "$@"; else sudo "$@"; fi
}
