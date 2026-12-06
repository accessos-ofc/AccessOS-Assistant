#!/usr/bin/env bash
# Fine-tuning LoRA do AccessOS Assistant no MODO NATIVO (venv-treino, sem Docker).
# Mesmos comandos de training/run_train.sh, mesma lógica e mesmo training/train.py:
#
#   deploy/nativo/treinar.sh gerar [N]             # gera e valida o dataset (Python puro)
#   deploy/nativo/treinar.sh destilar [N]          # replay geral PT-BR com a BASE servida no vLLM (HTTP)
#   deploy/nativo/treinar.sh ambiente              # versões do venv-treino (sem GPU, sem rede)
#   deploy/nativo/treinar.sh tokens [nome]         # tamanhos e máscara de loss (sem GPU)
#   deploy/nativo/treinar.sh carga [nome]          # 20 passos: adaptador para o teste de carga no vLLM
#   deploy/nativo/treinar.sh smoke [nome]          # 40 passos: VRAM de pico, tokens/s, h/época
#   deploy/nativo/treinar.sh completo <nome> [--retomar] [--sem-mistura]
#   deploy/nativo/treinar.sh vigia                 # religa a vigia de um treino que ficou sem ela
#   deploy/nativo/parar_treino.sh                  # para o treino em execução
#
# Opções para carga/smoke/completo (antes do comando ou depois dos argumentos):
#   --nao-seguir           volta logo depois de conferir a GPU (o treino segue em segundo plano)
#   --violacao-conferida   sobe mesmo com uma VIOLAÇÃO registrada (run/treino.violacao),
#                          depois de investigá-la; o registro vai para logs/violacoes/
#   --mais-longos          carga/smoke só com os 512 exemplos mais longos (VRAM de pior caso)
#
# Regras (equivalentes às do container):
# - preflight "treino" antes de tudo o que usa GPU; guarda de GPU por UUID
#   (TRAIN_GPU_UUID; + TRAIN_GPU_UUID_2 com TREINO_NUM_GPUS=2 ou no backend trl/FSDP2), conferência por
#   PID depois que o processo sobe e vigia contínua iniciada logo depois do
#   lançamento (mata se aparecer na GPU 0); Ctrl+C ou queda do SSH antes de a
#   vigia estar ativa mata o treino (falha fechada);
# - CPUs e memória no nó NUMA do treino (numactl --membind TRAIN_CPUSET_MEMS, ou taskset);
# - sem rede: HF_HUB_OFFLINE=1 etc. e, se o kernel permitir sem root, um namespace
#   de rede vazio (unshare -rn; NATIVO_TREINO_SEM_REDE=auto|env); o backend trl
#   em 2 GPUs EXIGE o namespace (o rendezvous do torch escuta em 0.0.0.0);
# - em segundo plano (setsid + nohup): PID em ASSISTANT_DATA_DIR/run/treino.pid,
#   log em <saída>/<nome>/logs/console.log (rotacionado) e em ASSISTANT_DATA_DIR/logs/treino-atual.log;
# - dataset em TRAIN_DATA_DIR e saídas em TRAIN_OUTPUT_DIR (padrão: ASSISTANT_DATA_DIR/treino/...).
# Variáveis opcionais: TREINO_BACKEND=unsloth|trl (padrão unsloth), TRAIN_MEM_LIMIT (96g),
#   TREINO_NUM_GPUS=1|2 (padrão 1; 2 = Unsloth em DDP via torchrun nas GPUs TRAIN_GPU_UUID e
#   TRAIN_GPU_UUID_2, mesmo nó NUMA; o lote efetivo de config.yaml é mantido).
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"
nativo_exigir_preparado

SEGUIR=1
VIOLACAO_CONFERIDA=0
MAIS_LONGOS=0
ARGS=()
for a in "$@"; do
  case "$a" in
    --nao-seguir) SEGUIR=0 ;;
    --violacao-conferida) VIOLACAO_CONFERIDA=1 ;;
    --mais-longos) MAIS_LONGOS=1 ;;
    *) ARGS+=("$a") ;;
  esac
done
set -- "${ARGS[@]+"${ARGS[@]}"}"
CMD="${1:-}"
[[ -n "$CMD" && "$CMD" != "-h" && "$CMD" != "--help" ]] || { sed -n '2,36p' "${BASH_SOURCE[0]}"; exit 1; }
shift || true

