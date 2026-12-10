# shellcheck shell=bash
# Variáveis definidas aqui são usadas pelos scripts que carregam este arquivo.
# shellcheck disable=SC2034
# Ambiente do MODO NATIVO do AccessOS Assistant (sem Docker, sem sudo).
# Uso: source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"  (nunca executar direto)
#
# Ao ser carregado, este arquivo:
# 1. lê deploy/.env com o mesmo parser dos demais scripts (sem executar o arquivo);
# 2. exige MODO_EXECUCAO=nativo (padrão) e valida ASSISTANT_DATA_DIR com as mesmas
#    regras de scripts/preparar_dados.sh (absoluto, terminado em "accessos-assistant");
# 3. RECUSA rodar se ASSISTANT_DATA_DIR (ou o repositório) estiver no mesmo sistema
#    de arquivos de "/" (sda2 no servidor atual, que também guarda /var/lib/docker e
#    /home e está enchendo com log da produção): compara st_dev com o de "/" e o
#    ponto de montagem informado por findmnt;
# 4. aponta TODOS os caches, temporários, configurações e o próprio HOME para dentro
#    de ASSISTANT_DATA_DIR, para que nada (uv, pip, Hugging Face, torch, Triton,
#    vLLM, FlashInfer, CUDA, Unsloth) grave no disco do sistema;
# 5. desliga telemetria (vLLM, Hugging Face, W&B, DO_NOT_TRACK);
# 6. prende a comunicação interna do torch/vLLM (gloo, NCCL, rendezvous) no
#    loopback e zera o limite de core dump (nada de core no disco do sistema).
#
# Layout de ASSISTANT_DATA_DIR (ex.: /srv/dados/accessos-assistant):
#   ferramentas/   uv fixado (versão + sha256)        python/    Pythons gerenciados pelo uv
#   venvs/         venv-vllm, venv-treino, venv-eval   models/    snapshot BF16 do modelo base
#   cache/         uv, pip, huggingface, vllm, torch, triton, inductor, flashinfer, cuda...
#   config/ share/ state/ home/   XDG_* e HOME isolados
#   tmp/           TMPDIR                              logs/      vllm.log, treino, freeze, vigia
#   run/           PIDs e estado                       treino/    data/ (dataset) e output/ (experimentos)

# shellcheck source=../scripts/lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)/lib.sh"
# shellcheck source=../scripts/dados_comum.sh
source "${DEPLOY_DIR}/scripts/dados_comum.sh"
# shellcheck source=gpu_guard.sh
source "${DEPLOY_DIR}/nativo/gpu_guard.sh"

NATIVO_DIR="${DEPLOY_DIR}/nativo"
REQUISITOS_DIR="${NATIVO_DIR}/requisitos"
MEM_PREFIXO=(); MEM_MODO="desligado"; MEM_LIMITE_BYTES=0
NUMA_PREFIXO=(); NUMA_MODO=""

carregar_env
MODO_ATUAL="$(modo_execucao)"
# parar_vllm.sh, parar_treino.sh e status.sh só leem estado ou param processos:
# definem NATIVO_ACEITA_QUALQUER_MODO=1 para continuar funcionando depois que o
# .env passou para MODO_EXECUCAO=docker com um processo nativo ainda rodando.
if [[ "$MODO_ATUAL" != "nativo" ]]; then
  if [[ "${NATIVO_ACEITA_QUALQUER_MODO:-0}" == "1" ]]; then
    aviso "MODO_EXECUCAO=${MODO_ATUAL} no .env; seguindo mesmo assim só para consultar/parar processos nativos."
  else
    abortar "MODO_EXECUCAO=${MODO_EXECUCAO} no .env: os scripts de deploy/nativo/ só rodam com MODO_EXECUCAO=nativo (o modo Docker usa deploy/scripts/subir.sh). Para parar um vLLM ou treino nativo que ficou rodando: deploy/nativo/parar_vllm.sh ou deploy/nativo/parar_treino.sh (funcionam em qualquer modo); estado: deploy/nativo/status.sh."
  fi
fi

