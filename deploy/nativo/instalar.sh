#!/usr/bin/env bash
# Instala o MODO NATIVO do AccessOS Assistant (sem Docker e SEM sudo), tudo
# dentro de ASSISTANT_DATA_DIR (disco de dados, ex.: /srv/dados/accessos-assistant):
#
#   1. cria ASSISTANT_DATA_DIR e subpastas (marcador .accessos-assistant);
#   2. baixa o uv standalone na versão fixada (NATIVO_UV_VERSION) e confere o
#      sha256 (NATIVO_UV_SHA256) ANTES de extrair: ferramentas/uv-<versão>/uv;
#   3. instala o Python gerenciado pelo uv (NATIVO_PYTHON_VERSION) em python/,
#      com --no-bin (não cria ~/.local/bin/python3.x);
#   4. cria venvs/venv-vllm, venvs/venv-treino e venvs/venv-eval e instala as
#      versões fixadas por hash (requisitos/*.lock.txt, uv pip --require-hashes);
#   5. venv-vllm: instala os kernels pré-compilados do FlashInfer para sm89 (L4);
#   6. registra "pip freeze" de cada venv em logs/ e mede o espaço usado;
#   7. (vllm/treino) compila de verdade uma biblioteca de teste com o compilador
#      C que o Triton vai usar ($CC, gcc ou clang). Se o host não tiver um
#      utilizável (sem sudo não dá para instalar gcc/libc6-dev), instala o
#      "zig cc" (ziglang fixado por hash, requisitos/ferramentas.lock.txt) em
#      venvs/venv-ferramentas, cria ferramentas/bin/zig-cc e zig-c++ e o
#      marcador ferramentas/usar-zig-cc (ambiente.sh passa a exportar CC/CXX).
#
# Idempotente: rodar de novo só completa o que falta (venv existente é reaproveitado;
# os pacotes já instalados nas versões do lock não são baixados de novo).
# Não toca em ~/.cache, ~/.local nem em nada fora de ASSISTANT_DATA_DIR (o HOME
# e os XDG_* dos processos apontam para lá; ver ambiente.sh) e não usa GPU
# (CUDA_VISIBLE_DEVICES vazio durante toda a instalação).
#
# Uso:
#   deploy/nativo/instalar.sh            # tudo: vllm + treino + eval
#   deploy/nativo/instalar.sh vllm       # só o venv do vLLM
#   deploy/nativo/instalar.sh treino     # só o venv do treino
#   deploy/nativo/instalar.sh eval       # só o venv da avaliação (Python puro)
#   deploy/nativo/instalar.sh agente     # só o venv do agente (cliente Socket.IO, sem GPU)
#   deploy/nativo/instalar.sh voz        # só o venv do STT da voz (faster-whisper + PyAV; fora de "tudo")
#   deploy/nativo/instalar.sh --verificar   # não instala: só confere versões e espaço
set -euo pipefail

# shellcheck source=ambiente.sh
source "$(dirname "${BASH_SOURCE[0]}")/ambiente.sh"

ALVO="${1:-tudo}"
VERIFICAR=0
case "$ALVO" in
  tudo|vllm|treino|eval|agente|voz) ;;
  --verificar) VERIFICAR=1; ALVO=tudo ;;
  -h|--help) sed -n '2,34p' "${BASH_SOURCE[0]}"; exit 0 ;;
  *) abortar "Alvo desconhecido '${ALVO}'. Use: tudo, vllm, treino, eval, agente, voz ou --verificar." ;;
esac
faz() { [[ "$ALVO" == "tudo" || "$ALVO" == "$1" ]]; }