TRAINING_DIR="${REPO_DIR}/training"
DATA_DIR="$TRAIN_DATA_DIR"
OUTPUT_DIR="$TRAIN_OUTPUT_DIR"
mkdir -p "$DATA_DIR" "$OUTPUT_DIR"
# Python para os scripts que só usam a biblioteca padrão (dataset/destilação).
PY_SIMPLES="$PY_HOST"
[[ -x "${VENV_EVAL}/bin/python" ]] && PY_SIMPLES="${VENV_EVAL}/bin/python"

# ---------------------------------------------------------------------------
# gerar / destilar: sem GPU, sem venv-treino
# ---------------------------------------------------------------------------
if [[ "$CMD" == "gerar" ]]; then
  N="${1:-4000}"
  "$PY_SIMPLES" "${TRAINING_DIR}/dataset/generate.py" --n "$N" --saida "$DATA_DIR"
  "$PY_SIMPLES" "${TRAINING_DIR}/dataset/validate.py" --max-erros 5 "${DATA_DIR}/train.jsonl" "${DATA_DIR}/valid.jsonl" > "${DATA_DIR}/validacao.json" \
    || abortar "Validação reprovou: veja ${DATA_DIR}/validacao.json"
  ok "Dataset em ${DATA_DIR} (estatísticas em stats.json, validação em validacao.json)."
  exit 0
fi
if [[ "$CMD" == "destilar" ]]; then
  # Replay geral PT-BR gerado pela BASE (sem LoRA) servida pelo vLLM (nativo ou Docker), só HTTP.
  N="${1:-2200}"
  "$PY_SIMPLES" "${TRAINING_DIR}/dataset/destilar_geral.py" --n "$N" --saida "${DATA_DIR}/geral_ptbr.jsonl" \
    --url "$(vllm_url)/v1" --modelo "${VLLM_SERVED_MODEL_NAME:-accessos-assistant}"
  exit 0
fi

ARQ_PID="${N_RUN}/treino.pid"
ARQ_STATUS="${N_RUN}/treino.status"
ARQ_INFO="${N_RUN}/treino.info"

# vigia: religa a vigia de um treino em execução que ficou sem ela (status.sh
# avisa), com as GPUs e o limite gravados no lançamento (run/treino.info).
if [[ "$CMD" == "vigia" ]]; then
  treino_nativo_vivo || abortar "Nenhum treino nativo rodando: não há o que vigiar."
  PID="$(tr -dc '0-9' < "$ARQ_PID")"
  vigia_ativa treino && { ok "A vigia do treino já está ativa."; exit 0; }
  gpus_info="$(sed -n 's/^GPUS=//p' "$ARQ_INFO" 2>/dev/null | tail -1)"
  lim_info="$(sed -n 's/^MEM_VIGIA_BYTES=//p' "$ARQ_INFO" 2>/dev/null | tail -1)"
  [[ -n "$gpus_info" ]] || abortar "${ARQ_INFO} sem GPUS: pare o treino (deploy/nativo/parar_treino.sh)."
  [[ "$lim_info" =~ ^[0-9]+$ ]] || lim_info=0
  NATIVO_VIGIA=1 iniciar_vigia treino "$PID" "$gpus_info" "$lim_info" \
    || abortar "A vigia não subiu; o treino continua sem vigia. Pare-o: deploy/nativo/parar_treino.sh"
  exit 0
fi

NOME=""
EXTRA=()
case "$CMD" in
  ambiente) ;;
  tokens) NOME="${1:-tokens-$(date +%Y%m%d-%H%M%S)}" ;;
  carga)  NOME="${1:-carga-$(date +%Y%m%d-%H%M%S)}"; EXTRA+=(--carga) ;;
  smoke)  NOME="${1:-smoke-$(date +%Y%m%d-%H%M%S)}"; EXTRA+=(--smoke) ;;
  completo)
    NOME="${1:-}"; [[ -n "$NOME" ]] || abortar "Informe o nome do experimento: treinar.sh completo accessos-lora-v1"
    for opc in "${@:2}"; do
      case "$opc" in
        --retomar) EXTRA+=(--retomar) ;;
        --sem-mistura) EXTRA+=(--sem-mistura) ;;
        *) abortar "Opção desconhecida para completo: ${opc}" ;;
      esac
    done
    if [[ " ${EXTRA[*]} " != *" --sem-mistura "* && ! -f "${DATA_DIR}/geral_ptbr.jsonl" ]]; then
      abortar "Falta o replay geral PT-BR (${DATA_DIR}/geral_ptbr.jsonl). Rode antes: treinar.sh destilar (com o vLLM base no ar), ou use --sem-mistura conscientemente."
    fi
    ;;
  *) abortar "Comando desconhecido '${CMD}'. Use: gerar, destilar, ambiente, tokens, carga, smoke, completo ou vigia." ;;
