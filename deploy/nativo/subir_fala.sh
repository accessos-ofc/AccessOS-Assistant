#!/usr/bin/env bash
# Sobe um SERVIDOR DE FALA (voz, fase 3: TTS neural pt-BR) no MODO NATIVO (venv do motor, sem Docker).
#
# python -m accessos_agente.voz.servidor_fala servir --papel <papel>, escutando SÓ num unix socket
# (nenhuma porta TCP), permissão 0600 (0660 com FALA_SOCKET_GRUPO). Dois papéis:
#
#   principal  FALA_MOTOR_PRINCIPAL (padrão qwen: Qwen3-TTS 0.6B via faster-qwen3-tts, GPU)
#              socket FALA_SOCKET (padrão ASSISTANT_DATA_DIR/run/voz/fala.sock)
#              CPUs FALA_CPUSET_PRINCIPAL (padrão 20-23, NUMA1), memória FALA_MEM_LIMIT_PRINCIPAL (8g)
#   reserva    FALA_MOTOR_RESERVA (padrão pocket: Pocket TTS, só CPU)
#              socket FALA_SOCKET_RESERVA (padrão .../fala-reserva.sock)
#              CPUs FALA_CPUSET_RESERVA (padrão 16-19, NUMA1), memória FALA_MEM_LIMIT_RESERVA (3g)
#
# O agente conversa com os dois (docs/PROTOCOLO_AGENTE.md §12.7) e só declara "fala" no hello com
# FALA_HABILITADO=1 e o `saude` de um deles respondendo. Ordem de subida: reserva, principal, agente.
#
# Ordem (falha fechada):
#   1. recusa se o papel já estiver rodando (--recriar para antes o atual) ou houver uma violação
#      registrada em run/<papel>.violacao (--violacao-conferida);
#   2. confere o venv do motor (venv-fala-<motor> com _ trocado por -, ex.: kokoro_gpu -> venv-fala-kokoro-gpu), os pesos e a voz de referência (0600, fora do repo);
#   3. CPUs: recusa CPUs em comum com o STT (pela afinidade REAL do processo de STT, se estiver no ar,
#      senão pelo VOZ_CPUSET do .env) ou com o outro servidor de fala, salvo --cpus-compartilhadas;
#      só então, com --recriar, para o servidor atual do papel;
#   4. GPU (motores qwen e kokoro_gpu): só FALA_GPU_UUID, por UUID. Recusa vazio, índice, a GPU de índice 0 (pelo
#      nvidia-smi, mesmo sem GPU_PROIBIDA_UUID), GPU_PROIBIDA_UUID, UUID fora de FALA_GPUS_PERMITIDAS
#      (obrigatória) e menos de FALA_MIN_LIVRE_MIB (8192) livres; depois a guarda comum
#      (gpu_guard_antes: nenhum processo na GPU). CUDA_DEVICE_ORDER=PCI_BUS_ID,
#      CUDA_VISIBLE_DEVICES=<UUID>, VRAM limitada a FALA_FRACAO_VRAM (0,30) no processo.
#      Motor de CPU (kokoro, pocket, piper): CUDA_VISIBLE_DEVICES vazio, GPU nenhuma;
#   5. lança em segundo plano com numactl/taskset (memória estrita no FALA_CPUSET_MEMS, padrão 1),
#      nice/ionice leves, threads fixas e limite de memória; PID em run/<papel>.pid, log em logs/;
#   6. vigia de GPU do papel (qwen/kokoro_gpu: só FALA_GPU_UUID; CPU: qualquer GPU é violação);
#   7. espera o `saude` aquecido no socket (carga + aquecimento, que captura os grafos CUDA);
#   8. confere a permissão do socket, que a sessão não escuta porta nenhuma e a GPU por PID.
#
# Papéis no ambiente do processo: ACCESSOS_ASSISTANT_PAPEL=fala (principal) ou fala-reserva.
#
# Uso:
#   deploy/nativo/subir_fala.sh reserva                 # Pocket no CPU
#   deploy/nativo/subir_fala.sh [principal]             # Qwen na GPU 1
#   deploy/nativo/subir_fala.sh principal --recriar     # para o atual e sobe com o .env atual
#   deploy/nativo/subir_fala.sh principal --timeout 900 # espera do saude (s; padrão 600)
#   deploy/nativo/subir_fala.sh ... --violacao-conferida | --cpus-compartilhadas
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"

