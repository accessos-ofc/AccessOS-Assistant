#!/usr/bin/env bash
# Vigia contínua do modo nativo: enquanto o processo vigiado viver, confere a cada
# N segundos, por PID, em que GPUs a sessão dele aparece (nvidia-smi
# --query-compute-apps). Se algum processo da sessão aparecer numa GPU fora do
# papel (em especial a GPU 0 do FindFace), mata a sessão inteira e grava
# run/<papel>.violacao. Sem cgroup de memória, também mata a sessão se o PSS
# somado passar do limite (equivalente ao mem_limit do Docker).
#
# Iniciada por subir_vllm.sh e treinar.sh (via ambiente.sh: iniciar_vigia). Não
# lê o .env e não toca em nada fora da sessão vigiada.
# Uso: vigia_gpu.sh <papel> <pid_sessao> <uuids_csv> <intervalo_s> <limite_mem_bytes|0> <arquivo_pid>
set -uo pipefail

# shellcheck source=../scripts/lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)/lib.sh"
# shellcheck source=gpu_guard.sh
source "$(dirname "${BASH_SOURCE[0]}")/gpu_guard.sh"

(( $# == 6 )) || { sed -n '2,13p' "${BASH_SOURCE[0]}"; exit 2; }
PAPEL="$1"; SID="$2"; UUIDS="$3"; INTERVALO="$4"; LIMITE="$5"; ARQ_PID="$6"
[[ "$SID" =~ ^[0-9]+$ && "$INTERVALO" =~ ^[0-9]+$ && "$LIMITE" =~ ^[0-9]+$ ]] || { falha "argumentos inválidos"; exit 2; }
echo "$$" > "$ARQ_PID"
RUN_DIR="$(dirname "$ARQ_PID")"
carimbo() { date '+%Y-%m-%dT%H:%M:%S'; }

trap 'echo "$(carimbo) vigia ${PAPEL} encerrada (sinal)."; rm -f "$ARQ_PID"; exit 0' TERM INT
echo "$(carimbo) vigia ${PAPEL}: sessão ${SID}, GPUs permitidas ${UUIDS}, intervalo ${INTERVALO}s, limite de memória $(( LIMITE / 1024 / 1024 )) MiB (0 = só cgroup/nenhum)."

falhas_seguidas=0
viu_na_gpu=0
while kill -0 "$SID" 2>/dev/null; do
  gpu_conferir_sessao "$SID" "$UUIDS"
  rc=$?
  case "$rc" in
    0)
      falhas_seguidas=0
      if (( GPU_CONF_LINHAS_CERTAS > 0 && viu_na_gpu == 0 )); then
        viu_na_gpu=1
        echo "$(carimbo) sessão ${SID} apareceu só na(s) GPU(s) permitida(s) (${GPU_CONF_LINHAS_CERTAS} processo(s))."
      fi
      ;;
    2)
      echo "$(carimbo) VIOLAÇÃO: matando a sessão ${SID} (${PAPEL})."
      printf '%s violação de GPU na sessão %s\n' "$(carimbo)" "$SID" > "${RUN_DIR}/${PAPEL}.violacao"
      matar_sessao "$SID" 15
      rm -f "$ARQ_PID"
      exit 3
      ;;
    *)
      falhas_seguidas=$((falhas_seguidas + 1))
      echo "$(carimbo) AVISO: nvidia-smi falhou (${falhas_seguidas}x seguidas); sem conferência nesta rodada."
      ;;
  esac
  if (( LIMITE > 0 )); then
    pss_kib="$(pss_da_sessao_kib "$SID")"
    if (( pss_kib * 1024 > LIMITE )); then
      echo "$(carimbo) LIMITE DE MEMÓRIA: PSS da sessão $(( pss_kib / 1024 )) MiB > $(( LIMITE / 1024 / 1024 )) MiB. Matando a sessão ${SID}."
      printf '%s limite de memória excedido na sessão %s\n' "$(carimbo)" "$SID" > "${RUN_DIR}/${PAPEL}.violacao"
      matar_sessao "$SID" 30
      rm -f "$ARQ_PID"
      exit 4
    fi
  fi
  sleep "$INTERVALO" &
  wait $! 2>/dev/null
done
echo "$(carimbo) processo ${SID} terminou; vigia ${PAPEL} encerrada."
rm -f "$ARQ_PID"
exit 0
