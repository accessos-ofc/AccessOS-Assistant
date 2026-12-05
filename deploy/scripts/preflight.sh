#!/usr/bin/env bash
# Preflight do AccessOS Assistant: confere, SEM ALTERAR NADA, se é seguro subir
# o vLLM (ou o treino) no servidor GPU. Atende aos dois modos (MODO_EXECUCAO no .env):
#   nativo (padrão): venvs em ASSISTANT_DATA_DIR, sem Docker. REPROVA se
#     ASSISTANT_DATA_DIR (ou o repositório/saídas do treino) estiver no mesmo
#     sistema de arquivos de /; o disco / só gera AVISO abaixo de
#     PREFLIGHT_ALERTA_RAIZ_GB (o assistente não grava lá); o disco de dados precisa
#     comportar venvs, modelo, caches e checkpoints e ainda sobrar
#     PREFLIGHT_RESERVA_DADOS_GB. Containers de outras stacks continuam sendo
#     conferidos (se o Docker estiver acessível), porque podem usar as GPUs.
#   docker: imagens no disco do Docker e reserva da produção PREFLIGHT_RESERVA_PRODUCAO_GB.
#
# Uso:
#   ./scripts/preflight.sh            # confere a primeira subida do vLLM (padrão)
#   ./scripts/preflight.sh recriar    # (Docker) vLLM já existe nesta stack e vai ser recriado
#   ./scripts/preflight.sh treino     # confere as GPUs, CPUs e disco do treino
#   ./scripts/preflight.sh tudo       # vLLM + treino
#
# Sai com código 1 se houver qualquer condição bloqueante; avisos não bloqueiam.
# Só executa comandos de leitura: nvidia-smi --query, docker ps, docker top,
# docker inspect, docker image inspect, docker info, df, stat, findmnt, ss e leituras de /sys.
# Única escrita (modo nativo, vllm/treino): compila uma biblioteca de teste com o
# compilador C do Triton num diretório temporário em ASSISTANT_DATA_DIR/tmp,
# apagado em seguida (nada no disco do sistema).
# Normalmente é chamado por scripts/subir.sh e training/run_train.sh (Docker) ou por
# nativo/subir_vllm.sh e nativo/treinar.sh (nativo).
set -euo pipefail

# shellcheck source=lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

ALVO="${1:-vllm}"
RECRIAR=0
case "$ALVO" in
  vllm|treino|tudo) ;;
  recriar) RECRIAR=1; ALVO=vllm ;;
  -h|--help) sed -n '2,23p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) abortar "Alvo desconhecido '${ALVO}'. Use: vllm, recriar, treino ou tudo." ;;
esac
FAZ_VLLM=0; FAZ_TREINO=0
[[ "$ALVO" == "vllm" || "$ALVO" == "tudo" ]] && FAZ_VLLM=1
[[ "$ALVO" == "treino" || "$ALVO" == "tudo" ]] && FAZ_TREINO=1

FALHAS=0
reprovar() { falha "$*"; FALHAS=$((FALHAS + 1)); }
# Raiz do /sys (só para testes automatizados do script; nunca altere em produção).
SYS="${PREFLIGHT_SYS_RAIZ:-/sys}"

# ---------------------------------------------------------------------------
# 1. Ferramentas e .env
# ---------------------------------------------------------------------------
exigir_comando nvidia-smi "O preflight precisa rodar no servidor GPU."
exigir_comando python3 "Python 3 do host (só biblioteca padrão)."
carregar_env
MODO="$(modo_execucao)"
if [[ "$MODO" == "nativo" && "$RECRIAR" == "1" ]]; then
  # No modo nativo, subir_vllm.sh --recriar para o vLLM atual ANTES do preflight.
  RECRIAR=0
  info "Modo nativo: 'recriar' é tratado como 'vllm' (subir_vllm.sh --recriar para o processo antes)."
fi
echo "== Preflight AccessOS Assistant (modo: ${MODO}, alvo: ${ALVO}$( ((RECRIAR)) && echo ', recriação')) =="
ok "Arquivo(s) de ambiente lido(s) sem executar código: ${ENV_FILES:-${DEPLOY_DIR}/.env}"
# DOCKER_OK=1 quando o Docker responde. Obrigatório no modo docker; no nativo só
# serve para conferir containers de outras stacks que possam usar as GPUs.
DOCKER_OK=0
if [[ "$MODO" == "docker" ]]; then
  exigir_comando docker
  docker compose version >/dev/null 2>&1 || abortar "Plugin 'docker compose' indisponível."
  DOCKER_OK=1
elif command -v docker >/dev/null 2>&1 && timeout 20 docker info >/dev/null 2>&1; then
  DOCKER_OK=1
else
  aviso "Docker indisponível para este usuário: o preflight não consegue conferir containers de outras stacks que usem as GPUs. Confira à mão: docker ps."
fi

FORMATO_UUID='^GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
e_placeholder "${GPU_PROIBIDA_UUID:-}" && abortar "GPU_PROIBIDA_UUID não está preenchido no .env (UUID da GPU 0, primeira linha de nvidia-smi -L)."
# PROTEGE=0 só com GPU_PROIBIDA_UUID=nenhuma, aceito apenas em host com uma única GPU (conferido na seção 2).
PROTEGE=1
if [[ "$GPU_PROIBIDA_UUID" == "nenhuma" ]]; then
  PROTEGE=0
else
  [[ "$GPU_PROIBIDA_UUID" =~ $FORMATO_UUID ]] || abortar "GPU_PROIBIDA_UUID='${GPU_PROIBIDA_UUID}' não tem formato de UUID (ou 'nenhuma', só em máquina com uma única GPU)."
