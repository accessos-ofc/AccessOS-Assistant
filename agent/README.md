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
| `executor.py` | Interface `ExecutorDeFerramentas.executar_lote`, o `ExecutorSimulado` (eval/mock_backend) e o `ExecutorComLocais` (rodada 4): percorre o lote na ordem, manda os trechos remotos ao backend e roda as ferramentas locais (`consultar_ajuda`) na hora, relatando cada uma com `assistant:tool:local` |
| `ajuda/` | (rodada 4) `consultar_ajuda` local: carga do corpus `shared/ajuda/` com conferência do `MANIFESTO`, BM25 com normalização PT-BR (acentos, stopwords, sinônimos, prefixo de 5 letras), cartões de tela com o caminho do menu do usuário, disponibilidade pelo menu do pedido, `link_ajuda` e a porta de `neutralizarMarcadores`. Só biblioteca padrão |
| `voz/` | Voz, fase 1 (só transcrição, PROTOCOLO_AGENTE.md §11): `servidor.py` (processo separado de STT com faster-whisper, só unix socket 0600), `decodificar.py` (PyAV em memória para PCM 16 kHz mono, até 35 s), `protocolo.py` (quadro do socket), `cliente.py` (cliente asyncio usado pelo transporte). Fase 3: `falavel.py` (resposta em texto falável para o TTS: sem fontes, links e documentos, números, horários, datas e placas por extenso; léxico em `fala_lexico.json`, casos de ouro em `testes/dados/fala_casos.json`), `servidor_fala.py` (processo separado de TTS, principal ou reserva, só unix socket 0600, PCM em quadros, cancelamento por fechamento da conexão), `motores/` (adaptadores `kokoro_gpu` e `kokoro` — voz de produção pf_dora, GPU e CPU —, `qwen`, `pocket`, `piper` e `falso`), `cliente_fala.py` (cliente asyncio usado pelo transporte). Só biblioteca padrão fora dos servidores |
| `transporte.py` | Cliente Socket.IO: `hello` (com `recursos: ["ferramentas", "ajuda"]`, mais `"voz"` com o STT no ar e `"fala"` com um servidor de fala no ar, e o sha256 do corpus), heartbeat (10 s), saúde do vLLM (30 s), `assistant:pergunta` (ack em 5 s, `OCUPADO`/`PAYLOAD_INVALIDO`), `tool:call`/`tool:result`, `tool:local`, deltas agrupados (~40 caracteres ou 100 ms, `seq` contínuo), `resposta` (com `link_ajuda`), `erro`, `cancelar`, reconexão com backoff 1 → 30 s |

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
| `ASSISTANT_WIKI_BASE_URL` / `ASSISTANT_APPS_DOMINIO` | `https://wikia.acessos.cloud` / `acessos.cloud` (só sem `ajuda` no ack do `hello`) |
| `STT_HABILITADO` | 0 (1 = declara `voz` no `hello` quando o STT responde) |
| `STT_SOCKET` | `ASSISTANT_DATA_DIR/run/voz/stt.sock` |
| `STT_TIMEOUT_S` / `STT_MAX_SIMULTANEAS` / `STT_FILA` / `STT_SAUDE_S` | 20 / 1 / 2 / 15 |
| `STT_MODELO` / `STT_DEVICE` / `STT_COMPUTE_TYPE` / `STT_THREADS` (servidor de STT) | `large-v3-turbo` / `cpu` / `int8` (cpu) ou `int8_float16` (cuda) / 4 |
| `FALA_HABILITADO` | 0 (1 = declara `fala` no `hello` quando o principal ou o reserva responde ao `saude`) |
| `FALA_SOCKET` / `FALA_SOCKET_RESERVA` | `ASSISTANT_DATA_DIR/run/voz/fala.sock` / `.../fala-reserva.sock` |
| `FALA_TIMEOUT_S` / `FALA_SIMULTANEAS` / `FALA_FILA` / `FALA_ESPERA_S` / `FALA_SAUDE_S` | 40 / 1 / 2 / 1.5 / 15 |
| `FALA_MAX_CHARS` / `FALA_LEXICO` | 450 / `fala_lexico.json` do pacote |
| `FALA_MOTOR_PRINCIPAL` / `FALA_MOTOR_RESERVA` (servidores de fala) | `qwen` / `pocket` (ver `deploy/.env.example`) |

## Rodada 4: ferramentas por pedido e ajuda local