# Python do host (3.10, só biblioteca padrão) para utilitários pequenos.
exigir_comando python3 "Python 3 do host (só biblioteca padrão)."
PY_HOST="$(command -v python3)"

# Valida o caminho (define DADOS) sem depender do Docker.
validar_caminho_dados

# Caminho existente mais próximo (para medir disco antes de criar diretórios).
existente_mais_proximo() {
  local p="$1"
  while [[ ! -e "$p" && "$p" != "/" ]]; do p="$(dirname "$p")"; done
  printf '%s' "$p"
}

# Verdadeiro se o caminho $1 está no MESMO sistema de arquivos de "/".
# Compara st_dev (stat) e confere o ponto de montagem com findmnt.
mesmo_fs_da_raiz() {
  local alvo dev_alvo dev_raiz mnt
  alvo="$(existente_mais_proximo "$1")"
  dev_alvo="$(stat -L -c %d "$alvo" 2>/dev/null)" || return 0
  dev_raiz="$(stat -L -c %d / 2>/dev/null)" || return 0
  [[ "$dev_alvo" == "$dev_raiz" ]] && return 0
  if command -v findmnt >/dev/null 2>&1; then
    mnt="$(findmnt -n -o TARGET --target "$alvo" 2>/dev/null | head -1)"
    [[ -z "$mnt" || "$mnt" == "/" ]] && return 0
  fi
  return 1
}

descrever_fs() {
  local alvo
  alvo="$(existente_mais_proximo "$1")"
  if command -v findmnt >/dev/null 2>&1; then
    findmnt -n -o SOURCE,TARGET,FSTYPE --target "$alvo" 2>/dev/null | head -1 | awk '{printf "%s em %s (%s)", $1, $2, $3}'
  else
    df -P "$alvo" | awk 'NR == 2 {printf "%s em %s", $1, $6}'
  fi
  printf ' [st_dev=%s]' "$(stat -L -c %d "$alvo" 2>/dev/null || echo '?')"
}

if mesmo_fs_da_raiz "$DADOS"; then
  abortar "ASSISTANT_DATA_DIR=${DADOS} está no MESMO sistema de arquivos de / ($(descrever_fs "$DADOS")). O modo nativo só roda num disco separado (ex.: /srv/dados) para nada cair no disco do sistema. Raiz: $(descrever_fs /)."
fi
if mesmo_fs_da_raiz "$REPO_DIR"; then
  abortar "O repositório (${REPO_DIR}) está no disco do sistema ($(descrever_fs "$REPO_DIR")). Clone-o dentro do disco de dados (ex.: /srv/dados/AccessOS-Assistant): adaptadores, datasets e relatórios são gravados nele."
fi

