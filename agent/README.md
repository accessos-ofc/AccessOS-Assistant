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
| `voz/` | Voz, fase 1 (só transcrição, PROTOCOLO_AGENTE.md §11): `servidor.py` (processo separado de STT com faster-whisper, só unix socket 0600), `decodificar.py` (PyAV em memória para PCM 16 kHz mono, até 35 s), `protocolo.py` (quadro do socket), `cliente.py` (cliente asyncio usado pelo transporte). Só biblioteca padrão fora do servidor |
| `transporte.py` | Cliente Socket.IO: `hello` (com `recursos: ["voz"]` só quando o STT está no ar; sem ele, o `hello` da rodada 3), heartbeat (10 s), saúde do vLLM (30 s), `assistant:pergunta` (ack em 5 s, `OCUPADO`/`PAYLOAD_INVALIDO`), `tool:call`/`tool:result`, deltas agrupados (~40 caracteres ou 100 ms, `seq` contínuo), `resposta`, `erro`, `cancelar`, `assistant:voice:audio` → `transcript`/`error`, reconexão com backoff 1 → 30 s |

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
| `STT_HABILITADO` | 0 (1 = declara `voz` no `hello` quando o STT responde) |
| `STT_SOCKET` | `ASSISTANT_DATA_DIR/run/voz/stt.sock` |
| `STT_TIMEOUT_S` / `STT_MAX_SIMULTANEAS` / `STT_FILA` / `STT_SAUDE_S` | 20 / 1 / 2 / 15 |
| `STT_MODELO` / `STT_DEVICE` / `STT_COMPUTE_TYPE` / `STT_THREADS` (servidor de STT) | `large-v3-turbo` / `cpu` / `int8` (cpu) ou `int8_float16` (cuda) / 4 |

## Voz, fase 1: só transcrição

O PWA grava, o backend junta os pedaços em memória e manda um `assistant:voice:audio` ao agente;
o agente transcreve no STT local e devolve `assistant:voice:transcript` (ou
`assistant:voice:error`). O texto volta editável ao PWA e só vira pergunta quando o usuário toca
em Enviar. TTS é a fase 2. Detalhes: PROTOCOLO_AGENTE.md §11.

- `recursos: ["voz"]` vai no `hello` só com `STT_HABILITADO=1` e o health do STT ok (conferido
  antes de cada `hello`); sem isso o `hello` é exatamente o da rodada 3, sem o campo. A voz só vale
  se `voz` voltar em `recursos` no ack; ack sem `recursos` (backend sem voz) = voz desligada e o
  resto igual. O backend da rodada 3 sem voz recusa o campo (`PAYLOAD_INVALIDO`): o agente reconecta
  uma vez com o `hello` da rodada 3 e segue sem voz (texto normal) até ser reiniciado. Suba o
  backend com voz antes de ligar `STT_HABILITADO=1`. STT que cai depois: `STT_INDISPONIVEL` até voltar.
- Até `STT_MAX_SIMULTANEAS` transcrições e `STT_FILA` esperando (fila cheia: `STT_INDISPONIVEL`),
  prazo `STT_TIMEOUT_S` (`STT_TIMEOUT`); MIME fora da lista ou áudio vazio/maior que 1 MiB:
  `AUDIO_INVALIDO`; texto em branco: `TRANSCRICAO_VAZIA`. Tudo assíncrono, sem bloquear o laço.
- Pedido que o agente abandona (prazo, queda do backend) enquanto espera na fila do STT é
  descartado pelo servidor sem transcrever, e a vaga da fila volta na hora.
- Servidor: `python -m accessos_agente.voz.servidor` (venv-voz, `requirements-voz.txt`),
  `python -m accessos_agente.voz.servidor saude` para conferir. Sobe com
  `deploy/nativo/subir_voz.sh` (RUNBOOK N12).
- Áudio nunca em disco nem em log; texto transcrito nunca em log (nem no agente, nem no STT).

## Operação

```bash
deploy/nativo/instalar.sh agente        # venv-agente (uma vez)
deploy/nativo/subir_agente.sh           # sobe em segundo plano; espera o "hello aceito"
deploy/nativo/subir_agente.sh --recriar # depois de mudar o .env
deploy/nativo/parar_agente.sh
deploy/nativo/instalar.sh voz           # venv-voz (só com voz)
deploy/nativo/subir_voz.sh              # STT antes do agente; depois subir_agente.sh --recriar
deploy/nativo/parar_voz.sh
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
$PY -m unittest testes.test_nucleo testes.test_transporte testes.test_voz   # vLLM, backend e STT falsos, sem GPU
$PY -m accessos_agente saude                                  # vLLM real, modelo e hashes do contrato
$PY -m accessos_agente perguntar "Quantas vezes a placa RVK3B17 passou hoje?"
$PY testes/avaliar_agente.py --rotulo agente-socket-v2       # 171 perguntas pelo caminho completo
```

- `testes/test_voz.py`: `recursos: ["voz"]` no hello só com o STT no ar (sem ele, o `hello` exato da
  rodada 3), backend sem voz (ack sem `recursos` ou backend r3 que recusa o campo), handler de
  `assistant:voice:audio` (sucesso, erros do STT, timeout, áudio inválido, fila cheia, STT que cai
  e volta, queda do backend), servidor de STT (health, socket 0600, limites, fila, buffers zerados,
  `MotorWhisper` com decodificação mockada) e log sem texto nem áudio. Não precisa de
  faster-whisper nem de av; a decodificação real com PyAV roda só quando `av` e `numpy` estão
  instalados (venv-voz) e é pulada fora dele.
- `testes/backend_falso.py`: o lado `/assistant` do backend em python-socketio
  (token, recusa de `Origin`, hashes do contrato, `recursos` da voz, recusas de `tool:call`, `seq` dos
  deltas, filtro de `fontes`/`link_tela`), executando as ferramentas no
  `eval/mock_backend` com a string crua. Também roda sozinho:
  `ASSISTANT_AGENT_TOKEN=... $PY testes/backend_falso.py --porta 8765`.
- `testes/avaliar_agente.py`: backend falso → agente → vLLM real, pontuado com as
  funções de `eval/run_eval.py`.