esac
[[ -z "$NOME" || "$NOME" =~ ^[A-Za-z0-9._-]+$ ]] || abortar "Nome inválido: ${NOME}"
if (( MAIS_LONGOS )); then
  [[ "$CMD" == "carga" || "$CMD" == "smoke" ]] || abortar "--mais-longos só vale com carga ou smoke."
  EXTRA+=(--mais-longos)
fi

[[ -x "${VENV_TREINO}/bin/python" ]] || abortar "venv-treino não instalado. Rode: deploy/nativo/instalar.sh treino"
PY_TREINO="${VENV_TREINO}/bin/python"
BACKEND="${TREINO_BACKEND:-unsloth}"
case "$BACKEND" in unsloth|trl) ;; *) abortar "TREINO_BACKEND inválido: ${BACKEND} (use unsloth ou trl)." ;; esac
if [[ "$BACKEND" == "trl" && "$CMD" =~ ^(carga|smoke|completo)$ ]] && e_placeholder "${TRAIN_GPU_UUID_2:-}"; then
  abortar "TREINO_BACKEND=trl exige TRAIN_GPU_UUID_2 preenchido (FSDP2 em 2 GPUs). Numa GPU só, os pesos BF16 do 9B quase enchem a L4."
fi
NUM_GPUS="${TREINO_NUM_GPUS:-1}"
case "$NUM_GPUS" in 1|2) ;; *) abortar "TREINO_NUM_GPUS inválido: ${NUM_GPUS} (use 1 ou 2)." ;; esac
if [[ "$BACKEND" == "unsloth" && "$NUM_GPUS" == "2" && "$CMD" =~ ^(carga|smoke|completo)$ ]]; then
  e_placeholder "${TRAIN_GPU_UUID_2:-}" && abortar "TREINO_NUM_GPUS=2 exige TRAIN_GPU_UUID_2 preenchido no deploy/.env (segunda GPU ociosa, mesmo nó NUMA)."
  [[ "${TRAIN_GPU_UUID_2}" != "${TRAIN_GPU_UUID}" ]] || abortar "TRAIN_GPU_UUID_2 é igual a TRAIN_GPU_UUID."
fi

# Ambiente comum do treino: offline e sem telemetria.
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_DATASETS_OFFLINE=1 PYTHONUNBUFFERED=1
export TREINO_BACKEND="$BACKEND" BASE_MODEL_REVISION="${BASE_MODEL_REVISION:-}"
unset HF_TOKEN

if [[ "$CMD" == "ambiente" ]]; then
  export CUDA_VISIBLE_DEVICES=""
  ARQ="${OUTPUT_DIR}/ambiente-nativo-${BACKEND}-$(date +%Y%m%d-%H%M%S).txt"
  {
    "${UV_BIN}" --no-config pip list --python "$PY_TREINO" 2>/dev/null
    echo "---"
    "$PY_TREINO" -I - <<'PYEOF'
import importlib.util as u, importlib.metadata as md
import torch
print("torch", torch.__version__, "CUDA", torch.version.cuda)
for m in ("torch", "transformers", "trl", "peft", "unsloth", "bitsandbytes", "fla", "causal_conv1d", "accelerate", "yaml", "safetensors"):
    print(f"{m:15s}", "OK" if u.find_spec(m) else "AUSENTE")
PYEOF
  } | tee "$ARQ"
  ok "Versões salvas em ${ARQ}. fla é obrigatório (kernel do Gated DeltaNet); causal_conv1d é opcional."
  exit 0
fi

# ---------------------------------------------------------------------------
# Modelo, dataset e config com os caminhos do host
# ---------------------------------------------------------------------------
[[ -f "${MODELO_DIR}/config.json" ]] || abortar "Modelo base não encontrado em ${MODELO_DIR}. Rode deploy/nativo/baixar_modelo.sh."
rev_local="$(cat "${MODELO_DIR}/.accessos-revision" 2>/dev/null || true)"
[[ "$rev_local" == "${BASE_MODEL_REVISION:-}" ]] \
  || abortar "Revisão do modelo em disco ('${rev_local}') difere de BASE_MODEL_REVISION ('${BASE_MODEL_REVISION:-}')."
