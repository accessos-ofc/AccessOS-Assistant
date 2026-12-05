# shellcheck shell=bash
# Variáveis definidas aqui são lidas por quem carrega este arquivo.
# shellcheck disable=SC2034
# Guarda de GPU do modo nativo do AccessOS Assistant (sem Docker).
# Uso: source "$(dirname "$0")/gpu_guard.sh" (depois de deploy/scripts/lib.sh).
# Nunca executar diretamente. Só usa nvidia-smi --query (NVML, não cria contexto
# CUDA), ps e /proc. Nada aqui altera o host, exceto matar_sessao, que só manda
# sinais para processos da sessão que os nossos scripts criaram.
#
# Como o isolamento funciona sem Docker:
# 1. ANTES de iniciar o processo: gpu_guard_antes confere com nvidia-smi que cada
#    UUID do papel existe, não é GPU_PROIBIDA_UUID nem a GPU de índice 0, não tem
#    processos de computação e está com pouca memória usada; depois exporta
#    CUDA_DEVICE_ORDER=PCI_BUS_ID e CUDA_VISIBLE_DEVICES=<UUID>. O CUDA aceita o
#    UUID completo ("GPU-...") em CUDA_VISIBLE_DEVICES, e o vLLM 0.34 converte
#    UUID em índice físico pelo NVML (NvmlCudaPlatform.device_control_id_to_physical_device_id).
# 2. DEPOIS que o processo sobe: gpu_conferir_sessao lista todos os PIDs da sessão
#    (o processo é iniciado com setsid; o EngineCore do vLLM e os workers do
#    treino herdam a sessão) e cruza com nvidia-smi --query-compute-apps. Se algum
#    PID da sessão aparecer em GPU fora do papel (em especial a GPU 0), a sessão
#    inteira é morta (SIGTERM, depois SIGKILL) e o script aborta.
# 3. Durante a execução: deploy/nativo/vigia_gpu.sh repete a conferência 2 a cada
#    N segundos enquanto o processo viver.

FORMATO_UUID_GPU='^GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'

# Converte "48g", "512m", "1024k" ou bytes em bytes.
tamanho_em_bytes() {
  local v="${1,,}"
  case "$v" in
    *g|*gb) v="${v%b}"; printf '%s' $(( ${v%g} * 1024 * 1024 * 1024 )) ;;
    *m|*mb) v="${v%b}"; printf '%s' $(( ${v%m} * 1024 * 1024 )) ;;
    *k|*kb) v="${v%b}"; printf '%s' $(( ${v%k} * 1024 )) ;;
    ''|*[!0-9]*) return 1 ;;
    *) printf '%s' "$v" ;;
  esac
}