fi

UUIDS_ALVO=()
NOMES_ALVO=()
if (( FAZ_VLLM )); then
  e_placeholder "${VLLM_GPU_UUID:-}" && abortar "VLLM_GPU_UUID não está preenchido no .env."
  UUIDS_ALVO+=("$VLLM_GPU_UUID"); NOMES_ALVO+=("VLLM_GPU_UUID")
fi
if (( FAZ_TREINO )); then
  e_placeholder "${TRAIN_GPU_UUID:-}" && abortar "TRAIN_GPU_UUID não está preenchido no .env."
  UUIDS_ALVO+=("$TRAIN_GPU_UUID"); NOMES_ALVO+=("TRAIN_GPU_UUID")
  if [[ -n "${TRAIN_GPU_UUID_2:-}" ]] && ! e_placeholder "${TRAIN_GPU_UUID_2}"; then
    UUIDS_ALVO+=("$TRAIN_GPU_UUID_2"); NOMES_ALVO+=("TRAIN_GPU_UUID_2")
  fi
fi

# Formato, repetição entre papéis e GPU proibida (antes de qualquer outra consulta).
declare -A vistos=()
for i in "${!UUIDS_ALVO[@]}"; do
  u="${UUIDS_ALVO[$i]}"
  [[ "$u" =~ $FORMATO_UUID ]] || reprovar "${NOMES_ALVO[$i]}='${u}' não tem formato de UUID (GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx)."
  if (( PROTEGE )) && [[ "${u,,}" == "${GPU_PROIBIDA_UUID,,}" ]]; then
    reprovar "${NOMES_ALVO[$i]} é a GPU_PROIBIDA_UUID (GPU 0, FindFace). PROIBIDO."
  fi
  if [[ -n "${vistos[$u]:-}" ]]; then
    reprovar "${NOMES_ALVO[$i]} repete o UUID de ${vistos[$u]}. Cada papel precisa de uma GPU própria."
  fi
  vistos[$u]="${NOMES_ALVO[$i]}"
done
if [[ "$ALVO" == "treino" ]] && ! e_placeholder "${VLLM_GPU_UUID:-}"; then
  for u in "${UUIDS_ALVO[@]}"; do
    [[ "$u" == "$VLLM_GPU_UUID" ]] && reprovar "GPU de treino ${u} é a mesma do vLLM (VLLM_GPU_UUID)."
  done
fi

# ---------------------------------------------------------------------------
# 2. GPUs: existência, GPU 0 proibida, sem processos, memória livre
# ---------------------------------------------------------------------------
LIMITE_MIB="${PREFLIGHT_MAX_GPU_MEM_MIB:-500}"
GPUS_CSV="$(nvidia-smi --query-gpu=index,uuid,name,memory.used,memory.total,pci.bus_id --format=csv,noheader,nounits)" \
  || abortar "nvidia-smi --query-gpu falhou; não é seguro continuar."
# Saída vazia com código 0 = nenhum processo. Código diferente de 0 = falha (fecha).
APPS_CSV="$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits)" \
  || abortar "nvidia-smi --query-compute-apps falhou; sem a lista de processos não é seguro continuar."

UUID_GPU0="$(awk -F', *' '$1 == "0" {print $2}' <<< "$GPUS_CSV")"
[[ -n "$UUID_GPU0" ]] || abortar "Não foi possível identificar a GPU de índice 0 em nvidia-smi."
QTD_GPUS="$(grep -c . <<< "$GPUS_CSV" || true)"
if (( PROTEGE )); then
  if [[ "${UUID_GPU0,,}" != "${GPU_PROIBIDA_UUID,,}" ]]; then
    reprovar "GPU_PROIBIDA_UUID (${GPU_PROIBIDA_UUID}) não é o UUID da GPU de índice 0 (${UUID_GPU0}). Corrija o .env: a proteção da GPU 0 depende dele."
  fi
  PROCS_GPU0="$(awk -F', *' -v u="$UUID_GPU0" '$1 == u' <<< "$APPS_CSV" | grep -c . || true)"
  MEM_GPU0="$(awk -F', *' '$1 == "0" {print $4}' <<< "$GPUS_CSV")"
  info "GPU 0 (FindFace, proibida): ${UUID_GPU0} | processos=${PROCS_GPU0} | memória usada=${MEM_GPU0} MiB (guarde para comparar depois da subida)."
elif (( QTD_GPUS != 1 )); then
  reprovar "GPU_PROIBIDA_UUID=nenhuma só é aceito em máquina dedicada com UMA GPU; este host tem ${QTD_GPUS}. Preencha com o UUID da GPU 0."
else
  info "Máquina dedicada com uma única GPU (GPU_PROIBIDA_UUID=nenhuma)."
fi

# Na recriação, o vLLM desta stack ainda está na GPU: os processos dele são aceitos.
PIDS_PROPRIOS=""
CONTAINER_PROPRIO=0
if (( RECRIAR && DOCKER_OK )) && [[ -n "$(docker ps -a -q --filter "name=^${VLLM_CONTAINER}$")" ]]; then
  proj="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$VLLM_CONTAINER" 2>/dev/null || true)"
  if [[ "$proj" == "$COMPOSE_PROJECT" ]]; then
    CONTAINER_PROPRIO=1
    if [[ "$(docker inspect -f '{{.State.Running}}' "$VLLM_CONTAINER" 2>/dev/null || echo false)" == "true" ]]; then
      PIDS_PROPRIOS="$(docker top "$VLLM_CONTAINER" -eo pid 2>/dev/null | tail -n +2 | tr -d ' ' | grep -E '^[0-9]+$' || true)"
    fi
  fi