PAPEL_FALA="principal"
RECRIAR=0
TIMEOUT=600
VIOLACAO_CONFERIDA=0
CPUS_COMPARTILHADAS=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    principal|reserva) PAPEL_FALA="$1"; shift ;;
    --recriar) RECRIAR=1; shift ;;
    --timeout) [[ $# -ge 2 ]] || abortar "--timeout exige um valor."; TIMEOUT="$2"; shift 2 ;;
    --violacao-conferida) VIOLACAO_CONFERIDA=1; shift ;;
    --cpus-compartilhadas) CPUS_COMPARTILHADAS=1; shift ;;
    -h|--help) sed -n '2,43p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) abortar "Argumento desconhecido: $1" ;;
  esac
done
[[ "$TIMEOUT" =~ ^[0-9]+$ ]] || abortar "--timeout inválido."
nativo_exigir_preparado

if [[ "$PAPEL_FALA" == "principal" ]]; then
  PAPEL="fala"; OUTRO="fala-reserva"
  MOTOR="${FALA_MOTOR_PRINCIPAL:-qwen}"
  CPUSET="${FALA_CPUSET_PRINCIPAL:-20-23}"
  MEM_LIMIT="${FALA_MEM_LIMIT_PRINCIPAL:-8g}"
  THREADS="${FALA_THREADS_PRINCIPAL:-4}"
else
  PAPEL="fala-reserva"; OUTRO="fala"
  MOTOR="${FALA_MOTOR_RESERVA:-pocket}"
  CPUSET="${FALA_CPUSET_RESERVA:-16-19}"
  MEM_LIMIT="${FALA_MEM_LIMIT_RESERVA:-3g}"
  THREADS="${FALA_THREADS_RESERVA:-4}"
fi
case "$MOTOR" in
  qwen) PACOTE="faster_qwen3_tts" ;;
  kokoro_gpu|kokoro) PACOTE="kokoro" ;;
  pocket) PACOTE="pocket_tts" ;;
  piper) PACOTE="piper"; aviso "Motor piper: só linha de base (GPL-3, processo separado); nunca em pacote entregue a cliente." ;;
  *) abortar "Motor '${MOTOR}' inválido para ${PAPEL_FALA} (qwen, kokoro_gpu, kokoro, pocket ou piper)." ;;
esac
[[ "$THREADS" =~ ^[0-9]+$ ]] && (( THREADS >= 1 && THREADS <= 64 )) || abortar "Threads inválidas: ${THREADS}."

ARQ_PID="${N_RUN}/${PAPEL}.pid"
ARQ_STATUS="${N_RUN}/${PAPEL}.status"
ARQ_INFO="${N_RUN}/${PAPEL}.info"
LOG="${N_LOGS}/${PAPEL}.log"
ALVO_FALA="${MOTOR//_/-}"   # kokoro_gpu -> venv-fala-kokoro-gpu (alvo do instalar_fala.sh)
VENV_FALA="${N_VENVS}/venv-fala-${ALVO_FALA}"
PY_FALA="${VENV_FALA}/bin/python"
AGENT_DIR="${REPO_DIR}/agent"

# 1. Já rodando (com --recriar, o atual só para depois das conferências baratas, logo antes da
#    guarda de GPU, que exige a GPU livre) / violação anterior.
if nativo_vivo "$PAPEL" && (( ! RECRIAR )); then
  abortar "Já há um servidor de fala ${PAPEL_FALA} rodando (PID $(tr -dc '0-9' < "$ARQ_PID")). Use --recriar para trocar."
fi
conferir_violacao_anterior "$PAPEL" "$VIOLACAO_CONFERIDA"

