# deploy

Servidor de inferência do assistente: vLLM v0.34.0 com Qwen3.5-9B (FP8 online
sobre BF16) e adaptador LoRA opcional, isolado em uma GPU fixada por UUID,
CPU no nó NUMA1 e porta só em `127.0.0.1:8000`.

Comece pelo [RUNBOOK.md](RUNBOOK.md). Dois modos (`MODO_EXECUCAO` no `.env`):

**Nativo (padrão)**: sem Docker e sem sudo, tudo em venvs dentro do disco de
dados (`/srv/dados`); ver [nativo/README.md](nativo/README.md).

```bash
cp deploy/.env.example deploy/.env && chmod 600 deploy/.env   # UUIDs, GPU_PROIBIDA_UUID, BASE_MODEL_REVISION
deploy/nativo/instalar.sh                # uv fixado + Python 3.12 + venvs com hash, em ASSISTANT_DATA_DIR
deploy/scripts/preflight.sh tudo         # somente leitura
deploy/nativo/baixar_modelo.sh
deploy/nativo/subir_vllm.sh              # preflight + guarda de GPU por PID + vigia
deploy/scripts/smoke_test.sh
deploy/nativo/status.sh
deploy/nativo/parar_vllm.sh              # (treino: deploy/nativo/parar_treino.sh)
```

**Docker (alternativa)**, com `MODO_EXECUCAO=docker`:

```bash
cp .env.example .env && chmod 600 .env   # preencher UUIDs (nvidia-smi -L, nunca a GPU 0), GPU_PROIBIDA_UUID e caminhos
./scripts/preparar_dados.sh              # cria ASSISTANT_DATA_DIR com validação de caminho
./scripts/preflight.sh                   # somente leitura
docker compose -p accessos-assistant --env-file .env pull vllm
./scripts/download_model.sh              # container sem GPU
./scripts/subir.sh                       # preflight + up + conferência da GPU (único caminho de subida)
./scripts/smoke_test.sh
./scripts/subir.sh --recriar             # depois de editar o .env (adaptador, variante, rollback)
docker compose -p accessos-assistant down
```
