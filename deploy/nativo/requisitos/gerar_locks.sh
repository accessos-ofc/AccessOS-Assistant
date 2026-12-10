#!/usr/bin/env bash
# Regenera os locks com hash dos venvs do modo nativo a partir dos *.in.
# Só para quem for ATUALIZAR versões (o servidor instala a partir dos locks
# versionados, com --require-hashes). Pode rodar em qualquer máquina com o uv
# fixado (NATIVO_UV_VERSION); não instala nada, só resolve.
#
#   deploy/nativo/requisitos/gerar_locks.sh            # usa "uv" do PATH
#   UV=/caminho/para/uv deploy/nativo/requisitos/gerar_locks.sh
#
# Plataforma alvo fixa: Linux x86_64 manylinux_2_28 (Ubuntu 22.04 tem glibc 2.35),
# Python 3.12. Índice: só o PyPI (o torch 2.14.0 do PyPI é o build CUDA 13.0).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
UV="${UV:-uv}"
for nome in vllm treino ferramentas agente voz; do
  "$UV" pip compile "${nome}.in" --no-config \
    --python-version 3.12 --python-platform x86_64-manylinux_2_28 \
    --index-url https://pypi.org/simple --generate-hashes \
    --custom-compile-command "deploy/nativo/requisitos/gerar_locks.sh" \
    -o "${nome}.lock.txt"
done
echo "Locks atualizados: vllm.lock.txt, treino.lock.txt, ferramentas.lock.txt, agente.lock.txt e voz.lock.txt. Revise o diff (versões de torch/vllm/unsloth) antes de versionar."