fi
eh_proprio() { [[ -n "$PIDS_PROPRIOS" ]] && grep -qx -- "$1" <<< "$PIDS_PROPRIOS"; }

for i in "${!UUIDS_ALVO[@]}"; do
  u="${UUIDS_ALVO[$i]}"; nome="${NOMES_ALVO[$i]}"
  linha="$(awk -F', *' -v u="$u" '$2 == u' <<< "$GPUS_CSV")"
  if [[ -z "$linha" ]]; then
    reprovar "${nome}=${u} não existe neste host (confira com nvidia-smi -L)."
    continue
  fi
  idx="$(awk -F', *' '{print $1}' <<< "$linha")"
  gpu_nome="$(awk -F', *' '{print $3}' <<< "$linha")"
  usada="$(awk -F', *' '{print $4}' <<< "$linha")"
  total="$(awk -F', *' '{print $5}' <<< "$linha")"

  if (( PROTEGE )) && [[ "$idx" == "0" || "$u" == "$UUID_GPU0" ]]; then
    reprovar "${nome} aponta para a GPU de índice 0 (FindFace). PROIBIDO. Escolha a GPU 1, 2, 3 ou 4."
    continue
  fi

  procs_alheios=""; mem_propria=0
  while IFS= read -r p; do
    [[ -z "$p" ]] && continue
    pid="$(awk -F', *' '{print $2}' <<< "$p")"
    if [[ "$nome" == "VLLM_GPU_UUID" ]] && eh_proprio "$pid"; then
      m="$(awk -F', *' '{print $4}' <<< "$p")"; [[ "$m" =~ ^[0-9]+$ ]] && mem_propria=$((mem_propria + m))
    else
      procs_alheios+="$(awk -F', *' '{print "pid=" $2 " " $3 " (" $4 " MiB)"}' <<< "$p")"$'\n'
    fi
  done < <(awk -F', *' -v u="$u" '$1 == u' <<< "$APPS_CSV")
  if [[ -n "$procs_alheios" ]]; then
    reprovar "${nome} (GPU ${idx}) tem processos de computação que não são deste assistente:"
    sed '/^$/d; s/^/        /' <<< "$procs_alheios" >&2
  fi
  (( mem_propria > 0 )) && info "${nome} (GPU ${idx}): ${mem_propria} MiB são do vLLM desta stack, que será recriado."

  if [[ "$usada" =~ ^[0-9]+$ ]] && (( usada - mem_propria >= LIMITE_MIB )); then
    reprovar "${nome} (GPU ${idx}) está com $((usada - mem_propria)) MiB em uso por outros (limite ${LIMITE_MIB} MiB)."
  elif [[ -z "$procs_alheios" ]]; then
    ok "${nome}: GPU ${idx} ${gpu_nome}, ${usada}/${total} MiB usados, nenhum processo de terceiros."
  fi
done

# ---------------------------------------------------------------------------
# 3. Nenhum outro container (rodando ou que volta sozinho) enxerga as GPUs escolhidas
# ---------------------------------------------------------------------------
# Considera índice ("2"), UUID, "all", Count=-1, Count=N (primeiras N GPUs) e o
# runtime nvidia legado: imagem CUDA sem NVIDIA_VISIBLE_DEVICES recebe todas.
RUNTIME_PADRAO="?"
IDS_TODOS=""
if (( DOCKER_OK )); then
  RUNTIME_PADRAO="$(docker info -f '{{.DefaultRuntime}}' 2>/dev/null || echo '?')"
  IDS_TODOS="$(docker ps -a -q --no-trunc)" || abortar "docker ps falhou."
fi
if [[ -n "$IDS_TODOS" ]]; then
  # shellcheck disable=SC2086
  INSPECT_JSON="$(docker inspect $IDS_TODOS)" || abortar "docker inspect falhou."
  RELATORIO="$(python3 -I -c '
import json, sys
mapa_csv, runtime_padrao, proj, alvos = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
indice = {}
for linha in mapa_csv.splitlines():
    partes = [p.strip() for p in linha.split(",")]
    if len(partes) >= 2 and partes[0].isdigit():
        indice[partes[0]] = partes[1].lower()
todas = set(indice.values())
alvos = {a.lower() for a in alvos}

def normalizar(valor):
    v = valor.strip().lower()
    if not v or v in ("void", "none"):
        return set()
    if v == "all":
        return set(todas)
    if v.isdigit():
        return {indice.get(v, "indice-desconhecido-" + v)}
    if v.startswith("gpu-") or v.startswith("mig-"):
        return {v}
    return {"desconhecido-" + v}

