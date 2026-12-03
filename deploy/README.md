# deploy

Servidor de inferência do assistente: vLLM v0.34.0 com Qwen3.5-9B (FP8 online
sobre BF16) e adaptador LoRA opcional, isolado em uma GPU fixada por UUID,
CPU no nó NUMA1 e porta só em `127.0.0.1:8000`.

Comece pelo [RUNBOOK.md](RUNBOOK.md). Em resumo:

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