# 2. venv, pesos e voz de referência.
[[ -x "$PY_FALA" ]] || abortar "venv-fala-${ALVO_FALA} não instalado. Rode: deploy/nativo/instalar_fala.sh ${ALVO_FALA}"
# Sem GPU visível: o import ainda não passou pela guarda de GPU (passo 4).
CUDA_VISIBLE_DEVICES="" "$PY_FALA" -I -c "import ${PACOTE}, numpy" 2>/dev/null \
  || abortar "venv-fala-${ALVO_FALA} sem ${PACOTE}/numpy. Rode: deploy/nativo/instalar_fala.sh ${ALVO_FALA}"

dentro_do_repo() { [[ "$(realpath -m -- "$1")/" == "$(realpath -m -- "$REPO_DIR")/"* ]]; }
conferir_arquivo_privado() {
  # $1 = variável, $2 = caminho. Arquivo da voz de referência: existe, regular, fora do repo, 0600/0400.
  local nome="$1" arq="$2" modo
  [[ -n "$arq" ]] || abortar "${nome} não está definido no .env."
  [[ "$arq" == /* ]] || abortar "${nome} precisa ser absoluto."
  [[ -f "$arq" && ! -L "$arq" ]] || abortar "${nome} (${arq}) não existe ou não é arquivo regular."
  dentro_do_repo "$arq" && abortar "${nome} está dentro do repositório: a voz de referência nunca vai para o git."
  modo="$(stat -c %a "$arq")"
  [[ "$modo" == "600" || "$modo" == "400" ]] || abortar "${nome} com permissão ${modo}; use chmod 600 (voz é dado pessoal)."
  [[ "$(stat -c %u "$arq")" == "$(id -u)" ]] || abortar "${nome} não é de $(id -un)."
}
case "$MOTOR" in
  qwen)
    [[ -n "${FALA_QWEN_MODELO:-}" && -d "${FALA_QWEN_MODELO}" ]] || abortar "FALA_QWEN_MODELO precisa apontar para a pasta local dos pesos (PLANO_VOZ_FASE3.md §1.4)."
    conferir_arquivo_privado FALA_REF_AUDIO "${FALA_REF_AUDIO:-}"
    conferir_arquivo_privado FALA_REF_TEXTO "${FALA_REF_TEXTO:-}"
    ;;
  pocket)
    conferir_arquivo_privado FALA_REF_AUDIO "${FALA_REF_AUDIO:-}"
    ;;
  kokoro_gpu|kokoro)
    [[ -n "${FALA_KOKORO_MODELO:-}" && -d "${FALA_KOKORO_MODELO}" ]] || abortar "FALA_KOKORO_MODELO precisa apontar para a pasta local do Kokoro-82M (config.json, .pth e voices/)."
    voz_k="${FALA_KOKORO_VOZ:-pf_dora}"
    [[ "$voz_k" =~ ^p[fm]_[a-z]{1,24}$ ]] || abortar "FALA_KOKORO_VOZ inválida: ${voz_k} (só vozes pt-BR: pf_* ou pm_*)."
    [[ -f "${FALA_KOKORO_MODELO}/voices/${voz_k}.pt" ]] || abortar "Voz ${voz_k} não está em FALA_KOKORO_MODELO/voices/."
    ;;
  piper)
    [[ -n "${FALA_PIPER_MODELO:-}" && -f "${FALA_PIPER_MODELO}" ]] || abortar "FALA_PIPER_MODELO precisa apontar para o .onnx da voz."
    ;;
esac

# Sockets no disco de dados (o servidor cria o diretório 0700/0750 e recusa link simbólico).
export FALA_SOCKET="${FALA_SOCKET:-${DADOS}/run/voz/fala.sock}"
export FALA_SOCKET_RESERVA="${FALA_SOCKET_RESERVA:-${DADOS}/run/voz/fala-reserva.sock}"
if [[ "$PAPEL_FALA" == "principal" ]]; then SOCK="$FALA_SOCKET"; else SOCK="$FALA_SOCKET_RESERVA"; fi
[[ "$FALA_SOCKET" != "$FALA_SOCKET_RESERVA" ]] || abortar "FALA_SOCKET e FALA_SOCKET_RESERVA são o mesmo caminho."
[[ "$SOCK" == /* ]] || abortar "O socket da fala precisa ser absoluto."
(( ${#SOCK} <= 100 )) || abortar "Socket da fala longo demais (${#SOCK} > 100 bytes; limite do unix socket)."
if mesmo_fs_da_raiz "$(existente_mais_proximo "$(dirname "$SOCK")")"; then
  abortar "Socket da fala (${SOCK}) no disco do sistema: use um caminho dentro de ${DADOS}."
fi
if [[ -n "${FALA_SOCKET_GRUPO:-}" ]]; then
  getent group "$FALA_SOCKET_GRUPO" >/dev/null || abortar "FALA_SOCKET_GRUPO=${FALA_SOCKET_GRUPO} não existe."
  id -nG | tr ' ' '\n' | grep -qx -- "$FALA_SOCKET_GRUPO" || abortar "$(id -un) não está no grupo ${FALA_SOCKET_GRUPO}."
fi
# Pesos só do disco; nada de barra de progresso (pode citar nomes) nem telemetria.
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TQDM_DISABLE=1 HF_HUB_DISABLE_PROGRESS_BARS=1 TOKENIZERS_PARALLELISM=false
export OMP_NUM_THREADS="$THREADS" MKL_NUM_THREADS="$THREADS" OPENBLAS_NUM_THREADS="$THREADS"
export PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# 3. CPUs: nada em comum com o STT nem com o outro servidor de fala (salvo --cpus-compartilhadas).
expandir_cpus() {
  local parte a b
  local -a partes
  IFS=',' read -ra partes <<< "$1"
  for parte in "${partes[@]}"; do
    if [[ "$parte" =~ ^([0-9]+)-([0-9]+)$ ]]; then
      a="${BASH_REMATCH[1]}"; b="${BASH_REMATCH[2]}"
      (( a <= b )) || continue
      seq "$a" "$b"
    elif [[ "$parte" =~ ^[0-9]+$ ]]; then
      echo "$parte"
    fi
  done
}
afinidade_do_papel() {
  # Afinidade REAL do processo do papel $1, se estiver no ar (taskset -cp); senão vazio.
  local papel="$1" pid
  nativo_vivo "$papel" 2>/dev/null || return 0
  pid="$(tr -dc '0-9' < "${N_RUN}/${papel}.pid")"
  # O líder da sessão é o bash do lançador (sem afinidade fixa; o texto do comando aparece num
  # argumento dele) e o rotacionador de log também é python: vale o processo cujo argv tem "-m"
  # seguido do módulo do servidor (accessos_agente.voz.*), elemento por elemento.
  local p
  for p in $(pids_da_sessao "$pid"); do
    if tr '\0' '\n' < "/proc/${p}/cmdline" 2>/dev/null | grep -A1 -x -- '-m' | grep -q '^accessos_agente\.voz\.'; then
      taskset -cp "$p" 2>/dev/null | sed 's/.*: *//'
      return 0
    fi
  done
}
[[ "$CPUSET" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]] || abortar "Lista de CPUs inválida: '${CPUSET}'."
nossas="$(expandir_cpus "$CPUSET" | sort)"
conflitos=""
stt_real="$(afinidade_do_papel voz || true)"
if [[ -n "$stt_real" ]]; then
  comum="$(comm -12 <(echo "$nossas") <(expandir_cpus "$stt_real" | sort) | sort -n | paste -sd, -)"
  [[ -n "$comum" ]] && conflitos+="STT no ar (afinidade ${stt_real}) usa ${comum}; "
else
  comum="$(comm -12 <(echo "$nossas") <(expandir_cpus "${VOZ_CPUSET:-16-31,48-63}" | sort) | sort -n | paste -sd, -)"
  [[ -n "$comum" ]] && conflitos+="VOZ_CPUSET do STT (${VOZ_CPUSET:-16-31,48-63}, STT fora do ar agora) usa ${comum}; "
fi
outro_real="$(afinidade_do_papel "$OUTRO" || true)"
if [[ -n "$outro_real" ]]; then
  comum="$(comm -12 <(echo "$nossas") <(expandir_cpus "$outro_real" | sort) | sort -n | paste -sd, -)"
  [[ -n "$comum" ]] && conflitos+="${OUTRO} no ar usa ${comum}; "
fi
if [[ -n "$conflitos" ]]; then
  if (( CPUS_COMPARTILHADAS )); then
    aviso "CPUs ${CPUSET} em comum: ${conflitos}seguindo por --cpus-compartilhadas."
  else
    abortar "CPUs ${CPUSET} em comum: ${conflitos}ajuste FALA_CPUSET_$( [[ "$PAPEL_FALA" == principal ]] && echo PRINCIPAL || echo RESERVA ) (numactl -H mostra os núcleos livres) ou use --cpus-compartilhadas."
  fi
fi

# Tudo conferido: agora sim para o atual (--recriar).
if nativo_vivo "$PAPEL"; then
  "${NATIVO_DIR}/parar_fala.sh" "$PAPEL_FALA"
fi

# Regra da casa: GPU 0 (FindFace) antes de qualquer subida.
if command -v nvidia-smi >/dev/null 2>&1; then
  info "GPU 0 antes: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null || echo '?')"
fi

# 4. GPU.
GPU_PERMITIDAS=""
if [[ "$MOTOR" == "qwen" || "$MOTOR" == "kokoro_gpu" ]]; then
  e_placeholder "${FALA_GPU_UUID:-}" && abortar "O motor ${MOTOR} exige FALA_GPU_UUID no .env (UUID de nvidia-smi -L; nunca vazio, nunca índice, nunca a GPU 0)."
  [[ "$FALA_GPU_UUID" =~ $FORMATO_UUID_GPU ]] || abortar "FALA_GPU_UUID não tem formato de UUID de GPU (índice não é aceito)."
  e_placeholder "${FALA_GPUS_PERMITIDAS:-}" && abortar "FALA_GPUS_PERMITIDAS não está preenchido no .env (lista de UUIDs que a fala pode usar)."
  [[ ",${FALA_GPUS_PERMITIDAS,,}," == *",${FALA_GPU_UUID,,},"* ]] || abortar "FALA_GPU_UUID (${FALA_GPU_UUID}) fora de FALA_GPUS_PERMITIDAS. Abortado."
  exigir_comando nvidia-smi "A guarda de GPU precisa do nvidia-smi do host."
  gpus="$(nvidia-smi --query-gpu=index,uuid,memory.free --format=csv,noheader,nounits)" || abortar "nvidia-smi --query-gpu falhou; não é seguro iniciar."
  uuid0="$(awk -F', *' '$1 == "0" {print $2}' <<< "$gpus")"
  [[ -n "$uuid0" ]] || abortar "Não achei a GPU de índice 0 no nvidia-smi; não é seguro iniciar."
  [[ "${FALA_GPU_UUID,,}" != "${uuid0,,}" ]] || abortar "FALA_GPU_UUID é a GPU de índice 0 (FindFace). Abortado."
  [[ -z "${GPU_PROIBIDA_UUID:-}" || "${FALA_GPU_UUID,,}" != "${GPU_PROIBIDA_UUID,,}" ]] || abortar "FALA_GPU_UUID é a GPU PROIBIDA. Abortado."
  livre="$(awk -F', *' -v u="${FALA_GPU_UUID,,}" 'tolower($2) == u {print $3}' <<< "$gpus")"
  [[ -n "$livre" ]] || abortar "FALA_GPU_UUID (${FALA_GPU_UUID}) não existe neste host (nvidia-smi -L)."
  min_livre="${FALA_MIN_LIVRE_MIB:-8192}"
  [[ "$livre" =~ ^[0-9]+$ ]] && (( livre >= min_livre )) || abortar "A GPU ${FALA_GPU_UUID} tem ${livre} MiB livres (< ${min_livre}). Abortado."
  fracao="${FALA_FRACAO_VRAM:-0.30}"
  [[ "$fracao" =~ ^0?\.[0-9]+$ ]] || abortar "FALA_FRACAO_VRAM inválida: ${fracao} (ex.: 0.30)."
  export FALA_FRACAO_VRAM="$fracao"
  gpu_guard_antes "$PAPEL" "$FALA_GPU_UUID"   # nenhum processo na GPU; exporta CUDA_VISIBLE_DEVICES=<UUID>
  [[ "$CUDA_VISIBLE_DEVICES" == "$FALA_GPU_UUID" && "${CUDA_DEVICE_ORDER:-}" == "PCI_BUS_ID" ]] || abortar "Guarda de GPU não fixou o UUID. Abortado."
  GPU_PERMITIDAS="$FALA_GPU_UUID"
  GPU_MODO="${FALA_GPU_UUID} (VRAM limitada a ${fracao})"
else
  export CUDA_VISIBLE_DEVICES=""
  unset NVIDIA_VISIBLE_DEVICES ROCR_VISIBLE_DEVICES HIP_VISIBLE_DEVICES GPU_DEVICE_ORDINAL
  GPU_MODO="nenhuma (motor ${MOTOR} no CPU)"
fi

# 5. Lançamento.
numa_prefixo "$CPUSET" "${FALA_CPUSET_MEMS:-1}" estrito
memoria_prefixo "$PAPEL" "$MEM_LIMIT"
# shellcheck disable=SC2016  # $1..$3 expandem no bash filho
CMD=("${NUMA_PREFIXO[@]}" nice -n "${NATIVO_NICE:-5}" ionice -c2 -n7 bash -c 'cd "$1" && exec "$2" -s -B -u -m accessos_agente.voz.servidor_fala servir --papel "$3"' _ "$AGENT_DIR" "$PY_FALA" "$PAPEL_FALA")
info "Fala ${PAPEL_FALA}: motor ${MOTOR} | CPU: ${NUMA_MODO} | memória: ${MEM_MODO} | GPU: ${GPU_MODO} | socket: ${SOCK}"
cd "$N_RUN"
SESSAO_PID=""
trap_interrupcao "$PAPEL" "$ARQ_PID"
lancar_segundo_plano "$PAPEL" "$ARQ_PID" "$LOG" "$ARQ_STATUS" "${CMD[@]}"
PID="$LANCADO_PID"
# shellcheck disable=SC2034  # lida por interrompido_durante_subida (ambiente.sh)
SESSAO_PID="$PID"
abortar_matando() {
  parar_vigia "$PAPEL"
  matar_sessao "$PID" 15 || true
  rm -f -- "$ARQ_PID"
  abortar "$1"
}

# 6. Vigia: com nvidia-smi no host, sempre; sem ele, só faz sentido no CPU.
if command -v nvidia-smi >/dev/null 2>&1; then
  iniciar_vigia "$PAPEL" "$PID" "$GPU_PERMITIDAS" \
    || abortar_matando "A vigia de GPU não pôde ser iniciada: fala ${PAPEL_FALA} parada (falha fechada)."
elif [[ "$MOTOR" == "qwen" || "$MOTOR" == "kokoro_gpu" ]]; then
  abortar_matando "Motor ${MOTOR} sem nvidia-smi: não dá para vigiar a GPU."
else
  aviso "Sem nvidia-smi: fala ${PAPEL_FALA} no CPU sem vigia de GPU (limite de memória: ${MEM_MODO})."
fi
{
  echo "PID=${PID}"
  echo "INICIO=$(date -Iseconds)"
  echo "PAPEL_FALA=${PAPEL_FALA}"
  echo "FALA_MOTOR=${MOTOR}"
  echo "FALA_GPU_UUID=${GPU_PERMITIDAS}"
  echo "FALA_SOCKET=${SOCK}"
  echo "NUMA=${NUMA_MODO}"
  echo "MEMORIA=${MEM_MODO}"
  echo "LOG=${LOG}"
} > "$ARQ_INFO"
info "Fala ${PAPEL_FALA} lançada (sessão ${PID}); log: ${LOG}"

# 7. Espera o saude aquecido (o socket só aparece depois de carregar e aquecer).
pronto=0
for (( t = 0; t < TIMEOUT; t += 2 )); do
  if (cd "$AGENT_DIR" && "$PY_HOST" -s -B -m accessos_agente.voz.servidor_fala saude --papel "$PAPEL_FALA" > "${N_TMP}/${PAPEL}-saude.json" 2>/dev/null); then
    pronto=1; break
  fi
  if ! kill -0 "$PID" 2>/dev/null; then
    parar_vigia "$PAPEL"
    [[ -f "${N_RUN}/${PAPEL}.violacao" ]] && abortar "A vigia matou a fala ${PAPEL_FALA} durante a subida: $(cat "${N_RUN}/${PAPEL}.violacao"). Log: ${N_LOGS}/vigia-${PAPEL}.log"
    tail -n 20 "$LOG" >&2 || true
    abortar "A fala ${PAPEL_FALA} saiu durante a subida (status $(cat "$ARQ_STATUS" 2>/dev/null || echo '?'))."
  fi
  sleep 2
done
(( pronto )) || abortar_matando "Fala ${PAPEL_FALA} sem saude em ${TIMEOUT}s (log: ${LOG}). Processo parado."
ok "Fala ${PAPEL_FALA} pronta: $(cat "${N_TMP}/${PAPEL}-saude.json")"

# 8. Conferências finais.
modo_sock="$(stat -c %a "$SOCK" 2>/dev/null || echo '?')"
esperado="600"; [[ -n "${FALA_SOCKET_GRUPO:-}" ]] && esperado="660"
[[ "$modo_sock" == "$esperado" ]] || abortar_matando "Socket ${SOCK} com permissão ${modo_sock} (esperado ${esperado}). Fala parada."
if command -v ss >/dev/null 2>&1; then
  for p in $(pids_da_sessao "$PID"); do
    if ss -Hltnup 2>/dev/null | grep -q "pid=${p},"; then
      abortar_matando "A fala ${PAPEL_FALA} abriu uma porta TCP/UDP de escuta (não deveria). Fala parada."
    fi
  done
fi
if command -v nvidia-smi >/dev/null 2>&1; then
  rc=0
  gpu_conferir_sessao "$PID" "$GPU_PERMITIDAS" || rc=$?
  if (( rc == 2 )); then
    printf '%s violação de GPU na conferência final (sessão %s)\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$PID" > "${N_RUN}/${PAPEL}.violacao"
    abortar_matando "VIOLAÇÃO: a fala ${PAPEL_FALA} apareceu fora de '${GPU_PERMITIDAS:-nenhuma GPU}'. Processo MORTO."
  fi
  [[ -n "$GPU_PERMITIDAS" ]] && gpu_conferir_ambiente_sessao "$PID" "$GPU_PERMITIDAS"
  info "GPU 0 depois: $(nvidia-smi -i 0 --query-gpu=memory.used,utilization.gpu --format=csv,noheader 2>/dev/null || echo '?')"
fi
trap - INT HUP TERM
ok "Fala ${PAPEL_FALA} no ar: socket ${SOCK} (${modo_sock}), sem porta TCP, GPU: ${GPU_MODO}."
if [[ "${FALA_HABILITADO:-0}" == "1" ]]; then
  if nativo_vivo agente 2>/dev/null; then
    info "O agente já está no ar: a \"fala\" só entra no próximo hello (deploy/nativo/subir_agente.sh --recriar)."
  fi
else
  info "FALA_HABILITADO não é 1 no .env: o agente não vai declarar \"fala\". Ligue e rode deploy/nativo/subir_agente.sh --recriar."
fi
