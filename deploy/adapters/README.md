# adapters/

Adaptadores LoRA servidos pelo vLLM, um diretório por versão, montados em
`/adapters` (somente leitura) no container:

```
adapters/
  v1/
    adapter_config.json
    adapter_model.safetensors
    TREINO.md        # opcional: revisão da base, commit do dataset, hiperparâmetros, métricas de eval/
  v2/
    ...
```

- O serviço carrega `adapters/$LORA_ADAPTER_VERSION` com o nome `$LORA_NAME`
  (ver `.env`). Sem `adapter_config.json`, sobe só o modelo base.
- Nunca sobrescreva uma versão: crie `v2`, `v3`... O rollback é voltar
  `LORA_ADAPTER_VERSION` para a versão anterior.
- Os pesos (`*.safetensors`) estão no `.gitignore` e não vão para o Git.
- Os adaptadores são treinados só com dados sintéticos (ver `training/`).