UV_VERSAO="${NATIVO_UV_VERSION:-}"
UV_SHA="${NATIVO_UV_SHA256:-}"
PY_VERSAO="${NATIVO_PYTHON_VERSION:-}"
[[ "$UV_VERSAO" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || abortar "NATIVO_UV_VERSION inválido no .env: '${UV_VERSAO}'."
[[ "$UV_SHA" =~ ^[0-9a-f]{64}$ ]] || abortar "NATIVO_UV_SHA256 inválido no .env (64 hex)."
[[ "$PY_VERSAO" =~ ^3\.(1[1-4])\.[0-9]+$ ]] || abortar "NATIVO_PYTHON_VERSION inválido no .env: '${PY_VERSAO}' (vLLM 0.34 exige 3.11 a 3.14)."
exigir_comando curl
exigir_comando sha256sum
exigir_comando tar

# Nenhuma GPU durante a instalação (o import do torch/vLLM para conferência não
# cria contexto CUDA em GPU nenhuma).
export CUDA_VISIBLE_DEVICES=""

livre_gb() { df -P -B1G "$(existente_mais_proximo "$1")" | awk 'NR == 2 {print $4}'; }
usado_raiz_mb() { df -P -B1M / | awk 'NR == 2 {print $3}'; }

echo "== Instalação do modo nativo (alvo: ${ALVO}$( ((VERIFICAR)) && echo ', só verificar')) =="
info "ASSISTANT_DATA_DIR=${DADOS} -> $(descrever_fs "$DADOS")"
info "Disco do sistema: $(descrever_fs /) | livres: $(livre_gb /) GB"
RAIZ_ANTES_MB="$(usado_raiz_mb)"

if (( ! VERIFICAR )); then
  # Espaço: venvs (~25 GB) + caches de download do uv (~8 GB, reaproveitados).
  previsto=0
  faz vllm && [[ ! -x "${VENV_VLLM}/bin/vllm" ]] && previsto=$((previsto + ${PREFLIGHT_GB_VENV_VLLM:-15}))
  faz treino && [[ ! -d "${VENV_TREINO}/lib" ]] && previsto=$((previsto + ${PREFLIGHT_GB_VENV_TREINO:-12}))
  livre="$(livre_gb "$DADOS")"
  reserva="${PREFLIGHT_RESERVA_DADOS_GB:-20}"
  if (( livre - previsto < reserva )); then
    abortar "Disco de dados: ${livre} GB livres; a instalação precisa de ~${previsto} GB e deixaria menos que PREFLIGHT_RESERVA_DADOS_GB=${reserva} GB."
  fi
  ok "Disco de dados: ${livre} GB livres, ~${previsto} GB previstos para os venvs."
  nativo_preparar_diretorios
else
  nativo_exigir_preparado
fi

# ---------------------------------------------------------------------------
# 1. uv standalone fixado (versão + sha256), sem instalador e sem mexer no PATH
# ---------------------------------------------------------------------------
UV_DIR="${N_FERRAMENTAS}/uv-${UV_VERSAO}"
if [[ -x "${UV_DIR}/uv" ]] && [[ "$("${UV_DIR}/uv" --version 2>/dev/null | awk '{print $2}')" == "$UV_VERSAO" ]]; then
  ok "uv ${UV_VERSAO} já instalado em ${UV_DIR}."
elif (( VERIFICAR )); then
  abortar "uv ${UV_VERSAO} não está instalado em ${UV_DIR}."
else
  ARQ="uv-x86_64-unknown-linux-musl.tar.gz"
  [[ "$(uname -m)" == "x86_64" ]] || abortar "Este instalador fixa o binário x86_64 (máquina: $(uname -m))."
  URL="https://github.com/astral-sh/uv/releases/download/${UV_VERSAO}/${ARQ}"
  BAIXA="$(mktemp -d "${N_TMP}/uv-download.XXXXXX")"
  trap 'rm -rf "$BAIXA"' EXIT
  info "Baixando ${URL}"
  curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "${BAIXA}/${ARQ}" "$URL"
  echo "${UV_SHA}  ${BAIXA}/${ARQ}" | sha256sum -c --quiet - \
    || abortar "sha256 do uv NÃO confere com NATIVO_UV_SHA256. Nada foi instalado."
  ok "sha256 do uv conferido (${UV_SHA})."
  mkdir -p "${BAIXA}/x" "$UV_DIR"
  tar -xzf "${BAIXA}/${ARQ}" -C "${BAIXA}/x" --strip-components=1 --no-same-owner
  install -m 0755 "${BAIXA}/x/uv" "${UV_DIR}/uv"
  install -m 0755 "${BAIXA}/x/uvx" "${UV_DIR}/uvx"
  rm -rf "$BAIXA"; trap - EXIT
  ok "uv $("${UV_DIR}/uv" --version | awk '{print $2}') em ${UV_DIR}."
fi
ln -sfn "${UV_DIR}/uv" "${N_FERRAMENTAS}/bin/uv"
ln -sfn "${UV_DIR}/uvx" "${N_FERRAMENTAS}/bin/uvx"
UV=("$UV_BIN" --no-config --color never)

# ---------------------------------------------------------------------------
# 2. Python gerenciado pelo uv, dentro de ASSISTANT_DATA_DIR/python
# ---------------------------------------------------------------------------
if PY_GERENCIADO="$("${UV[@]}" python find --managed-python "$PY_VERSAO" 2>/dev/null)"; then
  ok "Python ${PY_VERSAO} gerenciado: ${PY_GERENCIADO}"
elif (( VERIFICAR )); then
  abortar "Python ${PY_VERSAO} não está instalado em ${N_PYTHON}."
else
  "${UV[@]}" python install --no-bin "$PY_VERSAO"
  PY_GERENCIADO="$("${UV[@]}" python find --managed-python "$PY_VERSAO")"
  ok "Python ${PY_VERSAO} instalado: ${PY_GERENCIADO}"
fi
[[ "$PY_GERENCIADO" == "${N_PYTHON}/"* ]] || abortar "O Python encontrado (${PY_GERENCIADO}) não está em ${N_PYTHON}."

# ---------------------------------------------------------------------------
# 3. venvs com versões fixadas por hash
# ---------------------------------------------------------------------------
# $1 = diretório do venv; confere que foi criado com o Python gerenciado certo.
criar_venv() {
  local venv="$1" versao
  if [[ -x "${venv}/bin/python" ]]; then
    versao="$("${venv}/bin/python" -c 'import platform; print(platform.python_version())' 2>/dev/null || echo '?')"
    [[ "$versao" == "$PY_VERSAO" ]] \
      || abortar "${venv} usa Python ${versao}, diferente de NATIVO_PYTHON_VERSION=${PY_VERSAO}. Remova-o (rm -rf ${venv}) e rode de novo."
    info "venv existente reaproveitado: ${venv} (Python ${versao})."
    return 0
  fi
  (( VERIFICAR )) && abortar "${venv} não existe."
  # --seed: pip dentro do venv (o FlashInfer usa "python -m pip download" para os kernels).
  "${UV[@]}" venv --seed --python "$PY_GERENCIADO" --prompt "$(basename "$venv")" "$venv"
  ok "venv criado: ${venv}"
}

# $1 = venv; $2 = arquivo de lock. Instala exatamente o lock, conferindo hashes.
instalar_lock() {
  local venv="$1" lock="$2"
  [[ -f "$lock" ]] || abortar "Lock não encontrado: ${lock}"
  if (( VERIFICAR )); then
    "${UV[@]}" pip install --dry-run --python "${venv}/bin/python" --require-hashes --no-deps \
      --index-url https://pypi.org/simple -r "$lock" 2>&1 | tail -3
    return 0
  fi
  info "Instalando $(basename "$lock") em ${venv} (pode levar vários minutos na primeira vez)..."
  "${UV[@]}" pip install --python "${venv}/bin/python" --require-hashes --no-deps \
    --index-url https://pypi.org/simple --only-binary :all: --compile-bytecode -r "$lock"
}

registrar_freeze() {
  local venv="$1" nome
  nome="$(basename "$venv")"
  local arq
  arq="${N_LOGS}/freeze-${nome}-$(date +%Y%m%d-%H%M%S).txt"
  "${UV[@]}" pip freeze --python "${venv}/bin/python" > "$arq"
  cp -f "$arq" "${N_LOGS}/freeze-${nome}.txt"
  ok "pip freeze de ${nome}: ${N_LOGS}/freeze-${nome}.txt ($(grep -c . "${N_LOGS}/freeze-${nome}.txt") pacotes)."
}

if faz vllm; then
  echo; echo "-- venv-vllm --"
  criar_venv "$VENV_VLLM"
  instalar_lock "$VENV_VLLM" "${REQUISITOS_DIR}/vllm.lock.txt"
  "${VENV_VLLM}/bin/python" -I - <<'PY' || abortar "Conferência do venv-vllm falhou."
import importlib.metadata as md, sys
import torch
esperado = {"vllm": "0.34.0", "torch": "2.14.0"}
erros = [f"{p}=={md.version(p)} (esperado {v})" for p, v in esperado.items() if md.version(p) != v]
cuda = torch.version.cuda or ""
print(f"[INFO] vllm {md.version('vllm')} | torch {torch.__version__} (CUDA {cuda}) | transformers {md.version('transformers')} | flashinfer {md.version('flashinfer-python')}")
if not cuda.startswith("13."):
    erros.append(f"torch compilado para CUDA {cuda!r}; o lock fixa o build CUDA 13.0 do PyPI (driver 595 = CUDA 13.2)")
sys.exit("[FALHA] " + "; ".join(erros) if erros else 0)
PY
  ok "venv-vllm conferido (vLLM 0.34.0, torch 2.14.0 CUDA 13)."
  if (( ! VERIFICAR )) && [[ -n "${NATIVO_FLASHINFER_SM:-sm89}" ]]; then
    # Equivale a "vllm download-kernels", mas com a arquitetura explícita (sem GPU
    # visível a detecção automática falha). Instala flashinfer-cubin e o
    # flashinfer-jit-cache da sm89 dentro do venv (usa o uv do PATH, que é o fixado).
    info "Kernels pré-compilados do FlashInfer (${NATIVO_FLASHINFER_SM:-sm89})..."
    if FLASHINFER_DISABLE_VERSION_CHECK=1 "${VENV_VLLM}/bin/python" -m flashinfer download-kernels \
         --sm "${NATIVO_FLASHINFER_SM:-sm89}" >> "${N_LOGS}/instalar-flashinfer.log" 2>&1; then
      ok "Kernels do FlashInfer instalados (log: ${N_LOGS}/instalar-flashinfer.log)."
    else
      aviso "Falha ao instalar os kernels do FlashInfer (log: ${N_LOGS}/instalar-flashinfer.log). O vLLM sobe sem eles, mas a primeira subida pode compilar kernels (mais lenta). Repita mais tarde: instalar.sh vllm"
    fi
  fi
  registrar_freeze "$VENV_VLLM"
fi

if faz treino; then
  echo; echo "-- venv-treino --"
  criar_venv "$VENV_TREINO"
  instalar_lock "$VENV_TREINO" "${REQUISITOS_DIR}/treino.lock.txt"
  # causal-conv1d só publica sdist no PyPI (compilar exige nvcc, que o host não
  # tem). É OPCIONAL: sem ele o transformers usa o conv1d em PyTorch puro (a
  # convolução curta do Gated DeltaNet; o kernel pesado é o do FLA, que está no lock).
  if (( ! VERIFICAR )) && [[ -n "${NATIVO_CAUSAL_CONV1D_WHL_URL:-}" ]]; then
    [[ "${NATIVO_CAUSAL_CONV1D_WHL_SHA256:-}" =~ ^[0-9a-f]{64}$ ]] \
      || abortar "NATIVO_CAUSAL_CONV1D_WHL_URL exige NATIVO_CAUSAL_CONV1D_WHL_SHA256 (64 hex)."
    REQ_CC="${N_TMP}/causal-conv1d.req.txt"
    printf 'causal-conv1d @ %s --hash=sha256:%s\n' "$NATIVO_CAUSAL_CONV1D_WHL_URL" "$NATIVO_CAUSAL_CONV1D_WHL_SHA256" > "$REQ_CC"
    "${UV[@]}" pip install --python "${VENV_TREINO}/bin/python" --require-hashes --no-deps -r "$REQ_CC"
    rm -f "$REQ_CC"
  fi
  "${VENV_TREINO}/bin/python" -I - <<'PY' || abortar "Conferência do venv-treino falhou."
import importlib.metadata as md, importlib.util as u, sys
import torch
print(f"[INFO] torch {torch.__version__} (CUDA {torch.version.cuda}) | transformers {md.version('transformers')} | trl {md.version('trl')} | peft {md.version('peft')}")
print(f"[INFO] unsloth {md.version('unsloth')} | unsloth_zoo {md.version('unsloth_zoo')} | flash-linear-attention {md.version('flash-linear-attention')}")
# Unsloth não é importado aqui: sem GPU visível ele aborta no import (por desenho).
for m in ("unsloth", "unsloth_zoo", "trl", "peft", "fla", "accelerate", "yaml", "safetensors", "bitsandbytes", "causal_conv1d"):
    print(f"[INFO] {m:15s}", "OK" if u.find_spec(m) else ("AUSENTE (opcional)" if m == "causal_conv1d" else "AUSENTE"))
faltam = [m for m in ("unsloth", "trl", "peft", "fla", "accelerate", "yaml") if not u.find_spec(m)]
sys.exit("[FALHA] faltam: " + ", ".join(faltam) if faltam else 0)
PY
  ok "venv-treino conferido."
  registrar_freeze "$VENV_TREINO"
fi

# ---------------------------------------------------------------------------
# Compilador C do Triton (o vLLM e o treino compilam o lançador CUDA do Triton
# na primeira execução; sem compilador, a subida morre no profiling).
# ---------------------------------------------------------------------------
VENV_FERRAMENTAS="${N_VENVS}/venv-ferramentas"
ZIG_CC="${N_FERRAMENTAS}/bin/zig-cc"
MARCA_ZIG="${N_FERRAMENTAS}/usar-zig-cc"
instalar_zig_cc() {
  criar_venv "$VENV_FERRAMENTAS"
  instalar_lock "$VENV_FERRAMENTAS" "${REQUISITOS_DIR}/ferramentas.lock.txt"
  local ling
  for ling in cc c++; do
    # Caminhos absolutos e caches no disco de dados gravados no próprio wrapper:
    # funciona igual chamado pelo Triton, pelo preflight ou à mão.
    # O lld do zig não entende "-l:arquivo" (forma que o Triton usa para
    # -l:libcuda.so.1): o wrapper troca por caminho completo, procurando o
    # arquivo nos -L recebidos.
    {
      printf '#!/bin/sh\n# Gerado por deploy/nativo/instalar.sh: "zig %s" (ziglang fixado em requisitos/ferramentas.lock.txt).\n' "$ling"
      printf 'export ZIG_GLOBAL_CACHE_DIR="%s" ZIG_LOCAL_CACHE_DIR="%s"\n' "${N_CACHE}/zig" "${N_CACHE}/zig"
      cat <<'WRAP'
# "-l:arquivo" -> caminho completo (o lld do zig não aceita a forma -l:).
dirs=""; prox_L=0
for a in "$@"; do
  if [ "$prox_L" = 1 ]; then dirs="${dirs}
${a}"; prox_L=0; continue; fi
  case "$a" in -L) prox_L=1 ;; -L?*) dirs="${dirs}
${a#-L}" ;; esac
done
n=$#; i=0
while [ "$i" -lt "$n" ]; do
  a=$1; shift; i=$((i + 1))
  case "$a" in
    -l:?*)
      f=${a#-l:}; r=""
      IFS_ANT=$IFS; IFS='
'
      for d in $dirs; do if [ -e "${d}/${f}" ]; then r="${d}/${f}"; break; fi; done
      IFS=$IFS_ANT
      if [ -n "$r" ]; then set -- "$@" "$r"; else set -- "$@" "$a"; fi ;;
    *) set -- "$@" "$a" ;;
  esac
done
WRAP
      printf 'exec "%s" -I -m ziglang %s "$@"\n' "${VENV_FERRAMENTAS}/bin/python" "$ling"
    } > "${N_FERRAMENTAS}/bin/zig-${ling}"
    chmod 0755 "${N_FERRAMENTAS}/bin/zig-${ling}"
  done
}
conferir_compilador() {
  local cc_usuario="" sistema
  (( CC_ZIG_ATIVO )) || cc_usuario="${CC:-}"
  if [[ -n "$cc_usuario" ]]; then
    testar_compilador_c "$cc_usuario" "$N_TMP" \
      || abortar "CC=${cc_usuario} (definido no ambiente) não compila uma biblioteca de teste: ${TESTE_CC_SAIDA}"
    ok "Compilador C do Triton: CC=${cc_usuario} (compila)."
    return 0
  fi
  sistema="$(command -v gcc 2>/dev/null || command -v clang 2>/dev/null || true)"
  if [[ -n "$sistema" ]] && testar_compilador_c "$sistema" "$N_TMP"; then
    ok "Compilador C do Triton: ${sistema} (compila uma biblioteca de teste)."
    if [[ -f "$MARCA_ZIG" ]] && (( ! VERIFICAR )); then
      rm -f -- "$MARCA_ZIG"
      info "O host agora tem compilador: zig cc desativado (marcador ${MARCA_ZIG} removido)."
    fi
    return 0
  fi
  if [[ -n "$sistema" ]]; then
    aviso "${sistema} existe, mas não compila a biblioteca de teste (falta libc6-dev?): ${TESTE_CC_SAIDA}"
  else
    info "Nenhum gcc/clang no host (o Triton precisa de um compilador C)."
  fi
  if (( VERIFICAR )); then
    [[ -f "$MARCA_ZIG" && -x "$ZIG_CC" ]] || abortar "Sem compilador C utilizável. Rode deploy/nativo/instalar.sh (instala o zig cc sem sudo)."
  else
    info "Instalando o zig cc (sem sudo) em ${VENV_FERRAMENTAS}..."
    instalar_zig_cc
  fi
  testar_compilador_c "$ZIG_CC" "$N_TMP" \
    || abortar "Nem o zig cc (${ZIG_CC}) compilou a biblioteca de teste: ${TESTE_CC_SAIDA}. Peça a quem administra o host: apt install gcc libc6-dev."
  (( VERIFICAR )) || touch "$MARCA_ZIG"
  ok "Compilador C do Triton: ${ZIG_CC} (zig cc; CC/CXX exportados por ambiente.sh)."
}
if faz vllm || faz treino; then
  echo; echo "-- compilador C (Triton) --"
  conferir_compilador
