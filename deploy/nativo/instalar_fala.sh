#!/usr/bin/env bash
# Instala os venvs dos motores de voz (TTS) do teste de escuta da voz, fase 3
# (docs/PLANO_VOZ_FASE3.md §1.4 e §7.1), um venv por motor, SEM sudo e sem GPU:
#
#   venv-fala-qwen         Qwen3-TTS 0.6B Base via faster-qwen3-tts (torch CUDA)
#   venv-fala-qwen-design  Qwen3-TTS 1.7B VoiceDesign via qwen-tts (torch CUDA): só para criar a
#                          voz de referência sintética (amostras_fala.py referencia)
#   venv-fala-kokoro-gpu   Kokoro-82M na GPU (torch CUDA): motor kokoro_gpu, principal da voz D (pf_dora)
#   venv-fala-kokoro       Kokoro-82M, vozes pt-BR pf_dora, pm_alex, pm_santa (torch CPU; espeak-ng
#                          vem do espeakng-loader, sem apt)
#   venv-fala-pocket       Kyutai Pocket TTS portuguese / portuguese_24l (torch CPU)
#   venv-fala-piper        Piper pt_BR faber / cadu, linha de base (onnxruntime, sem torch; GPL-3)
#
# Por padrão carrega deploy/nativo/ambiente.sh (deploy/.env, MODO_EXECUCAO=nativo, disco de dados,
# caches, HOME e XDG isolados, uv fixado em ferramentas/bin/uv, Python gerenciado em python/) e
# cria os venvs em $N_VENVS. Os pesos NÃO são baixados aqui (ver §1.4: hf download com revisão
# fixada); depois de instalar, cada venv roda "amostras_fala.py checar".
#
# Uso:
#   deploy/nativo/instalar_fala.sh                 # tudo
#   deploy/nativo/instalar_fala.sh qwen pocket     # só esses
#   deploy/nativo/instalar_fala.sh --verificar     # não instala: confere torch/pacotes e roda checar
#
# Variáveis (todas opcionais):
#   FALA_VENVS            base dos venvs (padrão: $N_VENVS do ambiente.sh)
#   FALA_SEM_AMBIENTE=1   não carrega ambiente.sh (máquina sem deploy/.env); exige FALA_VENVS e uv no PATH
#   FALA_PYTHON           versão do Python (padrão: NATIVO_PYTHON_VERSION do .env, senão 3.11)
#   FALA_TORCH_INDEX_GPU  índice das wheels CUDA do torch (padrão: o CUDA do torch do venv-vllm; senão cu124)
#   FALA_TORCH_GPU        especificador do torch CUDA (padrão: "torch")
#   FALA_TORCH_CPU        especificador do torch CPU (padrão: "torch")
#   FALA_PIN_FASTER_QWEN, FALA_PIN_TRANSFORMERS_QWEN, FALA_PIN_QWEN_TTS, FALA_PIN_KOKORO, FALA_PIN_MISAKI, FALA_PIN_PHONEMIZER, FALA_PIN_ESPEAKNG_LOADER, FALA_PIN_POCKET, FALA_PIN_PIPER
#                         versões dos pacotes (padrões do §1.4; vazio = sem pino). Depois do teste de
#                         escuta, o motor escolhido ganha requisitos/fala-<motor>.in + lock por hash.
set -euo pipefail

AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${FALA_SEM_AMBIENTE:-0}" == "1" ]]; then
  ok()       { printf '[ OK ] %s\n' "$*"; }
  aviso()    { printf '[AVISO] %s\n' "$*"; }
  info()     { printf '[INFO] %s\n' "$*"; }
  abortar()  { printf '[FALHA] %s\n' "$*" >&2; exit 1; }
  [[ -n "${FALA_VENVS:-}" ]] || abortar "FALA_SEM_AMBIENTE=1 exige FALA_VENVS (base dos venvs)."
  command -v uv >/dev/null 2>&1 || abortar "FALA_SEM_AMBIENTE=1 exige o uv no PATH."
  UV=(uv --no-config --color never)
  N_LOGS="${FALA_VENVS}/logs"
  VENV_VLLM=""
  PY_PADRAO="3.11"
else
  # shellcheck source=ambiente.sh
  source "${AQUI}/ambiente.sh"
  nativo_exigir_preparado
  [[ -x "$UV_BIN" ]] || abortar "uv não encontrado em ${UV_BIN}. Rode antes: deploy/nativo/instalar.sh agente"
  UV=("$UV_BIN" --no-config --color never)
  FALA_VENVS="${FALA_VENVS:-$N_VENVS}"
  PY_PADRAO="${NATIVO_PYTHON_VERSION:-3.11}"
fi