qtd_all = 0
for c in json.load(sys.stdin):
    nome = c["Name"].lstrip("/")
    cfg = c.get("Config") or {}
    host = c.get("HostConfig") or {}
    if (cfg.get("Labels") or {}).get("com.docker.compose.project") == proj:
        continue
    estado = (c.get("State") or {})
    rodando = bool(estado.get("Running"))
    politica = ((host.get("RestartPolicy") or {}).get("Name") or "no")
    volta_sozinho = politica in ("always", "unless-stopped")
    if not rodando and not volta_sozinho:
        continue
    env = dict(e.split("=", 1) for e in cfg.get("Env") or [] if "=" in e)
    vistas = set()
    for req in host.get("DeviceRequests") or []:
        caps = [x for grupo in (req.get("Capabilities") or []) for x in grupo]
        if req.get("Driver") not in (None, "", "nvidia") and "gpu" not in caps:
            continue
        if req.get("Count") == -1:
            vistas |= todas
        elif (req.get("Count") or 0) > 0 and not req.get("DeviceIDs"):
            vistas |= {indice[str(i)] for i in range(int(req["Count"])) if str(i) in indice}
        for d in req.get("DeviceIDs") or []:
            vistas |= normalizar(d)
    runtime = host.get("Runtime") or runtime_padrao
    if "NVIDIA_VISIBLE_DEVICES" in env:
        for parte in env["NVIDIA_VISIBLE_DEVICES"].split(","):
            vistas |= normalizar(parte)
    elif runtime == "nvidia" and ("CUDA_VERSION" in env or "NVIDIA_REQUIRE_CUDA" in env):
        vistas |= todas
    situacao = "rodando" if rodando else "parado, volta sozinho (restart=" + politica + ")"
    desconhecidas = sorted(x for x in vistas if x.startswith("indice-desconhecido") or x.startswith("desconhecido-"))
    if vistas >= todas and todas:
        if rodando:
            qtd_all += 1
        else:
            print("AVISO " + nome + " [" + situacao + "] vai enxergar TODAS as GPUs quando voltar")
    elif vistas & alvos:
        print("CONFLITO " + nome + " [" + situacao + "] usa " + ",".join(sorted(vistas & alvos)))
    elif desconhecidas:
        print("AVISO " + nome + " [" + situacao + "] tem GPU não identificada: " + ",".join(desconhecidas))
print("ALL %d" % qtd_all)
' "$GPUS_CSV" "$RUNTIME_PADRAO" "$COMPOSE_PROJECT" "${UUIDS_ALVO[@]}" <<< "$INSPECT_JSON")" \
    || abortar "Falha ao analisar docker inspect."
  while IFS= read -r l; do
    case "$l" in
      CONFLITO*) reprovar "Container de outra stack com acesso a uma GPU escolhida: ${l#CONFLITO }" ;;
      AVISO*) aviso "${l#AVISO }" ;;
      ALL*)
        n="${l#ALL }"
        if (( n > 0 )); then
          aviso "${n} container(es) de outras stacks rodando enxergam TODAS as GPUs (NVIDIA_VISIBLE_DEVICES=all ou imagem CUDA no runtime nvidia). Hoje não têm processo nas GPUs escolhidas (conferido na seção 2), mas o preflight não garante o futuro. Acompanhe nvidia-smi depois da subida."
        else
          ok "Nenhum container de outra stack (rodando ou com restart automático) fixado nas GPUs escolhidas."
        fi
        ;;
    esac
  done <<< "$RELATORIO"
fi

# ---------------------------------------------------------------------------
# 4. Específico do vLLM: stack, imagem e porta
# ---------------------------------------------------------------------------
# Consumo previsto de disco, por caminho (somado depois por sistema de arquivos).
CONSUMO_CAMINHOS=(); CONSUMO_GB=(); CONSUMO_ROTULOS=()
prever() { CONSUMO_CAMINHOS+=("$1"); CONSUMO_GB+=("$2"); CONSUMO_ROTULOS+=("$3"); }
RAIZ_DOCKER=""
if [[ "$MODO" == "docker" ]]; then
  RAIZ_DOCKER="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || true)"
  [[ -n "$RAIZ_DOCKER" ]] || reprovar "Não foi possível obter o DockerRootDir (docker info)."