fi

if faz eval; then
  echo; echo "-- venv-eval --"
  # eval/ usa só a biblioteca padrão: o venv só fixa o Python (3.12) da avaliação.
  if (( VERIFICAR )) && [[ ! -x "${VENV_EVAL}/bin/python" ]]; then
    aviso "venv-eval não instalado (opcional: a avaliação usa o python3 do host). Para criar: instalar.sh eval"
  else
    criar_venv "$VENV_EVAL"
    "${VENV_EVAL}/bin/python" -I -c 'import sys; print("[INFO] venv-eval:", sys.version.split()[0])'
    registrar_freeze "$VENV_EVAL"
  fi
fi

if faz agente; then
  echo; echo "-- venv-agente --"
  # agent/: núcleo só com a biblioteca padrão; o venv traz o cliente Socket.IO (requisitos/agente.in).
  criar_venv "$VENV_AGENTE"
  instalar_lock "$VENV_AGENTE" "${REQUISITOS_DIR}/agente.lock.txt"
  if (( ! VERIFICAR )); then
    "${VENV_AGENTE}/bin/python" -I -c 'import socketio, aiohttp; print("[INFO] venv-agente: python-socketio", socketio.__version__ if hasattr(socketio, "__version__") else "?", "| aiohttp", aiohttp.__version__)'
    registrar_freeze "$VENV_AGENTE"
  fi