[[ "$(id -u)" -ne 0 ]] || abortar "Não rode como root nem com sudo: os venvs ficam no disco de dados, com o usuário do serviço."
[[ "$FALA_VENVS" = /* ]] || abortar "FALA_VENVS precisa ser um caminho absoluto."

PY_VERSAO="${FALA_PYTHON:-$PY_PADRAO}"
[[ "$PY_VERSAO" =~ ^3\.(1[0-3])(\.[0-9]+)?$ ]] || abortar "FALA_PYTHON inválido: '${PY_VERSAO}' (3.10 a 3.13)."

PIN_FASTER_QWEN="${FALA_PIN_FASTER_QWEN-0.5.4}"
PIN_QWEN_TTS="${FALA_PIN_QWEN_TTS-}"
PIN_KOKORO="${FALA_PIN_KOKORO-0.9.4}"
# Cadeia de fonemas pt-BR da voz em produção (pf_dora): mudar qualquer um muda a pronúncia.
PIN_MISAKI="${FALA_PIN_MISAKI-0.9.4}"
PIN_PHONEMIZER="${FALA_PIN_PHONEMIZER-3.3.2}"
PIN_ESPEAKNG_LOADER="${FALA_PIN_ESPEAKNG_LOADER-0.2.4}"
PIN_POCKET="${FALA_PIN_POCKET-4.0.1}"
PIN_PIPER="${FALA_PIN_PIPER-1.9.0}"
# transformers 5.24.1 (testado) transformou MimiModel.upsample em property: o tokenizer 12 Hz do qwen-tts-hf 0.1.1
# falha com AttributeError ao carregar. 5.15.1 é o mínimo aceito pelo faster-qwen3-tts 0.5.4 e funciona.
PIN_TRANSFORMERS_QWEN="${FALA_PIN_TRANSFORMERS_QWEN-5.15.1}"
TORCH_GPU="${FALA_TORCH_GPU:-torch}"
TORCH_CPU="${FALA_TORCH_CPU:-torch}"
INDICE_CPU="https://download.pytorch.org/whl/cpu"

com_pino() { if [[ -n "$2" ]]; then printf '%s==%s' "$1" "$2"; else printf '%s' "$1"; fi; }

VERIFICAR=0
ALVOS=()
for arg in "$@"; do
  case "$arg" in
    qwen|qwen-design|kokoro|kokoro-gpu|pocket|piper) ALVOS+=("$arg") ;;
    tudo) ALVOS=(qwen qwen-design kokoro kokoro-gpu pocket piper) ;;
    --verificar) VERIFICAR=1 ;;
    -h|--help) sed -n '2,33p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) abortar "Alvo desconhecido '${arg}'. Use: qwen, qwen-design, kokoro, kokoro-gpu, pocket, piper, tudo ou --verificar." ;;
  esac
done
(( ${#ALVOS[@]} )) || ALVOS=(qwen qwen-design kokoro kokoro-gpu pocket piper)

# Nenhuma GPU durante a instalação (os imports de conferência não criam contexto CUDA).
export CUDA_VISIBLE_DEVICES=""
export UV_LINK_MODE="${UV_LINK_MODE:-copy}"
mkdir -p "$FALA_VENVS" "$N_LOGS"

# Python: o gerenciado pelo uv (dentro do disco de dados quando há ambiente.sh).
if [[ "${FALA_SEM_AMBIENTE:-0}" == "1" ]]; then
  PY="$("${UV[@]}" python find "$PY_VERSAO")" || abortar "Python ${PY_VERSAO} não encontrado (uv python install ${PY_VERSAO})."
elif PY="$("${UV[@]}" python find --managed-python "$PY_VERSAO" 2>/dev/null)"; then
  :
elif (( VERIFICAR )); then
  abortar "Python ${PY_VERSAO} não está instalado em ${N_PYTHON}."
else
  "${UV[@]}" python install --no-bin "$PY_VERSAO"
  PY="$("${UV[@]}" python find --managed-python "$PY_VERSAO")"
fi
info "Python ${PY_VERSAO}: ${PY} | venvs em ${FALA_VENVS}"

# Índice das wheels CUDA: o mesmo CUDA do torch do vLLM (mesmo driver), senão cu124.
indice_gpu() {
  if [[ -n "${FALA_TORCH_INDEX_GPU:-}" ]]; then printf '%s' "$FALA_TORCH_INDEX_GPU"; return; fi
  local cuda=""
  if [[ -n "${VENV_VLLM:-}" && -x "${VENV_VLLM}/bin/python" ]]; then
    cuda="$("${VENV_VLLM}/bin/python" -I -c 'import torch; print(torch.version.cuda or "")' 2>/dev/null || true)"
  fi
  if [[ "$cuda" =~ ^([0-9]+)\.([0-9]+)$ ]]; then
    printf 'https://download.pytorch.org/whl/cu%s%s' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
  else
    printf 'https://download.pytorch.org/whl/cu124'
  fi
}

livre_gb() { df -P -B1G "$1" | awk 'NR == 2 {print $4}'; }

criar_venv() {
  local venv="$1"
  if [[ -x "${venv}/bin/python" ]]; then
    info "venv existente reaproveitado: ${venv}"
    return 0
  fi
  (( VERIFICAR )) && abortar "${venv} não existe."
  "${UV[@]}" venv --seed --python "$PY" --prompt "$(basename "$venv")" "$venv"
  ok "venv criado: ${venv}"
}

pip_instalar() {
  local venv="$1"; shift
  "${UV[@]}" pip install --python "${venv}/bin/python" "$@"
}

conferir_torch() {
  local venv="$1" esperado="$2"
  "${venv}/bin/python" -I - "$esperado" <<'PY'
import sys
import torch
esperado = sys.argv[1]
cuda = torch.version.cuda
print(f"[INFO] torch {torch.__version__} (CUDA da wheel: {cuda or 'nenhum'})")
if esperado == "cpu" and cuda:
    sys.exit("[FALHA] este motor é de CPU, mas o torch instalado é a wheel CUDA")
if esperado == "gpu" and not cuda:
    sys.exit("[FALHA] este motor é de GPU, mas o torch instalado é a wheel CPU")
PY
}

registrar() {
  local venv="$1" nome
  nome="$(basename "$venv")"
  "${UV[@]}" pip freeze --python "${venv}/bin/python" > "${N_LOGS}/freeze-${nome}.txt"
  ok "pip freeze: ${N_LOGS}/freeze-${nome}.txt"
  "${venv}/bin/python" -I "${AQUI}/amostras_fala.py" checar || aviso "checar falhou em ${nome} (veja as dependências acima)."
}

instalar_motor() {
  local alvo="$1" venv="${FALA_VENVS}/venv-fala-$1" previsto=3 livre
  case "$alvo" in qwen|qwen-design|kokoro-gpu) previsto=8 ;; esac
  echo; echo "-- venv-fala-${alvo} --"
  if (( ! VERIFICAR )) && [[ ! -x "${venv}/bin/python" ]]; then
    livre="$(livre_gb "$FALA_VENVS")"
    (( livre >= previsto + 10 )) || abortar "Disco: ${livre} GB livres em ${FALA_VENVS}; ${alvo} precisa de ~${previsto} GB (+10 de folga)."
  fi
  criar_venv "$venv"
  if (( ! VERIFICAR )); then
    case "$alvo" in
      qwen)
        pip_instalar "$venv" --index-url "$(indice_gpu)" "$TORCH_GPU"
        # Não instalar qwen-tts aqui: faster-qwen3-tts traz qwen-tts-hf e transformers 5 (§1.4).
        pip_instalar "$venv" "$(com_pino faster-qwen3-tts "$PIN_FASTER_QWEN")" "$(com_pino transformers "$PIN_TRANSFORMERS_QWEN")" \
          numpy soundfile "huggingface_hub"
        ;;
      qwen-design)
        pip_instalar "$venv" --index-url "$(indice_gpu)" "$TORCH_GPU"
        [[ -n "$PIN_QWEN_TTS" ]] || aviso "qwen-tts sem pino (FALA_PIN_QWEN_TTS): só para criar a referência sintética."
        pip_instalar "$venv" "$(com_pino qwen-tts "$PIN_QWEN_TTS")" numpy soundfile "huggingface_hub"
        ;;
      kokoro)
        pip_instalar "$venv" --index-url "$INDICE_CPU" "$TORCH_CPU"
        pip_instalar "$venv" "$(com_pino kokoro "$PIN_KOKORO")" "$(com_pino "misaki[en]" "$PIN_MISAKI")" "$(com_pino phonemizer-fork "$PIN_PHONEMIZER")" "$(com_pino espeakng-loader "$PIN_ESPEAKNG_LOADER")" numpy soundfile "huggingface_hub"
        ;;
      kokoro-gpu)
        pip_instalar "$venv" --index-url "$(indice_gpu)" "$TORCH_GPU"
        pip_instalar "$venv" "$(com_pino kokoro "$PIN_KOKORO")" "$(com_pino "misaki[en]" "$PIN_MISAKI")" "$(com_pino phonemizer-fork "$PIN_PHONEMIZER")" "$(com_pino espeakng-loader "$PIN_ESPEAKNG_LOADER")" numpy soundfile "huggingface_hub"
        ;;
      pocket)
        pip_instalar "$venv" --index-url "$INDICE_CPU" "$TORCH_CPU"
        pip_instalar "$venv" "$(com_pino pocket-tts "$PIN_POCKET")" numpy "huggingface_hub"
        ;;
      piper)
        pip_instalar "$venv" "$(com_pino piper-tts "$PIN_PIPER")" numpy "huggingface_hub"
        ;;
    esac
  fi
  case "$alvo" in
    qwen|qwen-design|kokoro-gpu) conferir_torch "$venv" gpu ;;
    kokoro|pocket) conferir_torch "$venv" cpu ;;
  esac
  registrar "$venv"
}

for alvo in "${ALVOS[@]}"; do
  instalar_motor "$alvo"
done

echo
ok "Motores de voz: ${ALVOS[*]} em ${FALA_VENVS}."
info "Próximos passos (§1.4 e §7.1): baixar os pesos com revisão fixada; criar a referência sintética"
info "(amostras_fala.py referencia, CUDA_VISIBLE_DEVICES=<UUID da GPU 1>); gerar as amostras e a página cega."