fi
# Modo nativo: venvs em ASSISTANT_DATA_DIR/venvs (previsão só se ainda não instalados).
prever_venv() {  # $1 = nome do venv, $2 = executável que prova a instalação, $3 = GB
  local venv="${ASSISTANT_DATA_DIR}/venvs/$1"
  if [[ -x "${venv}/bin/$2" ]]; then
    ok "${1} instalado em ${venv}."
  else
    info "${1} ainda não instalado: ~$3 GB previstos em ${ASSISTANT_DATA_DIR} (deploy/nativo/instalar.sh)."
    prever "$ASSISTANT_DATA_DIR" "$3" "${1}"
  fi
}
prever_imagem() {  # $1 = variável, $2 = GB estimados
  local img="${!1:-}"
  if [[ -z "$img" ]]; then
    reprovar "$1 vazio no .env."
  elif [[ "$img" != *"@sha256:"* && ! "$img" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    reprovar "$1 sem digest (@sha256:...). Fixe o digest."
  elif docker image inspect "$img" >/dev/null 2>&1; then
    ok "Imagem já presente localmente: ${img%%@*}."
  else
    info "Imagem ${img%%@*} ainda não baixada: ~$2 GB previstos no disco do Docker."
    prever "${RAIZ_DOCKER:-/}" "$2" "pull de ${img%%@*}"
  fi
}

if (( FAZ_VLLM )); then
  PORTA="${VLLM_HOST_PORT:-8000}"

  if [[ "$MODO" == "nativo" ]]; then
    if ! e_placeholder "${ASSISTANT_DATA_DIR:-}" && vllm_nativo_vivo; then
      reprovar "Já existe um vLLM nativo rodando (PID $(cat "$(vllm_pid_nativo_arquivo)")). Para recriar: deploy/nativo/subir_vllm.sh --recriar"
    else
      ok "Nenhum vLLM nativo em execução."
    fi
    if (( DOCKER_OK )) && [[ -n "$(docker ps -q --filter "name=^${VLLM_CONTAINER}$")" ]]; then
      reprovar "O container ${VLLM_CONTAINER} (modo Docker) está rodando. Não rode os dois modos ao mesmo tempo: docker compose -p ${COMPOSE_PROJECT} down"
    fi
  elif [[ -n "$(docker ps -a -q --filter "name=^${VLLM_CONTAINER}$")" ]]; then
    estado="$(docker inspect -f '{{.State.Status}}' "$VLLM_CONTAINER" 2>/dev/null || echo desconhecido)"
    if (( RECRIAR && CONTAINER_PROPRIO )); then
      ok "Container ${VLLM_CONTAINER} (estado: ${estado}) é desta stack e será recriado."
    elif (( RECRIAR )); then
      reprovar "Existe um container ${VLLM_CONTAINER} que NÃO é do projeto ${COMPOSE_PROJECT}. Não mexa nele; investigue."
    else
      reprovar "Container ${VLLM_CONTAINER} já existe (estado: ${estado}). Para recriar com o .env revalidado: ./scripts/subir.sh --recriar"
    fi
  else
    ok "Nenhum container ${VLLM_CONTAINER} existente."
  fi

  outros_vllm=""; porta_docker=""
  if (( DOCKER_OK )); then
    outros_vllm="$(docker ps --format '{{.Names}} {{.Image}}' | awk '$2 ~ /^vllm\/vllm-openai/ {print $1}' | grep -v "^${VLLM_CONTAINER}$" || true)"
    if [[ -n "$outros_vllm" ]]; then
      reprovar "Já existe(m) container(es) rodando a imagem vllm/vllm-openai fora desta stack: $(tr '\n' ' ' <<< "$outros_vllm")"
    else
      ok "Imagem vllm/vllm-openai não está em uso por outro container."
    fi
    porta_docker="$(docker ps --format '{{.Names}} {{.Ports}}' | grep -E "(:|\])${PORTA}->" || true)"
  fi
  if (( RECRIAR && CONTAINER_PROPRIO )); then
    porta_docker="$(grep -v "^${VLLM_CONTAINER} " <<< "$porta_docker" || true)"
  fi
  porta_host=""
  if [[ -z "$porta_docker" ]] && command -v ss >/dev/null 2>&1 && ! (( RECRIAR && CONTAINER_PROPRIO )); then
    porta_host="$(ss -H -ltn "sport = :${PORTA}" 2>/dev/null || true)"
  fi
  if [[ -n "$porta_docker" || -n "$porta_host" ]]; then
    reprovar "Porta ${PORTA} já está em uso no host:"
    [[ -n "$porta_docker" ]] && sed 's/^/        /' <<< "$porta_docker" >&2
    [[ -n "$porta_host" ]] && sed 's/^/        /' <<< "$porta_host" >&2
  else
    ok "Porta ${PORTA} livre (ou ocupada só pelo vLLM desta stack, que será recriado)."
  fi

  if [[ "$MODO" == "docker" ]]; then
    prever_imagem VLLM_IMAGE "${PREFLIGHT_GB_IMAGEM_VLLM:-20}"
  elif ! e_placeholder "${ASSISTANT_DATA_DIR:-}"; then
    prever_venv venv-vllm vllm "${PREFLIGHT_GB_VENV_VLLM:-15}"
    py_vllm="${ASSISTANT_DATA_DIR}/venvs/venv-vllm/bin/python"
    # Sem os kernels pré-compilados (flashinfer-cubin), o vLLM só usa o FlashInfer
    # se achar nvcc e ninja; senão desliga o sampler do FlashInfer em silêncio e o
    # modo nativo passa a se comportar diferente do container.
    if [[ -x "$py_vllm" ]] && ! "$py_vllm" -I -c 'import importlib.util as u, sys; sys.exit(0 if u.find_spec("flashinfer_cubin") else 1)' 2>/dev/null; then
      aviso "Kernels pré-compilados do FlashInfer (flashinfer-cubin) ausentes no venv-vllm: o vLLM pode desligar o FlashInfer (sampler) e divergir do modo Docker. Rode: deploy/nativo/instalar.sh vllm"
    fi
  fi
  # VLLM_EXTRA_ARGS não pode mudar host/porta (mesma regra de vllm/argumentos.sh).
  if ! ( source "${DEPLOY_DIR}/vllm/argumentos.sh" && montar_args_vllm /modelo 127.0.0.1 "$PORTA" /adaptadores ) >/dev/null; then
    reprovar "VLLM_EXTRA_ARGS='${VLLM_EXTRA_ARGS:-}' tenta mudar --host/--port/--uds/--config (fixados pelos scripts)."
  fi

  if ! e_placeholder "${ASSISTANT_DATA_DIR:-}"; then
    modelo_dir="${ASSISTANT_DATA_DIR}/models/${BASE_MODEL_DIRNAME:-Qwen3.5-9B}"
    if [[ -f "${modelo_dir}/config.json" ]]; then
      rev_local="$(cat "${modelo_dir}/.accessos-revision" 2>/dev/null || echo '?')"
      if [[ "$rev_local" == "${BASE_MODEL_REVISION:-}" ]]; then
        ok "Modelo base presente em ${modelo_dir} (revisão ${rev_local})."
      else
        reprovar "Modelo em ${modelo_dir} tem revisão '${rev_local}', diferente de BASE_MODEL_REVISION='${BASE_MODEL_REVISION:-}'."
      fi
    else
      aviso "Modelo base ainda não baixado em ${modelo_dir} (rode scripts/download_model.sh)."
      prever "$ASSISTANT_DATA_DIR" "${PREFLIGHT_GB_MODELO:-20}" "modelo base BF16"
    fi
    prever "$ASSISTANT_DATA_DIR" 5 "caches do vLLM, torch.compile, Triton e Hugging Face"
    if [[ "$MODO" == "nativo" ]]; then
      if [[ ! -f "${ASSISTANT_DATA_DIR}/.accessos-assistant" ]]; then
        reprovar "${ASSISTANT_DATA_DIR} não foi preparado (falta o marcador .accessos-assistant). Rode deploy/nativo/instalar.sh."
      fi
      prever "$ASSISTANT_DATA_DIR" 1 "logs rotacionados do vLLM (${NATIVO_LOG_ARQUIVOS:-5} x ${NATIVO_LOG_MAX:-100m})"
    else
      if [[ ! -f "${ASSISTANT_DATA_DIR}/.accessos-assistant" ]]; then
        reprovar "${ASSISTANT_DATA_DIR} não foi preparado por scripts/preparar_dados.sh (falta o marcador .accessos-assistant)."
      fi
      for d in models cache/huggingface cache/vllm; do
        [[ -d "${ASSISTANT_DATA_DIR}/${d}" ]] || reprovar "Diretório ${ASSISTANT_DATA_DIR}/${d} não existe (o Docker o criaria como root). Rode scripts/preparar_dados.sh."
      done
    fi
  fi
  [[ "$MODO" == "docker" ]] && prever "${RAIZ_DOCKER:-/}" 1 "logs do container (5 x 50 MB) e camada gravável"

  adapters="${ADAPTERS_DIR:-./adapters}"
  [[ "$adapters" = /* ]] || adapters="${DEPLOY_DIR}/${adapters#./}"
  if [[ -f "${adapters}/${LORA_ADAPTER_VERSION:-v1}/adapter_config.json" ]]; then
    ok "Adaptador LoRA encontrado: ${adapters}/${LORA_ADAPTER_VERSION:-v1} (será servido como ${LORA_NAME:-accessos-lora-v1})."
  else
    info "Sem adaptador em ${adapters}/${LORA_ADAPTER_VERSION:-v1}: o serviço sobe só com o modelo base."
  fi
fi

if (( FAZ_TREINO )); then
  if [[ "$MODO" == "docker" ]]; then
    case "${TREINO_BACKEND:-unsloth}" in
      trl) prever_imagem TRL_IMAGE "${PREFLIGHT_GB_IMAGEM_TRL:-15}" ;;
      *)   prever_imagem UNSLOTH_IMAGE "${PREFLIGHT_GB_IMAGEM_UNSLOTH:-20}" ;;
    esac
    SAIDA_TREINO="${TRAIN_OUTPUT_DIR:-${REPO_DIR}/training/output}"
  else
    e_placeholder "${ASSISTANT_DATA_DIR:-}" || prever_venv venv-treino python "${PREFLIGHT_GB_VENV_TREINO:-12}"
    SAIDA_TREINO="${TRAIN_OUTPUT_DIR:-${ASSISTANT_DATA_DIR:-/nao-definido}/treino/output}"
    if vllm_nativo_vivo 2>/dev/null; then
      info "vLLM nativo em execução (outra GPU): ok para treinar em paralelo."
    fi
  fi
  prever "$SAIDA_TREINO" "${PREFLIGHT_GB_SAIDA_TREINO:-10}" "checkpoints, logs e cache de compilação do treino (${SAIDA_TREINO})"
  if ! e_placeholder "${ASSISTANT_DATA_DIR:-}" && [[ ! -f "${ASSISTANT_DATA_DIR}/models/${BASE_MODEL_DIRNAME:-Qwen3.5-9B}/config.json" ]]; then
    reprovar "Modelo base ausente em ${ASSISTANT_DATA_DIR}/models/${BASE_MODEL_DIRNAME:-Qwen3.5-9B} (rode scripts/download_model.sh)."
  fi
fi

# ---------------------------------------------------------------------------
# 5. Disco: o que sobra para a produção depois de tudo o que ainda vamos gravar
# ---------------------------------------------------------------------------
if [[ "$MODO" == "docker" ]]; then
  RESERVA_GB="${PREFLIGHT_RESERVA_PRODUCAO_GB:-40}"
  [[ "$RESERVA_GB" =~ ^[0-9]+$ ]] || abortar "PREFLIGHT_RESERVA_PRODUCAO_GB inválido: ${RESERVA_GB}"
  ROTULO_RESERVA="reserva da produção"
else
  RESERVA_GB="${PREFLIGHT_RESERVA_DADOS_GB:-20}"
  [[ "$RESERVA_GB" =~ ^[0-9]+$ ]] || abortar "PREFLIGHT_RESERVA_DADOS_GB inválido: ${RESERVA_GB}"
  ROTULO_RESERVA="reserva do disco de dados"
fi
existente_mais_proximo() {
  local p="$1"
  while [[ ! -e "$p" && "$p" != "/" ]]; do p="$(dirname "$p")"; done
  printf '%s' "$p"
}
DEV_RAIZ="$(stat -L -c %d / 2>/dev/null || echo '?')"
# Verdadeiro se o caminho está no mesmo sistema de arquivos de / (st_dev e findmnt).
no_fs_da_raiz() {
  local c mnt
  c="$(existente_mais_proximo "$1")"
  [[ "$(stat -L -c %d "$c" 2>/dev/null || echo '?')" == "$DEV_RAIZ" ]] && return 0
  if command -v findmnt >/dev/null 2>&1; then
    mnt="$(findmnt -n -o TARGET --target "$c" 2>/dev/null | head -1)"
    [[ -z "$mnt" || "$mnt" == "/" ]] && return 0
  fi
  return 1
}
if e_placeholder "${ASSISTANT_DATA_DIR:-}"; then
  reprovar "ASSISTANT_DATA_DIR não está preenchido no .env."
elif [[ "$MODO" == "nativo" ]]; then
  for par in "ASSISTANT_DATA_DIR=${ASSISTANT_DATA_DIR}" "repositório=${REPO_DIR}" ${SAIDA_TREINO:+"TRAIN_OUTPUT_DIR=${SAIDA_TREINO}"}; do
    if no_fs_da_raiz "${par#*=}"; then
      reprovar "${par%%=*} (${par#*=}) está no MESMO sistema de arquivos de / ($(findmnt -n -o SOURCE --target "$(existente_mais_proximo "${par#*=}")" 2>/dev/null || echo '?')). No modo nativo tudo do assistente fica no disco de dados (ex.: /srv/dados)."
    else
      ok "${par%%=*} fora do disco do sistema: $(findmnt -n -o SOURCE,TARGET --target "$(existente_mais_proximo "${par#*=}")" 2>/dev/null | head -1 | tr -s ' ')."
    fi
  done
  ALERTA_RAIZ="${PREFLIGHT_ALERTA_RAIZ_GB:-15}"
  livre_raiz="$(df -P -B1G / 2>/dev/null | awk 'NR == 2 {print $4}')"
  if [[ "$livre_raiz" =~ ^[0-9]+$ ]] && (( livre_raiz < ALERTA_RAIZ )); then
    aviso "Disco do sistema (/) com ${livre_raiz} GB livres, abaixo do alerta (${ALERTA_RAIZ} GB). O assistente nativo não grava lá; avise quem cuida da produção (log crescendo)."
  else
    ok "Disco do sistema (/): ${livre_raiz:-?} GB livres (alerta abaixo de ${ALERTA_RAIZ} GB; o assistente nativo não grava lá)."
  fi
fi
declare -A FS_PREVISTO=() FS_CAMINHO=() FS_ITENS=()
for i in "${!CONSUMO_CAMINHOS[@]}"; do
  c="$(existente_mais_proximo "${CONSUMO_CAMINHOS[$i]}")"
  dev="$(stat -c %d "$c" 2>/dev/null || echo "?$c")"
  FS_PREVISTO[$dev]=$(( ${FS_PREVISTO[$dev]:-0} + CONSUMO_GB[i] ))
  FS_CAMINHO[$dev]="${FS_CAMINHO[$dev]:-$c}"
  FS_ITENS[$dev]+="${CONSUMO_ROTULOS[$i]} ~${CONSUMO_GB[$i]} GB; "
done
for dev in "${!FS_PREVISTO[@]}"; do
  c="${FS_CAMINHO[$dev]}"
  livre="$(df -P -B1G "$c" 2>/dev/null | awk 'NR == 2 {print $4}')"
  if [[ ! "$livre" =~ ^[0-9]+$ ]]; then
    reprovar "Não foi possível medir o disco livre em ${c}."
    continue
  fi
  previsto="${FS_PREVISTO[$dev]}"
  sobra=$(( livre - previsto ))
  if (( sobra < RESERVA_GB )); then
    reprovar "Disco de ${c}: ${livre} GB livres - ${previsto} GB previstos = ${sobra} GB, abaixo da ${ROTULO_RESERVA} (${RESERVA_GB} GB). Previsto: ${FS_ITENS[$dev]}"
  else
    ok "Disco de ${c}: ${livre} GB livres, ${previsto} GB previstos, sobram ${sobra} GB (${ROTULO_RESERVA}: ${RESERVA_GB} GB)."
  fi
done

# ---------------------------------------------------------------------------
# 6. CPU / NUMA (bloqueante quando o host tem mais de um nó)
# ---------------------------------------------------------------------------
numa_da_gpu() {  # UUID -> nó NUMA (ou -1)
  local bdf dom resto
  bdf="$(awk -F', *' -v u="$1" '$2 == u {print $6}' <<< "$GPUS_CSV")"
  [[ "$bdf" =~ ^([0-9A-Fa-f]+):(.+)$ ]] || { echo -1; return; }
  dom="${BASH_REMATCH[1]}"; resto="${BASH_REMATCH[2]}"
  dom="$(printf '%04x' "$((16#${dom}))")"
  cat "${SYS}/bus/pci/devices/${dom}:${resto,,}/numa_node" 2>/dev/null || echo -1
}
cpulist_do_no() { cat "${SYS}/devices/system/node/node$1/cpulist" 2>/dev/null || true; }
# python3: "subconjunto A B" / "intersecao A B" para cpulists (ex.: 16-31,48-63).
cpus() {
  python3 -I -c '
import sys
def conj(s):
    r = set()
    for p in s.replace(" ", "").split(","):
        if not p:
            continue
        a, _, b = p.partition("-")
        r |= set(range(int(a), int(b or a) + 1))
    return r
op, a, b = sys.argv[1], conj(sys.argv[2]), conj(sys.argv[3])
if op == "subconjunto":
    print("sim" if a and a <= b else "nao")
else:
    print(",".join(str(x) for x in sorted(a & b)))
' "$@" 2>/dev/null || echo "erro"
}
conferir_cpuset() {  # $1 = nome da variável, $2.. = UUIDs das GPUs daquele papel
  local var="$1"; shift
  local cs="${!var:-}" u no no0 cpus_no cpus_no0 inter antes="$FALHAS"
  if e_placeholder "$cs" || [[ ! "$cs" =~ ^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$ ]]; then
    reprovar "${var}='${cs}' não é uma lista de CPUs válida (ex.: 16-31,48-63)."
    return
  fi
  if [[ ! -d "${SYS}/devices/system/node/node1" ]]; then
    info "Host com um único nó NUMA: ${var}=${cs} (confira com lscpu)."
    return
  fi
  no0=""; cpus_no0=""
  if (( PROTEGE )); then
    no0="$(numa_da_gpu "$UUID_GPU0")"
    cpus_no0="$( [[ "$no0" =~ ^[0-9]+$ ]] && cpulist_do_no "$no0" || true)"
  fi
  for u in "$@"; do
    no="$(numa_da_gpu "$u")"
    if [[ ! "$no" =~ ^[0-9]+$ ]]; then
      reprovar "Não foi possível descobrir o nó NUMA da GPU ${u} (pci.bus_id/numa_node). Não é seguro fixar CPUs às cegas."
      continue
    fi
    cpus_no="$(cpulist_do_no "$no")"
    if [[ "$(cpus subconjunto "$cs" "$cpus_no")" != "sim" ]]; then
      reprovar "${var}=${cs} não está contido nas CPUs do nó NUMA${no} (${cpus_no}), que é o nó da GPU ${u}."
    fi
    if (( ! PROTEGE )); then
      :
    elif [[ -n "$cpus_no0" ]]; then
      inter="$(cpus intersecao "$cs" "$cpus_no0")"
      if [[ -n "$inter" ]]; then
        reprovar "${var}=${cs} usa CPUs do nó NUMA${no0}, o nó da GPU 0 (FindFace): ${inter}."
      fi
    else
      reprovar "Não foi possível descobrir o nó NUMA da GPU 0; sem ele não dá para provar que ${var} não disputa CPU com o FindFace."
    fi
    if [[ "$var" == "TRAIN_CPUSET" && "${TRAIN_CPUSET_MEMS:-}" != "$no" ]]; then
      reprovar "TRAIN_CPUSET_MEMS='${TRAIN_CPUSET_MEMS:-}' difere do nó NUMA da GPU de treino (${no})."
    fi
    if [[ "$var" == "VLLM_CPUSET" && "$MODO" == "nativo" && "${VLLM_CPUSET_MEMS:-$no}" != "$no" ]]; then
      reprovar "VLLM_CPUSET_MEMS='${VLLM_CPUSET_MEMS:-}' difere do nó NUMA da GPU do vLLM (${no})."
    fi
  done
  (( FALHAS == antes )) && ok "${var}=${cs} contido no nó NUMA das GPUs do papel e fora do nó da GPU 0."
  return 0
}
(( FAZ_VLLM )) && ! e_placeholder "${VLLM_GPU_UUID:-}" && conferir_cpuset VLLM_CPUSET "$VLLM_GPU_UUID"
if (( FAZ_TREINO )); then
  gpus_treino=("$TRAIN_GPU_UUID")
  if [[ -n "${TRAIN_GPU_UUID_2:-}" ]] && ! e_placeholder "${TRAIN_GPU_UUID_2}"; then gpus_treino+=("$TRAIN_GPU_UUID_2"); fi
  conferir_cpuset TRAIN_CPUSET "${gpus_treino[@]}"
fi
if [[ "$MODO" == "nativo" ]] && (( FAZ_VLLM || FAZ_TREINO )); then
  # O Triton (vLLM 0.34 com torch.compile, kernels do Gated DeltaNet, Unsloth, FLA)
  # compila o lançador CUDA na primeira execução: sem compilador C, a subida morre
  # no profiling com "Failed to find C compiler". Mesma escolha do Triton.
  if cc_triton="$(compilador_c_nativo)"; then
    if e_placeholder "${ASSISTANT_DATA_DIR:-}" || [[ ! -d "${ASSISTANT_DATA_DIR}/tmp" ]]; then
      info "Compilador C do Triton: ${cc_triton} (teste de compilação depois de deploy/nativo/instalar.sh)."
    elif testar_compilador_c "$cc_triton" "${ASSISTANT_DATA_DIR}/tmp"; then
      ok "Compilador C do Triton: ${cc_triton} (compila uma biblioteca de teste)."
    else
      reprovar "O compilador C do Triton (${cc_triton}) não compila uma biblioteca de teste (falta libc6-dev?): ${TESTE_CC_SAIDA}. Rode deploy/nativo/instalar.sh (instala o zig cc sem sudo) ou peça apt install gcc libc6-dev."
    fi
  else
    reprovar "Nenhum compilador C (CC, gcc ou clang) para o Triton. Rode deploy/nativo/instalar.sh (instala o zig cc sem sudo) ou peça apt install gcc libc6-dev."
  fi
fi
if [[ "$MODO" == "nativo" ]]; then
  if command -v numactl >/dev/null 2>&1; then
    ok "numactl disponível: CPUs e memória serão fixadas no nó NUMA."
  else
    aviso "numactl não instalado (e sem sudo não dá para instalar): as CPUs são fixadas com taskset e a memória fica por first-touch no nó das CPUs."
  fi
fi
(( DOCKER_OK )) && info "Runtime padrão do Docker: ${RUNTIME_PADRAO} (com 'nvidia', todo container sem UUID fixado pode enxergar todas as GPUs)."

echo
if (( FALHAS > 0 )); then
  abortar "Preflight REPROVADO com ${FALHAS} problema(s). Nada foi alterado. Corrija e rode de novo."
fi
ok "Preflight APROVADO para '${ALVO}' (modo ${MODO})$( ((RECRIAR)) && echo ' (recriação)'). Nada foi alterado."