# Confere as GPUs do papel e exporta CUDA_VISIBLE_DEVICES/CUDA_DEVICE_ORDER.
# $1 = rótulo do papel (vllm, treino); $2.. = UUIDs permitidos.
# Define GPU_GUARD_UUIDS (lista separada por vírgula) e GPU_GUARD_UUID0.
gpu_guard_antes() {
  local papel="$1"; shift
  local proibida="${GPU_PROIBIDA_UUID:-}" limite="${PREFLIGHT_MAX_GPU_MEM_MIB:-500}"
  local gpus apps uuid0 qtd u linha idx usada procs
  (( $# >= 1 )) || abortar "[guarda ${papel}] nenhuma GPU informada."
  exigir_comando nvidia-smi "A guarda de GPU precisa do nvidia-smi do host."
  e_placeholder "$proibida" && abortar "[guarda ${papel}] GPU_PROIBIDA_UUID não está preenchido no .env."

  gpus="$(nvidia-smi --query-gpu=index,uuid,memory.used --format=csv,noheader,nounits)" \
    || abortar "[guarda ${papel}] nvidia-smi --query-gpu falhou; não é seguro iniciar."
  apps="$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits)" \
    || abortar "[guarda ${papel}] nvidia-smi --query-compute-apps falhou; sem a lista de processos não é seguro iniciar."
  uuid0="$(awk -F', *' '$1 == "0" {print $2}' <<< "$gpus")"
  [[ -n "$uuid0" ]] || abortar "[guarda ${papel}] não achei a GPU de índice 0 no nvidia-smi."
  qtd="$(grep -c . <<< "$gpus" || true)"

  if [[ "$proibida" == "nenhuma" ]]; then
    (( qtd == 1 )) || abortar "[guarda ${papel}] GPU_PROIBIDA_UUID=nenhuma só vale em máquina com UMA GPU (este host tem ${qtd})."
  else
    [[ "$proibida" =~ $FORMATO_UUID_GPU ]] || abortar "[guarda ${papel}] GPU_PROIBIDA_UUID sem formato de UUID."
    [[ "${uuid0,,}" == "${proibida,,}" ]] \
      || abortar "[guarda ${papel}] GPU_PROIBIDA_UUID (${proibida}) não é a GPU de índice 0 (${uuid0}). Corrija o .env."
  fi

  for u in "$@"; do
    [[ "$u" =~ $FORMATO_UUID_GPU ]] || abortar "[guarda ${papel}] '${u}' não é um UUID de GPU."
    if [[ "$proibida" != "nenhuma" ]]; then
      [[ "${u,,}" != "${proibida,,}" ]] || abortar "[guarda ${papel}] ${u} é a GPU PROIBIDA (GPU 0, FindFace). Abortado."
      [[ "${u,,}" != "${uuid0,,}" ]] || abortar "[guarda ${papel}] ${u} é a GPU de índice 0. Abortado."
    fi
    linha="$(awk -F', *' -v x="${u,,}" 'tolower($2) == x' <<< "$gpus")"
    [[ -n "$linha" ]] || abortar "[guarda ${papel}] ${u} não existe neste host (nvidia-smi -L)."
    idx="$(awk -F', *' '{print $1}' <<< "$linha")"
    usada="$(awk -F', *' '{print $3}' <<< "$linha")"
    procs="$(awk -F', *' -v x="${u,,}" 'tolower($1) == x {print "pid=" $2 " " $3 " (" $4 " MiB)"}' <<< "$apps")"
    [[ -z "$procs" ]] || abortar "[guarda ${papel}] GPU ${idx} (${u}) tem processos de computação: $(paste -sd';' - <<< "$procs")"
    if [[ "$usada" =~ ^[0-9]+$ ]] && (( usada >= limite )); then
      abortar "[guarda ${papel}] GPU ${idx} (${u}) com ${usada} MiB em uso (limite ${limite} MiB)."
    fi
    info "[guarda ${papel}] GPU ${idx} ${u}: livre (${usada} MiB usados, nenhum processo)."
  done

  GPU_GUARD_UUIDS="$(IFS=,; printf '%s' "$*")"
  GPU_GUARD_UUID0="$uuid0"
  export CUDA_DEVICE_ORDER=PCI_BUS_ID
  export CUDA_VISIBLE_DEVICES="$GPU_GUARD_UUIDS"
  # Variáveis que outros runtimes usam para escolher dispositivo: nunca herdadas.
  unset NVIDIA_VISIBLE_DEVICES ROCR_VISIBLE_DEVICES HIP_VISIBLE_DEVICES GPU_DEVICE_ORDINAL
  ok "[guarda ${papel}] CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES} (CUDA_DEVICE_ORDER=PCI_BUS_ID)."
}

# Número de processos de computação na GPU de índice 0 (ou falha).
gpu0_qtd_processos() {
  local u0 apps
  u0="$(nvidia-smi --query-gpu=index,uuid --format=csv,noheader | awk -F', *' '$1 == "0" {print $2}')" || return 1
  [[ -n "$u0" ]] || return 1
  apps="$(nvidia-smi --query-compute-apps=gpu_uuid --format=csv,noheader)" || return 1
  grep -ciF -- "$u0" <<< "$apps" || true
}

# PIDs da sessão $1 (setsid) mais todos os descendentes do PID $1.
pids_da_sessao() {
  local sid="$1"
  ps -eo pid=,ppid=,sid= 2>/dev/null | awk -v s="$sid" '
    { pid[$1] = $1; pai[$1] = $2; if ($3 == s || $1 == s) dentro[$1] = 1 }
    END {
      mudou = 1
      while (mudou) {
        mudou = 0
        for (p in pid) if (!(p in dentro) && (pai[p] in dentro)) { dentro[p] = 1; mudou = 1 }
      }
      for (p in dentro) print p
    }' | sort -n
}

# Confere, por PID, em quais GPUs os processos da sessão $1 aparecem.
# $2 = UUIDs permitidos separados por vírgula.
# Retorno: 0 = ok; 1 = não deu para conferir (nvidia-smi falhou); 2 = VIOLAÇÃO.
# Define GPU_CONF_LINHAS_CERTAS (linhas de compute-apps da sessão na GPU certa).
gpu_conferir_sessao() {
  local sid="$1" permitidas="${2,,}" pids apps violacoes=""
  GPU_CONF_LINHAS_CERTAS=0
  pids="$(pids_da_sessao "$sid")"
  [[ -n "$pids" ]] || return 0
  apps="$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits 2>&1)" || {
    aviso "[guarda] nvidia-smi --query-compute-apps falhou: ${apps}"
    return 1
  }
  local linha uuid pid
  while IFS= read -r linha; do
    [[ -z "$linha" ]] && continue
    uuid="$(awk -F', *' '{print tolower($1)}' <<< "$linha")"
    pid="$(awk -F', *' '{print $2}' <<< "$linha")"
    grep -qx -- "$pid" <<< "$pids" || continue
    if [[ ",${permitidas}," == *",${uuid},"* ]]; then
      GPU_CONF_LINHAS_CERTAS=$((GPU_CONF_LINHAS_CERTAS + 1))
    else
      violacoes+="pid=${pid} na GPU ${uuid} (fora de ${permitidas})"$'\n'
    fi
  done <<< "$apps"
  if [[ -n "$violacoes" ]]; then
    falha "[guarda] VIOLAÇÃO DE ISOLAMENTO: processo(s) da sessão ${sid} em GPU não permitida:"
    sed '/^$/d; s/^/        /' <<< "$violacoes" >&2
    return 2
  fi
  return 0
}

# Confere (só avisa) que os processos da sessão herdaram CUDA_VISIBLE_DEVICES.
gpu_conferir_ambiente_sessao() {
  local sid="$1" esperado="$2" p v
  while IFS= read -r p; do
    [[ -r "/proc/${p}/environ" ]] || continue
    # O processo pode ter acabado entre a listagem e a leitura (zumbi): ignora.
    v="$(cat "/proc/${p}/environ" 2>/dev/null | tr '\0' '\n' | awk -F= '$1 == "CUDA_VISIBLE_DEVICES" {sub(/^[^=]*=/, ""); print; exit}' || true)"
    if [[ -n "$v" && "${v,,}" != "${esperado,,}" ]]; then
      aviso "[guarda] pid ${p} ($(cat "/proc/${p}/comm" 2>/dev/null)) com CUDA_VISIBLE_DEVICES='${v}', esperado '${esperado}'."
    fi
  done < <(pids_da_sessao "$sid")
}

# Mata a sessão $1 (grupo de processos criado por setsid): SIGTERM, espera $2
# segundos, SIGKILL no que sobrar. Só sinaliza PIDs da própria sessão.
matar_sessao() {
  local sid="$1" espera="${2:-60}" t restantes
  if [[ ! "$sid" =~ ^[0-9]+$ ]] || (( sid <= 1 )); then falha "PID de sessão inválido: '${sid}'"; return 1; fi
  kill -TERM -- "-${sid}" 2>/dev/null || kill -TERM "$sid" 2>/dev/null || true
  for (( t = 0; t < espera; t++ )); do
    restantes="$(pids_da_sessao "$sid")"
    [[ -z "$restantes" ]] && return 0
    sleep 1
  done
  aviso "Sessão ${sid} não terminou em ${espera}s com SIGTERM; enviando SIGKILL."
  kill -KILL -- "-${sid}" 2>/dev/null || true
  restantes="$(pids_da_sessao "$sid")"
  if [[ -n "$restantes" ]]; then
    # Processos da sessão que trocaram de grupo: sinal individual, PID a PID.
    # shellcheck disable=SC2086
    kill -KILL $restantes 2>/dev/null || true
  fi
  sleep 1
  [[ -z "$(pids_da_sessao "$sid")" ]]
}

# Soma do PSS (KiB) dos processos da sessão (memória real, sem contar em dobro
# as bibliotecas compartilhadas). Só lê /proc/<pid>/smaps_rollup dos próprios processos.
pss_da_sessao_kib() {
  local sid="$1" p total=0 v
  while IFS= read -r p; do
    v="$(awk '$1 == "Pss:" {print $2; exit}' "/proc/${p}/smaps_rollup" 2>/dev/null || true)"
    [[ "$v" =~ ^[0-9]+$ ]] && total=$((total + v))
  done < <(pids_da_sessao "$sid")
  printf '%s' "$total"
}