[[ -f "${DATA_DIR}/train.jsonl" && -f "${DATA_DIR}/valid.jsonl" ]] \
  || abortar "Dataset não encontrado em ${DATA_DIR}. Rode: deploy/nativo/treinar.sh gerar"

mkdir -p "${OUTPUT_DIR}/${NOME}/logs"
# training/config.yaml usa os caminhos do container (/models/base, /workspace/...).
# Aqui geramos uma cópia com os caminhos do host; o train.py grava a cópia usada
# em <saída>/<nome>/config.usado.yaml (registro do experimento).
CONFIG="${OUTPUT_DIR}/${NOME}/config.nativo.yaml"
"$PY_TREINO" -I - "${TRAINING_DIR}/config.yaml" "$CONFIG" "$MODELO_DIR" "$DATA_DIR" "${REPO_DIR}/shared/tools.json" "$OUTPUT_DIR" <<'PY'
import sys, yaml
origem, destino, modelo, dados, tools, saida = sys.argv[1:7]
cfg = yaml.safe_load(open(origem, encoding="utf-8"))
cfg["modelo"]["caminho"] = modelo
cfg["dados"]["treino"] = dados + "/train.jsonl"
cfg["dados"]["validacao"] = dados + "/valid.jsonl"
cfg["dados"]["tools_padrao"] = tools
if cfg.get("mistura_geral"):
    cfg["mistura_geral"]["arquivo"] = dados + "/geral_ptbr.jsonl"
cfg["saida"]["dir"] = saida
with open(destino, "w", encoding="utf-8") as f:
    f.write("# Gerado por deploy/nativo/treinar.sh a partir de training/config.yaml (caminhos do host).\n")
    yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
PY
ARGS_TREINO=(--config "$CONFIG" --nome "$NOME")
if [[ "$CMD" == "tokens" ]]; then
  export CUDA_VISIBLE_DEVICES=""
  cd "${OUTPUT_DIR}"
  "$PY_TREINO" "${TRAINING_DIR}/train.py" "${ARGS_TREINO[@]}" --so-tokenizar 2>&1 | tee -a "${OUTPUT_DIR}/${NOME}/logs/console.log"
  exit "${PIPESTATUS[0]}"
fi
ARGS_TREINO+=("${EXTRA[@]}")

# ---------------------------------------------------------------------------
# GPU: carga / smoke / completo
# ---------------------------------------------------------------------------
exigir_comando nvidia-smi
if treino_nativo_vivo; then
  abortar "Já há um treino nativo rodando (PID $(cat "$ARQ_PID")). Acompanhe: tail -F ${N_LOGS}/treino-atual.log | parar: deploy/nativo/parar_treino.sh"
fi
# Uma VIOLAÇÃO registrada no treino anterior não é apagada sem o operador conferir.
conferir_violacao_anterior treino "$VIOLACAO_CONFERIDA"

UUIDS=("$TRAIN_GPU_UUID")
if { [[ "$BACKEND" == "trl" ]] || [[ "$NUM_GPUS" == "2" ]]; } && ! e_placeholder "${TRAIN_GPU_UUID_2:-}"; then UUIDS+=("$TRAIN_GPU_UUID_2"); fi
info "Preflight de treino (deploy/scripts/preflight.sh treino)..."
"${DEPLOY_DIR}/scripts/preflight.sh" treino || abortar "Preflight reprovado. Nada foi iniciado."
gpu_guard_antes treino "${UUIDS[@]}"
GPU0_ANTES="$(gpu0_qtd_processos)" || abortar "nvidia-smi falhou ao ler a GPU 0; não é seguro iniciar o treino."
info "GPU 0 antes: ${GPU0_ANTES} processo(s)."

numa_prefixo "${TRAIN_CPUSET:-16-31,48-63}" "${TRAIN_CPUSET_MEMS:-1}" estrito
memoria_prefixo treino "${TRAIN_MEM_LIMIT:-96g}"
info "CPU/NUMA: ${NUMA_MODO}"
info "Memória: ${MEM_MODO}"