# ---------------------------------------------------------------------------
# Caminhos do modo nativo
# ---------------------------------------------------------------------------
N_FERRAMENTAS="${DADOS}/ferramentas"
N_PYTHON="${DADOS}/python"
N_VENVS="${DADOS}/venvs"
N_MODELS="${DADOS}/models"
N_CACHE="${DADOS}/cache"
N_LOGS="${DADOS}/logs"
N_RUN="${DADOS}/run"
N_TMP="${DADOS}/tmp"
N_TREINO="${DADOS}/treino"
VENV_VLLM="${N_VENVS}/venv-vllm"
VENV_TREINO="${N_VENVS}/venv-treino"
VENV_EVAL="${N_VENVS}/venv-eval"
VENV_AGENTE="${N_VENVS}/venv-agente"
VENV_VOZ="${N_VENVS}/venv-voz"
UV_BIN="${N_FERRAMENTAS}/bin/uv"
MODELO_DIR="${N_MODELS}/${BASE_MODEL_DIRNAME:-Qwen3.5-9B}"
# Saídas do treino: por padrão dentro de ASSISTANT_DATA_DIR (o .env não aceita referências).
TRAIN_DATA_DIR="${TRAIN_DATA_DIR:-${N_TREINO}/data}"
TRAIN_OUTPUT_DIR="${TRAIN_OUTPUT_DIR:-${N_TREINO}/output}"
ADAPTERS_ABS="${ADAPTERS_DIR:-./adapters}"
[[ "$ADAPTERS_ABS" = /* ]] || ADAPTERS_ABS="${DEPLOY_DIR}/${ADAPTERS_ABS#./}"
export TRAIN_DATA_DIR TRAIN_OUTPUT_DIR

for _caminho in "$TRAIN_DATA_DIR" "$TRAIN_OUTPUT_DIR" "$ADAPTERS_ABS"; do
  if mesmo_fs_da_raiz "$_caminho"; then
    abortar "${_caminho} está no disco do sistema ($(descrever_fs "$_caminho")). Aponte TRAIN_DATA_DIR/TRAIN_OUTPUT_DIR/ADAPTERS_DIR para o disco de dados."
  fi
done
unset _caminho

# HOME real (antes do isolamento), só para conferir vazamentos depois.
HOME_REAL="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6)"
HOME_REAL="${HOME_REAL:-${HOME:-/}}"

# ---------------------------------------------------------------------------
# Caches, temporários e configurações: tudo dentro de ASSISTANT_DATA_DIR
# ---------------------------------------------------------------------------
# HOME isolado é a rede de segurança para qualquer biblioteca que grave em ~
# sem variável própria (ex.: ~/.nv, ~/.triton, ~/.cache/flashinfer, ~/.config/vllm).
if [[ "${NATIVO_HOME_ISOLADO:-1}" == "1" ]]; then
  export HOME="${DADOS}/home"
fi
export XDG_CACHE_HOME="${N_CACHE}/xdg"
export XDG_CONFIG_HOME="${DADOS}/config"
export XDG_DATA_HOME="${DADOS}/share"
export XDG_STATE_HOME="${DADOS}/state"
export TMPDIR="${N_TMP}" TMP="${N_TMP}" TEMP="${N_TMP}"
# uv: binário, Pythons gerenciados, cache e ferramentas. Ignora uv.toml do usuário
# e nunca mexe no PATH/perfil do shell; só usa Python gerenciado (não o 3.10 do host).
export UV_CACHE_DIR="${N_CACHE}/uv"
export UV_PYTHON_INSTALL_DIR="${N_PYTHON}"
export UV_PYTHON_BIN_DIR="${N_PYTHON}/bin"
export UV_TOOL_DIR="${N_FERRAMENTAS}/uv-tools"
export UV_TOOL_BIN_DIR="${N_FERRAMENTAS}/uv-tools/bin"
export UV_NO_CONFIG=1 UV_NO_MODIFY_PATH=1
export UV_MANAGED_PYTHON=1 UV_PYTHON_DOWNLOADS=manual
# pip (só dentro dos venvs; o host não tem pip) e Python.
export PIP_CACHE_DIR="${N_CACHE}/pip" PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_CONFIG_FILE=/dev/null
export PYTHONNOUSERSITE=1 PYTHONPYCACHEPREFIX="${N_CACHE}/pycache"
# Hugging Face.
export HF_HOME="${N_CACHE}/huggingface"
export HF_HUB_CACHE="${HF_HOME}/hub" HF_XET_CACHE="${HF_HOME}/xet"
export HF_ASSETS_CACHE="${HF_HOME}/assets" HF_DATASETS_CACHE="${HF_HOME}/datasets"
# PyTorch, Triton, Inductor, CUDA (cache de JIT de PTX), FlashInfer, vLLM, Unsloth.
export TORCH_HOME="${N_CACHE}/torch" TORCH_EXTENSIONS_DIR="${N_CACHE}/torch_extensions"
export TORCHINDUCTOR_CACHE_DIR="${N_CACHE}/torchinductor"
export TRITON_HOME="${N_CACHE}/triton-home" TRITON_CACHE_DIR="${N_CACHE}/triton"
export CUDA_CACHE_PATH="${N_CACHE}/cuda-compute" CUDA_CACHE_MAXSIZE=4294967296
export FLASHINFER_WORKSPACE_BASE="${N_CACHE}/flashinfer-base"
export VLLM_CACHE_ROOT="${N_CACHE}/vllm" VLLM_CONFIG_ROOT="${DADOS}/config/vllm"
export VLLM_ASSETS_CACHE="${N_CACHE}/vllm/assets" VLLM_RPC_BASE_PATH="${N_TMP}"
export UNSLOTH_COMPILE_LOCATION="${N_CACHE}/unsloth_compiled_cache"
export NUMBA_CACHE_DIR="${N_CACHE}/numba" MPLCONFIGDIR="${DADOS}/config/matplotlib"
export OUTLINES_CACHE_DIR="${N_CACHE}/outlines" TIKTOKEN_CACHE_DIR="${N_CACHE}/tiktoken"
export CUPY_CACHE_DIR="${N_CACHE}/cupy"
# Telemetria desligada.
export VLLM_NO_USAGE_STATS=1 VLLM_DO_NOT_TRACK=1 DO_NOT_TRACK=1
export HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_IMPLICIT_TOKEN=1
export WANDB_DISABLED=true WANDB_MODE=disabled GRADIO_ANALYTICS_ENABLED=False
export PATH="${N_FERRAMENTAS}/bin:${PATH}"
# Comunicação interna só no loopback. Com uma GPU o vLLM cria o grupo CPU do gloo
# (vllm/distributed/parallel_state.py), que escuta no IP para o qual o hostname
# resolve (pode ser o da LAN); no treino trl/FSDP2 o NCCL e o rendezvous do
# accelerate também abririam portas na rede do host. No Docker isso ficava preso
# na rede bridge do container; aqui é preso no "lo".
export GLOO_SOCKET_IFNAME=lo NCCL_SOCKET_IFNAME=lo
export VLLM_HOST_IP=127.0.0.1 VLLM_LOOPBACK_IP=127.0.0.1 MASTER_ADDR=127.0.0.1
# Sem core dump: um processo com dezenas de GB mapeados geraria o core no
# diretório de trabalho (ou no apport), no disco do sistema. Vale para todos os
# processos iniciados pelos scripts do modo nativo (o limite é herdado).
ulimit -c 0 2>/dev/null || true
# Compilador C do Triton (vLLM e Unsloth compilam o lançador CUDA na primeira
# execução). Se o host não tem gcc/clang utilizável, instalar.sh instala o
# "zig cc" (pacote ziglang, fixado por hash) e cria o marcador usar-zig-cc.
export ZIG_GLOBAL_CACHE_DIR="${N_CACHE}/zig" ZIG_LOCAL_CACHE_DIR="${N_CACHE}/zig"
CC_ZIG_ATIVO=0
if [[ -z "${CC:-}" && -f "${N_FERRAMENTAS}/usar-zig-cc" && -x "${N_FERRAMENTAS}/bin/zig-cc" ]]; then
  export CC="${N_FERRAMENTAS}/bin/zig-cc" CXX="${N_FERRAMENTAS}/bin/zig-c++"
  CC_ZIG_ATIVO=1
fi

# Diretórios que os scripts esperam (criados por instalar.sh; os demais scripts
# só recriam subpastas dentro de um ASSISTANT_DATA_DIR já marcado).
NATIVO_SUBDIRS=(
  ferramentas ferramentas/bin python venvs models logs run tmp home config config/vllm share state
  treino treino/data treino/output
  cache cache/xdg cache/uv cache/pip cache/pycache cache/huggingface cache/huggingface/hub
  cache/huggingface/xet cache/torch cache/torch_extensions cache/torchinductor cache/triton
  cache/triton-home cache/cuda-compute cache/flashinfer-base cache/vllm cache/unsloth_compiled_cache
  cache/numba cache/outlines cache/tiktoken cache/cupy cache/zig
  logs/violacoes
)

# Cria ASSISTANT_DATA_DIR (sem sudo) e as subpastas. Recusa diretório existente,
# não vazio e sem o marcador (pode ser de outro serviço).
nativo_preparar_diretorios() {
  local d criado=0
  if [[ -e "$DADOS" && ! -d "$DADOS" ]]; then abortar "${DADOS} existe e não é diretório."; fi
  if [[ -d "$DADOS" && ! -f "${DADOS}/${MARCADOR}" && -n "$(ls -A "$DADOS" 2>/dev/null)" ]]; then
    abortar "${DADOS} já existe, não está vazio e não tem o marcador ${MARCADOR}: pode ser de outro serviço."
  fi
  if [[ ! -d "$DADOS" ]]; then
    [[ -w "$(dirname "$DADOS")" ]] || abortar "Sem permissão de escrita em $(dirname "$DADOS") (o modo nativo não usa sudo)."
    mkdir -- "$DADOS"; criado=1
  fi
  [[ -w "$DADOS" ]] || abortar "Sem permissão de escrita em ${DADOS}."
  chmod 700 "$DADOS" 2>/dev/null || true
  for d in "${NATIVO_SUBDIRS[@]}"; do mkdir -p -- "${DADOS}/${d}"; done
  if [[ ! -f "${DADOS}/${MARCADOR}" ]]; then
    printf 'Diretório de dados do AccessOS Assistant (modo nativo). Criado por deploy/nativo/instalar.sh em %s.\n' \
      "$(date -Iseconds)" > "${DADOS}/${MARCADOR}"
  fi
  (( criado )) && ok "Criado ${DADOS} ($(descrever_fs "$DADOS"))."
  return 0
}

# Para os scripts que não instalam: exige o marcador e recria subpastas faltantes.
nativo_exigir_preparado() {
  [[ -f "${DADOS}/${MARCADOR}" ]] || abortar "${DADOS} não foi preparado. Rode antes: deploy/nativo/instalar.sh"
  local d
  for d in "${NATIVO_SUBDIRS[@]}"; do [[ -d "${DADOS}/${d}" ]] || mkdir -p -- "${DADOS}/${d}"; done
}

# Lista caches típicos no disco do sistema (HOME real e /tmp) alterados depois do
# marcador de ASSISTANT_DATA_DIR. Saída vazia = nenhum vazamento detectado.
verificar_vazamentos() {
  local ref="${DADOS}/${MARCADOR}" c
  [[ -f "$ref" ]] || return 0
  local candidatos=(
    "${HOME_REAL}/.cache/huggingface" "${HOME_REAL}/.cache/vllm" "${HOME_REAL}/.cache/uv"
    "${HOME_REAL}/.cache/pip" "${HOME_REAL}/.cache/torch" "${HOME_REAL}/.cache/flashinfer"
    "${HOME_REAL}/.cache/triton" "${HOME_REAL}/.triton" "${HOME_REAL}/.nv" "${HOME_REAL}/.config/vllm"
    "${HOME_REAL}/.local/share/uv" "${HOME_REAL}/.local/bin" "${HOME_REAL}/unsloth_compiled_cache"
    "/tmp/torchinductor_$(id -un)" "/tmp/vllm" "/tmp/flashinfer"
  )
  for c in "${candidatos[@]}"; do
    [[ -e "$c" ]] || continue
    if [[ -n "$(find "$c" -maxdepth 3 -newer "$ref" -print -quit 2>/dev/null)" ]]; then
      printf '%s\n' "$c"
    fi
  done
}

# Prefixo de NUMA: numactl se existir (CPUs + política de memória), senão taskset.
# $1 = lista de CPUs; $2 = nó de memória; $3 = estrito|preferido. Define NUMA_PREFIXO e NUMA_MODO.
numa_prefixo() {
  local cpus="$1" no="$2" politica="${3:-preferido}"
  [[ "$cpus" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]] || abortar "Lista de CPUs inválida: '${cpus}'."
  if command -v numactl >/dev/null 2>&1 && [[ "$no" =~ ^[0-9]+$ ]]; then
    if [[ "$politica" == "estrito" ]]; then
      NUMA_PREFIXO=(numactl "--physcpubind=${cpus}" "--membind=${no}")
    else
      NUMA_PREFIXO=(numactl "--physcpubind=${cpus}" "--preferred=${no}")
    fi
    NUMA_MODO="numactl (CPUs ${cpus}, memória ${politica} no nó ${no})"
  else
    exigir_comando taskset "Sem numactl nem taskset não dá para fixar as CPUs no nó NUMA."
    NUMA_PREFIXO=(taskset -c "$cpus")
    NUMA_MODO="taskset -c ${cpus} (sem numactl: memória alocada por first-touch nas CPUs do nó)"
  fi
}

# Limite de memória sem root. Define MEM_PREFIXO, MEM_MODO e MEM_LIMITE_BYTES.
#
# - cgroup (preferido): "systemd-run --user --scope -p MemoryMax=..." cria um
#   escopo no gerenciador systemd do próprio usuário (sem sudo). Só é usado se:
#   (a) o controlador "memory" estiver delegado ao user@UID.service (cgroup v2) e
#   (b) o usuário tiver "linger" ligado (loginctl show-user). Sem linger, o
#   user@UID.service para quando a última sessão SSH fecha e mata o escopo junto,
#   derrubando o vLLM/treino no logout. Com nohup+setsid o processo fica no
#   escopo da sessão SSH, que sobrevive ao logout (KillUserProcesses=no, padrão do Ubuntu).
# - Sem cgroup: oom_score_adj=500 (o kernel mata o assistente antes da produção
#   sob pressão de memória; aumentar o próprio oom_score_adj não exige root) e a
#   vigia (vigia_gpu.sh) mede o PSS da sessão e mata o processo acima do limite.
# - Por que NÃO "ulimit -v": o CUDA reserva dezenas a centenas de GB de espaço de
#   endereçamento virtual (UVM) sem usar RAM; RLIMIT_AS faz a inicialização do CUDA
#   e o cudaMalloc falharem. RLIMIT_RSS é ignorado pelo Linux desde o 2.6.
memoria_prefixo() {
  local papel="$1" limite="$2" ctrl linger
  MEM_PREFIXO=(); MEM_MODO="desligado"; MEM_LIMITE_BYTES=0
  [[ -n "$limite" && "${NATIVO_LIMITE_MEMORIA:-auto}" != "nao" ]] || return 0
  MEM_LIMITE_BYTES="$(tamanho_em_bytes "$limite")" || abortar "Limite de memória inválido: '${limite}' (ex.: 48g)."
  MEM_MODO="vigia (PSS da sessão > ${limite} mata o processo) + oom_score_adj=500"
  [[ "${NATIVO_LIMITE_MEMORIA:-auto}" == "vigia" ]] && return 0
  command -v systemd-run >/dev/null 2>&1 || return 0
  ctrl="/sys/fs/cgroup/user.slice/user-$(id -u).slice/user@$(id -u).service/cgroup.controllers"
  grep -qw memory "$ctrl" 2>/dev/null || return 0
  linger="$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null || echo no)"
  if [[ "$linger" != "yes" ]]; then
    info "systemd-run --user disponível, mas sem linger: usando a vigia como limite de memória (ver README do modo nativo)."
    return 0
  fi
  systemd-run --user --scope --quiet --collect -p "MemoryMax=${MEM_LIMITE_BYTES}" -- true >/dev/null 2>&1 || return 0
  MEM_PREFIXO=(systemd-run --user --scope --quiet --collect
               --unit "accessos-assistant-${papel}-$(date +%s)"
               -p "MemoryMax=${MEM_LIMITE_BYTES}" -p "MemorySwapMax=0" --)
  MEM_MODO="cgroup (systemd-run --user --scope MemoryMax=${limite})"
}

# Lança um comando em segundo plano, em sessão própria (setsid + nohup), com log
# rotacionado por tamanho. Grava o PID do líder da sessão em $2 e o código de
# saída em $4 quando terminar. Exporta ACCESSOS_ASSISTANT_PAPEL=$1 (marca usada
# por parar_vllm.sh para provar que o PID é nosso antes de mandar sinal).
# $1 papel, $2 arquivo de PID, $3 arquivo de log, $4 arquivo de status; resto = comando.
lancar_segundo_plano() {
  local papel="$1" arq_pid="$2" log="$3" arq_status="$4"; shift 4
  local max_bytes n_arqs t
  # O diretório de trabalho é herdado pelo processo: nunca no disco do sistema
  # (arquivos relativos gravados por bibliotecas iriam para lá).
  if mesmo_fs_da_raiz "$PWD"; then
    abortar "Diretório de trabalho (${PWD}) no disco do sistema: o processo ${papel} não será iniciado dali."
  fi
  max_bytes="$(tamanho_em_bytes "${NATIVO_LOG_MAX:-100m}")" || abortar "NATIVO_LOG_MAX inválido."
  n_arqs="${NATIVO_LOG_ARQUIVOS:-5}"
  rm -f -- "$arq_pid" "$arq_status"
  # Aspas simples de propósito: o script abaixo é expandido pelo bash filho.
  # shellcheck disable=SC2016
  ACCESSOS_ASSISTANT_PAPEL="$papel" setsid nohup "${MEM_PREFIXO[@]}" bash -c '
    echo "$$" > "$1"
    arq_status="$2"; log="$3"; rotador="$4"; max="$5"; n="$6"; py="$7"; shift 7
    echo 500 > /proc/self/oom_score_adj 2>/dev/null || true
    ulimit -c 0 2>/dev/null || true
    "$@" < /dev/null 2>&1 | "$py" -I "$rotador" --rotacionar-ao-iniciar "$log" "$max" "$n"
    st="${PIPESTATUS[0]}"
    echo "$st" > "$arq_status"
    exit "$st"
  ' accessos-assistant-"$papel" "$arq_pid" "$arq_status" "$log" "${NATIVO_DIR}/rotacionar_log.py" \
    "$max_bytes" "$n_arqs" "$PY_HOST" "$@" > /dev/null 2>&1 < /dev/null &
  for (( t = 0; t < 50; t++ )); do
    [[ -s "$arq_pid" ]] && break
    sleep 0.2
  done
  [[ -s "$arq_pid" ]] || abortar "O processo ${papel} não gravou o PID em ${arq_pid}."
  LANCADO_PID="$(tr -dc '0-9' < "$arq_pid")"
}

# (pid_e_nosso fica em deploy/scripts/lib.sh, usado também pelo preflight.)

# Limite de memória que a vigia aplica (bytes; 0 = cgroup ou nenhum), conforme MEM_MODO.
limite_mem_vigia() {
  if [[ "${MEM_MODO:-}" == vigia* ]]; then printf '%s' "${MEM_LIMITE_BYTES:-0}"; else printf '0'; fi
}

# Inicia a vigia de GPU (e de memória, sem cgroup) para a sessão $2 do papel $1.
# $3 = UUIDs permitidos (vírgula); $4 = limite de memória em bytes (opcional,
# padrão: limite_mem_vigia). Espera a vigia gravar o PID e conferir a marca:
# retorna 1 se ela não subir (quem chama mata a sessão: falha fechada).
iniciar_vigia() {
  local papel="$1" sid="$2" uuids="$3" lim="${4:-}" arq t pid
  [[ "${NATIVO_VIGIA:-1}" == "1" ]] || { aviso "NATIVO_VIGIA=0: sem vigia contínua de GPU para ${papel}."; return 0; }
  [[ -n "$lim" ]] || lim="$(limite_mem_vigia)"
  arq="${N_RUN}/vigia-${papel}.pid"
  rm -f -- "$arq"
  ACCESSOS_ASSISTANT_PAPEL="vigia-${papel}" setsid nohup bash "${NATIVO_DIR}/vigia_gpu.sh" \
    "$papel" "$sid" "$uuids" "${NATIVO_VIGIA_INTERVALO:-15}" "$lim" "$arq" \
    >> "${N_LOGS}/vigia-${papel}.log" 2>&1 < /dev/null &
  for (( t = 0; t < 50; t++ )); do
    [[ -s "$arq" ]] && break
    sleep 0.2
  done
  pid="$(tr -dc '0-9' < "$arq" 2>/dev/null || true)"
  if ! pid_e_nosso "$pid" "vigia-${papel}"; then
    falha "A vigia de GPU de ${papel} não subiu (veja ${N_LOGS}/vigia-${papel}.log)."
    return 1
  fi
  ok "Vigia de GPU iniciada (PID ${pid}; log: ${N_LOGS}/vigia-${papel}.log; a cada ${NATIVO_VIGIA_INTERVALO:-15}s)."
}

# Verdadeiro se a vigia do papel $1 está rodando (PID com a marca vigia-<papel>).
vigia_ativa() {
  local arq="${N_RUN}/vigia-${1}.pid"
  [[ -f "$arq" ]] && pid_e_nosso "$(tr -dc '0-9' < "$arq")" "vigia-${1}"
}

# Registro de violação (GPU fora do papel ou limite de memória) do papel $1.
# Sem $2=1, aborta mostrando o registro: a próxima subida não pode apagar a
# evidência sem querer. Com $2=1 (opção --violacao-conferida), move o registro
# para logs/violacoes/<papel>-<data>.txt e segue.
conferir_violacao_anterior() {
  local papel="$1" conferida="${2:-0}" arq destino
  arq="${N_RUN}/${papel}.violacao"
  [[ -f "$arq" ]] || return 0
  if [[ "$conferida" != "1" ]]; then
    falha "Há uma VIOLAÇÃO registrada para ${papel} (${arq}):"
    sed 's/^/        /' "$arq" >&2
    abortar "Entenda a causa antes de subir de novo (logs/vigia-${papel}.log, RUNBOOK N11). Depois de conferir, repita o comando com --violacao-conferida (o registro vai para ${N_LOGS}/violacoes/)."
  fi
  mkdir -p -- "${N_LOGS}/violacoes"
  destino="${N_LOGS}/violacoes/${papel}-$(date +%Y%m%d-%H%M%S).txt"
  mv -f -- "$arq" "$destino"
  info "Violação anterior de ${papel} conferida pelo operador; registro movido para ${destino}."
}

# Instala, ANTES de lançar o processo do papel $1, um trap para INT/HUP/TERM:
# se o script for interrompido (Ctrl+C, queda do SSH) antes de a vigia estar
# ativa, a sessão lançada é morta (falha fechada); com a vigia ativa, o
# processo segue em segundo plano vigiado e o script só sai.
# Usa as variáveis globais SESSAO_PID (PID lançado; vazio até o lançamento) e
# o arquivo de PID $2.
trap_interrupcao() {
  local papel="$1" arq_pid="$2"
  # shellcheck disable=SC2064
  trap "interrompido_durante_subida '${papel}' '${arq_pid}'" INT HUP TERM
}
interrompido_durante_subida() {
  local papel="$1" arq_pid="$2" pid
  trap - INT HUP TERM
  echo
  pid="${SESSAO_PID:-}"
  [[ -n "$pid" ]] || pid="$(tr -dc '0-9' < "$arq_pid" 2>/dev/null || true)"
  if [[ -n "$pid" ]] && pid_e_nosso "$pid" "$papel"; then
    if [[ "${NATIVO_VIGIA:-1}" == "1" ]] && ! vigia_ativa "$papel"; then
      falha "Interrompido antes de a vigia de GPU de ${papel} estar ativa: parando a sessão ${pid} (falha fechada)."
      matar_sessao "$pid" 30 || true
      rm -f -- "$arq_pid"
      exit 130
    fi
    aviso "Interrompido: o ${papel} continua em segundo plano (PID ${pid}) com a vigia de GPU ativa. Estado: deploy/nativo/status.sh | parar: deploy/nativo/parar_${papel}.sh"
  fi
  exit 130
}

# Para a vigia do papel $1, se estiver rodando.
parar_vigia() {
  local papel="$1" arq pid
  arq="${N_RUN}/vigia-${papel}.pid"
  [[ -f "$arq" ]] || return 0
  pid="$(tr -dc '0-9' < "$arq")"
  if pid_e_nosso "$pid" "vigia-${papel}"; then
    kill -TERM "$pid" 2>/dev/null || true
  fi
  rm -f -- "$arq"
}
