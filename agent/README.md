# agent/ — agente do AccessOS Assistant

Serviço que recebe a pergunta do backend do AccessOS, conversa com o modelo
servido pelo vLLM (LoRA `accessos-lora-v2`) e pede ao backend cada ferramenta,
que roda com a identidade e as permissões do usuário. O agente **não usa GPU**,
**não abre porta** e **não acessa dados**: só orquestra. Protocolo:
[`docs/PROTOCOLO_AGENTE.md`](../docs/PROTOCOLO_AGENTE.md).

```
PWA ──/assistant-user──> backend ──/assistant (conexão de SAÍDA do agente)──> agente ──> vLLM (127.0.0.1)
                            ^                                                   │
                            └──── assistant:tool:call / tool:result (somente leitura)
```

## Módulos (`accessos_agente/`)

| Módulo | Papel |
| --- | --- |
| `config.py` | Variáveis de ambiente de §8 do protocolo (`deploy/.env`, fora do Git). Nenhuma URL de produção, token ou host no código |
| `contrato.py` | `shared/tools.json` e `shared/system_prompt.md` preenchido **exatamente** como no treino; SHA-256 de cada arquivo para o `hello` |
| `cliente_vllm.py` | `/v1/chat/completions` com streaming SSE, chamadas montadas dos deltas, `cache_salt`, timeouts de conexão/ociosidade/prazo, cancelamento, `CONTEXTO_LONGO` |
| `orquestrador.py` | `responder()`: até 6 passos, lote de ferramentas por passo com argumentos crus, gate de streaming (só repassa texto depois do 1º caractere não branco sem tool_calls; senão `descartar`), uma nova tentativa em falha do vLLM, prazo, turno devolvido ao backend |
| `executor.py` | Interface `ExecutorDeFerramentas.executar_lote` e o `ExecutorSimulado` (eval/mock_backend) |
| `transporte.py` | Cliente Socket.IO: `hello`, heartbeat (10 s), saúde do vLLM (30 s), `assistant:pergunta` (ack em 5 s, `OCUPADO`/`PAYLOAD_INVALIDO`), `tool:call`/`tool:result`, deltas agrupados (~40 caracteres ou 100 ms, `seq` contínuo), `resposta`, `erro`, `cancelar`, reconexão com backoff 1 → 30 s |

O núcleo (`config`, `contrato`, `cliente_vllm`, `orquestrador`, `executor`) usa só a
biblioteca padrão. `transporte` precisa do `venv-agente` (python-socketio 5.x,
`deploy/nativo/requisitos/agente.lock.txt`, instalado por hash).

Log: só os 8 primeiros caracteres do `requestId`, nomes de ferramenta, tempos e
códigos. Nunca pergunta, argumentos, resultados ou resposta.

## Configuração (`deploy/.env`)

| Variável | Padrão |
| --- | --- |
| `ASSISTANT_BACKEND_URL` | — (obrigatória; `wss://<host do backend>`, o agente acrescenta `/assistant`) |
| `ASSISTANT_AGENT_TOKEN` | — (obrigatória, ≥ 32 caracteres, o mesmo do backend) |
| `ASSISTANT_TLS_CA_FILE` | vazio (CA extra para certificado interno) |
| `VLLM_BASE_URL` | `http://127.0.0.1:${VLLM_HOST_PORT}/v1` |
| `VLLM_MODEL` | `LORA_NAME` |
| `ASSISTANT_MAX_CONCORRENCIA` | 4 (anunciado no `hello`) |
| `ASSISTANT_MAX_PASSOS` / `ASSISTANT_MAX_TOKENS` / `ASSISTANT_TEMPERATURA` | 6 / 1024 / 0 |

## Operação

```bash
deploy/nativo/instalar.sh agente        # venv-agente (uma vez)
deploy/nativo/subir_agente.sh           # sobe em segundo plano; espera o "hello aceito"
deploy/nativo/subir_agente.sh --recriar # depois de mudar o .env
deploy/nativo/parar_agente.sh
```

`subir_agente.sh` confere o vLLM e o modelo antes, lança com `CUDA_VISIBLE_DEVICES`
vazio nas CPUs do NUMA1, e no fim prova por PID que nenhum processo do agente
está em GPU nem escuta porta. Log em `ASSISTANT_DATA_DIR/logs/agente.log`.
Saída 3 do processo = `hello` recusado (ex.: `CONTRATO_DIVERGENTE`), não adianta
reconectar: atualize o contrato no backend ou no agente.

## Testes

```bash
cd agent
PY=/srv/dados/accessos-assistant/venvs/venv-agente/bin/python
$PY -m unittest testes.test_nucleo testes.test_transporte   # vLLM falso + backend falso, sem GPU
$PY -m accessos_agente saude                                  # vLLM real, modelo e hashes do contrato
$PY -m accessos_agente perguntar "Quantas vezes a placa RVK3B17 passou hoje?"
$PY testes/avaliar_agente.py --rotulo agente-socket-v2       # 147 perguntas pelo caminho completo
```

- `testes/backend_falso.py`: o lado `/assistant` do backend em python-socketio
  (token, recusa de `Origin`, hashes do contrato, recusas de `tool:call`, `seq` dos
  deltas, filtro de `fontes`/`link_tela`), executando as ferramentas no
  `eval/mock_backend` com a string crua. Também roda sozinho:
  `ASSISTANT_AGENT_TOKEN=... $PY testes/backend_falso.py --porta 8765`.
- `testes/avaliar_agente.py`: backend falso → agente → vLLM real, pontuado com as
  funções de `eval/run_eval.py`.