Os dois recursos só valem quando aparecem no `hello` do agente **e** no ack do backend
(PROTOCOLO_AGENTE.md §3.4):

- **`ferramentas`** (§3.10): o modelo recebe só os schemas de `assistant:pergunta.ferramentas`, na
  ordem de `shared/tools.json`. Lista ausente ou inválida = todas (só custa tokens; não é controle
  de acesso: o backend confere cada chamada).
- **`ajuda`** (§3.9): `consultar_ajuda` roda no agente sobre `shared/ajuda/` (gerado por
  `make ajuda-corpus`, ver `tools/ajuda/README.md`) e é relatada com `assistant:tool:local`, na
  ordem do lote. A disponibilidade das telas vem de `assistant:pergunta.ajuda.menu`. A resposta
  leva `link_ajuda`, escolhido entre os itens disponíveis; o `link_tela` da ajuda só vale sem
  link de ferramenta de dados. Corpus ausente ou com hash diferente do `MANIFESTO` = a ferramenta
  responde `INDISPONIVEL`. Sem o recurso, a chamada vai ao backend como as outras e volta
  `PARAMETRO_INVALIDO` ("Ferramenta local.").

## Voz, fase 1: só transcrição

O PWA grava, o backend junta os pedaços em memória e manda um `assistant:voice:audio` ao agente;
o agente transcreve no STT local e devolve `assistant:voice:transcript` (ou
`assistant:voice:error`). O texto volta editável ao PWA e só vira pergunta quando o usuário toca
em Enviar. TTS é a fase 2. Detalhes: PROTOCOLO_AGENTE.md §11.

- `voz` vai no `hello` só com `STT_HABILITADO=1` e o health do STT ok (conferido antes de cada
  `hello`); só vale se voltar no ack. STT que cai depois: `STT_INDISPONIVEL` até voltar.
- Até `STT_MAX_SIMULTANEAS` transcrições e `STT_FILA` esperando (fila cheia: `STT_INDISPONIVEL`),
  prazo `STT_TIMEOUT_S` (`STT_TIMEOUT`); MIME fora da lista ou áudio vazio/maior que 1 MiB:
  `AUDIO_INVALIDO`; texto em branco: `TRANSCRICAO_VAZIA`. Tudo assíncrono, sem bloquear o laço.
- Pedido que o agente abandona (prazo, queda do backend) enquanto espera na fila do STT é
  descartado pelo servidor sem transcrever, e a vaga da fila volta na hora.
- Servidor: `python -m accessos_agente.voz.servidor` (venv-voz, `requirements-voz.txt`),
  `python -m accessos_agente.voz.servidor saude` para conferir. Sobe com
  `deploy/nativo/subir_voz.sh` (RUNBOOK N12).
- Áudio nunca em disco nem em log; texto transcrito nunca em log (nem no agente, nem no STT).

## Fala (fase 3)

Depois de uma resposta a pergunta ditada, o PWA pede a fala; o backend manda ao agente o texto
final validado em `assistant:voice:synthesize`. O agente o reescreve com `falavel()`, sintetiza no
servidor de fala local e devolve PCM s16le mono em `assistant:voice:speech:start/chunk/end` (ou
`speech:error`). Detalhes: PROTOCOLO_AGENTE.md §12.

- `fala` vai no `hello` só com `FALA_HABILITADO=1` e o `saude` do principal ou do reserva ok
  (conferido antes de cada `hello`); só vale se voltar no ack.
- Escolha por fala: vaga do principal por até `FALA_ESPERA_S`; sem vaga, o reserva. Cabeçalho e 1º
  PCM em até 3 s por servidor; falha antes do 1º pedaço emitido tenta o reserva uma vez (a troca é
  invisível: o `start` só sai junto do 1º `chunk`); depois dele, `TTS_INDISPONIVEL` sem repetir.
- Pedaços: o 1º com ≥ 0,2 s de áudio (ou o que houver no fim), os outros com 32 KiB; corte em 35 s
  com `end` normal. `synthesize:cancel` e a queda da conexão fecham a conexão com o servidor de
  fala, que para a geração no meio da frase; nada mais é emitido.
- Códigos: `TEXTO_VAZIO`, `TTS_OCUPADO` (fila do agente cheia, ou principal sem vaga e reserva
  ocupado), `TTS_INDISPONIVEL`, `TTS_TIMEOUT` (`FALA_TIMEOUT_S`) e `FALA_INVALIDA`.