# Sem rede: namespace de rede vazio (só loopback) quando o kernel permite sem root.
REDE_PREFIXO=()
case "${NATIVO_TREINO_SEM_REDE:-auto}" in
  auto)
    if command -v unshare >/dev/null 2>&1 && unshare -rn true 2>/dev/null; then
      REDE_PREFIXO=(unshare -rn bash -c 'ip link set lo up 2>/dev/null || true; exec "$@"' sem-rede)
      info "Rede: namespace vazio (unshare -rn; só loopback) + HF_HUB_OFFLINE=1."
    else
      aviso "Rede: unshare -rn indisponível; treino só com HF_HUB_OFFLINE=1/TRANSFORMERS_OFFLINE=1 (sem bloqueio de rede no kernel)."
    fi
    ;;
  env) info "Rede: só variáveis offline (NATIVO_TREINO_SEM_REDE=env)." ;;
  *) abortar "NATIVO_TREINO_SEM_REDE inválido (use auto ou env)." ;;
esac

if [[ "$BACKEND" == "trl" && ${#UUIDS[@]} -gt 1 ]]; then
  # FSDP2 em 2 processos: o TCPStore do torch (rendezvous do accelerate) escuta em
  # 0.0.0.0 mesmo com --main_process_ip 127.0.0.1. Só o namespace de rede vazio
  # impede que essa porta fique aberta na rede do host.
  (( ${#REDE_PREFIXO[@]} > 0 )) \
    || abortar "TREINO_BACKEND=trl com 2 GPUs exige o namespace de rede vazio (unshare -rn), indisponível aqui ou desligado por NATIVO_TREINO_SEM_REDE=env: o rendezvous do torch abriria uma porta em 0.0.0.0. Use o backend unsloth (1 GPU) ou rode onde 'unshare -rn true' funcione."
  PY_CMD=("$PY_TREINO" -m accelerate.commands.launch --config_file "${TRAINING_DIR}/accelerate_fsdp2.yaml"
          --num_processes "${#UUIDS[@]}" --main_process_ip 127.0.0.1 "${TRAINING_DIR}/train.py" "${ARGS_TREINO[@]}")
elif [[ "$BACKEND" == "unsloth" && ${#UUIDS[@]} -gt 1 ]]; then
  # DDP da Unsloth: um processo por GPU, cada um com o modelo inteiro (cabe: ~19 GiB
  # de pico por L4). Só os gradientes do LoRA trafegam entre as GPUs. O rendezvous do
  # torchrun (TCPStore) também escuta em 0.0.0.0: mesma exigência do namespace vazio.
  (( ${#REDE_PREFIXO[@]} > 0 )) \
    || abortar "TREINO_NUM_GPUS=2 exige o namespace de rede vazio (unshare -rn), indisponível aqui ou desligado por NATIVO_TREINO_SEM_REDE=env: o rendezvous do torch abriria uma porta em 0.0.0.0. Use TREINO_NUM_GPUS=1."
  # Metade das CPUs do nó para cada processo (o torchrun poria 1 thread por padrão).
  export OMP_NUM_THREADS="${OMP_NUM_THREADS:-8}"
  PY_CMD=("$PY_TREINO" -m torch.distributed.run --standalone --nnodes 1 --nproc_per_node "${#UUIDS[@]}"
          "${TRAINING_DIR}/train.py" "${ARGS_TREINO[@]}")
else
  PY_CMD=("$PY_TREINO" "${TRAINING_DIR}/train.py" "${ARGS_TREINO[@]}")
fi
LOG="${OUTPUT_DIR}/${NOME}/logs/console.log"
ln -sfn "$LOG" "${N_LOGS}/treino-atual.log"
cd "$OUTPUT_DIR"
info "Treino ${CMD} '${NOME}' | backend ${BACKEND} | GPU(s) ${GPU_GUARD_UUIDS} | saída ${OUTPUT_DIR}/${NOME}"
# Interrupção (Ctrl+C, SIGHUP da queda do SSH, SIGTERM) daqui em diante: sem
# vigia ativa a sessão é morta; com vigia, o treino segue vigiado.
SESSAO_PID=""
trap_interrupcao treino "$ARQ_PID"
lancar_segundo_plano treino "$ARQ_PID" "$LOG" "$ARQ_STATUS" \
  "${REDE_PREFIXO[@]}" "${NUMA_PREFIXO[@]}" nice -n "${NATIVO_NICE:-5}" ionice -c2 -n7 "${PY_CMD[@]}"
PID="$LANCADO_PID"
# shellcheck disable=SC2034  # lida por interrompido_durante_subida (ambiente.sh)
SESSAO_PID="$PID"
ok "Treino iniciado: PID ${PID} (sessão própria)."
{
  echo "PID=${PID}"
  echo "INICIO=$(date -Iseconds)"
  echo "COMANDO=${CMD} ${NOME}"
  echo "BACKEND=${BACKEND}"
  echo "GPUS=${GPU_GUARD_UUIDS}"
  echo "MEMORIA=${MEM_MODO}"
  echo "MEM_VIGIA_BYTES=$(limite_mem_vigia)"
  echo "LOG=${LOG}"
} > "$ARQ_INFO"
# Aborta matando a sessão (a vigia sai antes, para não registrar o encerramento como violação).
abortar_matando() {
  parar_vigia treino
  matar_sessao "$PID" 15 || true
  rm -f -- "$ARQ_PID"
  abortar "$1"
}
# Vigia contínua já agora (o vigia_gpu.sh tolera o processo ainda fora da GPU).
iniciar_vigia treino "$PID" "$GPU_GUARD_UUIDS" \
  || abortar_matando "A vigia de GPU não pôde ser iniciada: treino parado (falha fechada)."

# Conferência por PID até o treino aparecer na GPU (ou terminar); a vigia confere em paralelo.
espera="${NATIVO_TREINO_ESPERA_GPU:-600}"
inicio=$(date +%s)
while kill -0 "$PID" 2>/dev/null; do
  set +e
  gpu_conferir_sessao "$PID" "$GPU_GUARD_UUIDS"; rc=$?
  set -e
  if (( rc == 2 )); then
    printf '%s violação de GPU: processo fora de %s (detectada por treinar.sh na sessão %s)\n' \
      "$(date '+%Y-%m-%dT%H:%M:%S')" "$GPU_GUARD_UUIDS" "$PID" > "${N_RUN}/treino.violacao"
    abortar_matando "VIOLAÇÃO: o treino apareceu fora de ${GPU_GUARD_UUIDS}. Processo MORTO."
  fi
  if (( rc == 0 && GPU_CONF_LINHAS_CERTAS > 0 )); then
    ok "Treino na(s) GPU(s) certa(s) (${GPU_CONF_LINHAS_CERTAS} processo(s)), nenhum na GPU 0."
    gpu_conferir_ambiente_sessao "$PID" "$GPU_GUARD_UUIDS"
    break
  fi
  if (( $(date +%s) - inicio > espera )); then
    aviso "O treino ainda não apareceu em nvidia-smi após ${espera}s; a vigia continua conferindo."
    break
  fi
  sleep 5
done
trap - INT HUP TERM

terminar() {
  local st depois
  st="$(cat "$ARQ_STATUS" 2>/dev/null || echo '?')"
  depois="$(gpu0_qtd_processos 2>/dev/null || echo '?')"
  info "GPU 0 depois: ${depois} processo(s) (antes: ${GPU0_ANTES})."
  [[ -f "${N_RUN}/treino.violacao" ]] && abortar "A vigia matou o treino: $(cat "${N_RUN}/treino.violacao")"
  [[ "$st" == "0" ]] || abortar "Treino terminou com código ${st}. Log: ${LOG}"
  ok "Concluído. Relatório: ${OUTPUT_DIR}/${NOME}/ (adaptador em adapter/ quando houver treino)."
}
if ! kill -0 "$PID" 2>/dev/null; then
  terminar
  exit 0
fi
if (( ! SEGUIR )); then
  info "Treino em segundo plano. Acompanhe: tail -F ${N_LOGS}/treino-atual.log | estado: deploy/nativo/status.sh | parar: deploy/nativo/parar_treino.sh"
  exit 0
fi
info "Seguindo o log (Ctrl+C só para de seguir; o treino continua em segundo plano, vigiado; parar: deploy/nativo/parar_treino.sh)."
trap 'echo; info "Parou de seguir. O treino continua: tail -F ${N_LOGS}/treino-atual.log | parar: deploy/nativo/parar_treino.sh"; exit 0' INT HUP TERM
tail -n +1 -F --pid="$PID" "$LOG" 2>/dev/null || true
trap - INT HUP TERM
terminar