fi

# venv-voz só quando pedido explicitamente: ~1 GB (CTranslate2, onnxruntime, PyAV) que
# quem roda sem voz não precisa.
if [[ "$ALVO" == "voz" ]]; then
  echo; echo "-- venv-voz --"
  # agent/accessos_agente/voz/servidor.py: faster-whisper + PyAV + numpy (requisitos/voz.in -> agent/requirements-voz.txt).
  criar_venv "$VENV_VOZ"
  instalar_lock "$VENV_VOZ" "${REQUISITOS_DIR}/voz.lock.txt"
  if (( ! VERIFICAR )); then
    "${VENV_VOZ}/bin/python" -I -c 'import faster_whisper, av, numpy; print("[INFO] venv-voz: faster-whisper", faster_whisper.__version__, "| av", av.__version__, "| numpy", numpy.__version__)'
    registrar_freeze "$VENV_VOZ"
  fi
fi

# ---------------------------------------------------------------------------
# 4. Espaço usado e prova de que nada foi para o disco do sistema
# ---------------------------------------------------------------------------
echo
info "Espaço em ${DADOS}:"
du -sh "${N_FERRAMENTAS}" "${N_PYTHON}" "${N_VENVS}"/* "${N_CACHE}/uv" "${N_CACHE}/pip" 2>/dev/null | sed 's/^/        /'
info "Total de ${DADOS}: $(du -sh "$DADOS" 2>/dev/null | awk '{print $1}') | livres no disco de dados: $(livre_gb "$DADOS") GB"
RAIZ_DEPOIS_MB="$(usado_raiz_mb)"
info "Disco do sistema (/): usado variou $(( RAIZ_DEPOIS_MB - RAIZ_ANTES_MB )) MB durante a instalação (inclui o log da produção, que cresce ~2,5 GB/h)."
vaz="$(verificar_vazamentos)"
if [[ -n "$vaz" ]]; then
  aviso "Caches no disco do sistema alterados depois da preparação de ${DADOS} (confira se foi o assistente):"
  printf '        %s\n' "$vaz"
else
  ok "Nenhum cache conhecido no disco do sistema (~/.cache, ~/.local, ~/.nv, ~/.triton, /tmp) foi alterado."
fi
ok "Instalação do modo nativo concluída. Próximo passo: deploy/nativo/baixar_modelo.sh"