- Servidores: `python -m accessos_agente.voz.servidor_fala servir --papel principal|reserva`
  (venv-fala-<motor>), `... saude --papel ...` para conferir. Sobem com
  `deploy/nativo/subir_fala.sh` (RUNBOOK N13). Texto e áudio nunca em disco nem em log.

## Operação

```bash
deploy/nativo/instalar.sh agente        # venv-agente (uma vez)
deploy/nativo/subir_agente.sh           # sobe em segundo plano; espera o "hello aceito"
deploy/nativo/subir_agente.sh --recriar # depois de mudar o .env
deploy/nativo/parar_agente.sh
deploy/nativo/instalar.sh voz           # venv-voz (só com voz)
deploy/nativo/subir_voz.sh              # STT antes do agente; depois subir_agente.sh --recriar
deploy/nativo/parar_voz.sh
deploy/nativo/subir_fala.sh reserva     # fala antes do agente (FALA_HABILITADO=1); depois o principal
deploy/nativo/subir_fala.sh principal   # e subir_agente.sh --recriar
deploy/nativo/parar_fala.sh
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
$PY -m unittest testes.test_nucleo testes.test_ajuda testes.test_transporte testes.test_voz testes.test_falavel testes.test_fala   # vLLM, backend, STT e TTS falsos, sem GPU
$PY -m accessos_agente saude                                  # vLLM real, modelo e hashes do contrato
$PY -m accessos_agente perguntar "Quantas vezes a placa RVK3B17 passou hoje?"
$PY testes/avaliar_agente.py --rotulo agente-socket-v2       # 171 perguntas pelo caminho completo
```

Fala ponta a ponta (§12), entre processos: o backend real (Socket.IO), este agente com o vLLM falso
e os dois servidores de fala com o motor falso (`testes/e2e_fala.py`), e o código de produção do PWA
(`scripts/qa/assistant-fala-e2e.ts`). Roda a partir do backend; sem as duas variáveis o teste é pulado:

```bash
cd <backend> && ASSISTANT_E2E_AGENTE_DIR=<este repo>/agent ASSISTANT_E2E_PWA_DIR=<pwa> \
  npx jest src/module/assistant/assistant-fala.e2e-agente.spec.ts
```

- `testes/test_ajuda.py`: corpus (hash, allowlist, sem segredo), busca, disponibilidade pelo menu,
  `tela_atual`, links, neutralização, recall@3 de `eval/busca` e o gerador (`--verificar` contra
  `AccessOS-infra`, quando o repositório está ao lado).
- `testes/test_voz.py`: `voz` no hello com e sem STT, backend sem voz, handler de
  `assistant:voice:audio` (sucesso, erros do STT, timeout, áudio inválido, fila cheia, STT que cai
  e volta, queda do backend), servidor de STT (health, socket 0600, limites, fila, buffers zerados,
  `MotorWhisper` com decodificação mockada) e log sem texto nem áudio. Não precisa de
  faster-whisper nem de av; a decodificação real com PyAV roda só quando `av` e `numpy` estão
  instalados (venv-voz) e é pulada fora dele.
- `testes/test_fala.py`: enquadramento pcm, servidor de fala com o motor falso (`saude` antes e
  depois do aquecimento, socket 0600, pedido fora do contrato, ocupado, erros do motor, quadros
  pares, teto, cliente que fecha no meio e o motor para), cliente contra servidor roteirizado, e
  agente + backend falso + dois servidores: `fala` no hello, ordem e tamanho dos pedaços, reserva
  (principal ocupado, fora, lento ou falhando antes do 1º pedaço), sem nova tentativa depois dele,
  `TEXTO_VAZIO`, `FALA_INVALIDA`, `TTS_OCUPADO`, `TTS_TIMEOUT`, corte em 35 s, cancelamento, queda
  do backend e o canário (nenhum texto nem áudio em log).
- `testes/backend_falso.py`: o lado `/assistant` do backend em python-socketio
  (token, recusa de `Origin`, hashes do contrato, `recursos`, recusas de `tool:call` e
  `tool:local`, `seq` dos deltas, filtro de `fontes`/`link_tela`/`link_ajuda`), executando as ferramentas no
  `eval/mock_backend` com a string crua. Também roda sozinho:
  `ASSISTANT_AGENT_TOKEN=... $PY testes/backend_falso.py --porta 8765`.
- `testes/avaliar_agente.py`: backend falso → agente → vLLM real, pontuado com as
  funções de `eval/run_eval.py`.
