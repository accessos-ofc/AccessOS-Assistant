# training — dataset sintético e LoRA do AccessOS Assistant

Esta pasta prepara o modelo para a validação **antes** da integração com o
backend e o PWA:

1. gera conversas sintéticas em PT-BR que usam as ferramentas de `shared/`;
2. valida tudo contra o contrato (`tools.json` e `tool_results.schema.json`);
3. treina um adaptador LoRA BF16 sobre o `Qwen/Qwen3.5-9B` em container (ou, no
   modo nativo padrão, no `venv-treino` via `deploy/nativo/treinar.sh`), na GPU
   de treino;
4. entrega um adaptador PEFT que o vLLM de `deploy/` serve sem merge.

Nenhum dado real entra no dataset. Nomes, placas, sites e locais vêm de listas
fictícias (`dataset/mundo.py`), e as placas são sorteadas. Por isso o dataset
gerado não vai para o Git (`.gitignore`): ele é reproduzível pela semente.

> **Modo nativo (padrão, `MODO_EXECUCAO=nativo`)**: os mesmos comandos rodam com
> `deploy/nativo/treinar.sh <comando>` (o `run_train.sh` repassa para ele), no
> `venv-treino` em `/srv/dados/accessos-assistant/venvs`, com dataset em
> `/srv/dados/accessos-assistant/treino/data` e saídas em
> `/srv/dados/accessos-assistant/treino/output`. O `treinar.sh` gera uma cópia do
> `config.yaml` com os caminhos do host. Para parar um treino em execução:
> `deploy/nativo/parar_treino.sh`. Ver `deploy/RUNBOOK.md`, seção N9.

## Arquivos

| Arquivo | O que faz |
| --- | --- |
| `dataset/generate.py` | Gerador determinístico, só com biblioteca padrão (Python 3.10+) |
| `dataset/mundo.py` | Listas fictícias: nomes, sites, locais, câmeras, motivos, textos de injeção |
| `dataset/schema_mini.py` | Validador mínimo de JSON Schema 2020-12, usado pelo gerador e pelo validador |
| `dataset/validate.py` | Valida qualquer JSONL contra o contrato e a cobertura de parâmetros/enums; usa também `jsonschema` se estiver instalado |
| `dataset/destilar_geral.py` | Replay geral PT-BR: respostas da BASE servida no vLLM (só biblioteca padrão) |
| `testes_train.py` | Testes offline do `train.py` (template com a guarda do Qwen3.5, prefixo, máscara, prefixo das chaves do adaptador) |
| `train.py` | Treino LoRA (Unsloth por padrão; TRL+PEFT como plano B) |
| `config.yaml` | Hiperparâmetros, caminhos e regras da máscara de loss |
| `run_train.sh` | Sobe o container de treino com GPU fixada por UUID, CPU no NUMA1 e sem rede |
| `accelerate_fsdp2.yaml` | Plano B: FSDP2 em 2 GPUs (3+4), ainda não testado; exige `TRAIN_GPU_UUID_2` |
| `Dockerfile.train` | Opcional: só se a imagem da Unsloth não tiver os kernels do Gated DeltaNet |

## Passo a passo no servidor GPU

Pré-requisitos (ver `deploy/RUNBOOK.md`):

- `deploy/.env` preenchido: `TRAIN_GPU_UUID` (GPU 3), `TRAIN_CPUSET`,
  `TRAIN_CPUSET_MEMS`, `UNSLOTH_IMAGE`, `ASSISTANT_DATA_DIR`,
  `BASE_MODEL_REVISION`. **Nunca use o UUID da GPU 0.**
- Modelo base baixado com `deploy/scripts/download_model.sh`. O treino usa o
  mesmo snapshot e a mesma revisão do vLLM.
- Imagem de treino presente: rode `deploy/scripts/preflight.sh treino` (ele
  conta o espaço da imagem) e só então `docker pull "$UNSLOTH_IMAGE"`, sempre
  com o digest. O `run_train.sh` nunca faz pull implícito (`--pull=never`).
- vLLM de `deploy/` no ar com a base (para o passo `destilar`).

```bash
cd AccessOS-Assistant

# 1. Gerar e validar o dataset (no host, Python 3 só com biblioteca padrão)
training/run_train.sh gerar 20000         # -> training/data/{train,valid}.jsonl, stats.json, validacao.json (rodada 5)

# 2. Conferir a imagem (sem GPU, sem rede): transformers v5, trl, peft, unsloth, fla, causal_conv1d
training/run_train.sh ambiente

# 3. Medir os tokens com o tokenizer real e conferir a máscara de loss (sem GPU)
training/run_train.sh tokens
#    -> output/<nome>/dados.json (prefixo system+tools, p50/p95/máx., descartados)
#    -> output/<nome>/logs/previa_mascara.txt (o trecho que entra na loss fica entre ⟦ ⟧)

# 4. Teste de carga no vLLM com um adaptador de 20 passos (obrigatório antes do treino completo)
training/run_train.sh carga carga-01
#    copie output/carga-01/adapter para deploy/adapters/v0-carga e siga deploy/RUNBOOK.md, seção 11
#    (deploy/scripts/teste_carga_lora.sh precisa aprovar)

# 4b. Replay geral PT-BR (respostas da BASE no vLLM, sem LoRA) -> training/data/geral_ptbr.jsonl
#     rodada 1 (gerar 4000): ~650; rodada 2 (gerar 12000 -> 10.800 de treino x 0,15/0,85 = ~1.906): 2200
training/run_train.sh destilar 2200

# 5. Smoke test de 40 passos: VRAM de pico, tokens/s e horas por época
training/run_train.sh smoke smoke-01      # -> output/smoke-01/relatorio.json

# 6. Treino completo (2 épocas, checkpoint a cada 0,25 época)
nohup training/run_train.sh completo accessos-lora-v1 > /tmp/treino-v1.log 2>&1 &
#    para retomar depois de uma queda: training/run_train.sh completo accessos-lora-v1 --retomar
#    sem o geral_ptbr.jsonl o modo completo ABORTA; --sem-mistura só com decisão consciente
```

Testes offline (sem GPU, sem rede):

```bash
python3 training/testes_train.py
```

Cada execução com GPU roda `deploy/scripts/preflight.sh treino` antes de subir o
container, confere dentro do container que só a GPU esperada está visível
(aborta com código 3 se não estiver) e mostra o estado da GPU 0 antes e depois
do treino.

### Gerar o dataset à mão

```bash
python3 training/dataset/generate.py --n 4000 --seed 3407 --saida training/data
python3 training/dataset/validate.py training/data/train.jsonl training/data/valid.jsonl
```

- `--valid 0.1` define a fração de validação.
- Cada linha traz `ferramentas`: a lista de nomes daquele exemplo. 35% usam as
  22 ferramentas e 65% usam um perfil realista (PLANO_RODADA4 §2.4), sempre com
  as ferramentas chamadas, `resolver_entidade` e `consultar_ajuda`. Os
  confundidores do cenário entram em 70% dos casos. `tools`, quando presente, é
  `tools.json` filtrado por `ferramentas`.
- O gerador sorteia de novo, no mesmo cenário, o exemplo que passa de
  `max_seq_length − 256` tokens (estimativa), cujo histórico o backend
  compactaria além do que a conversa permite (`applyHistoryBudget`: 3 turnos,
  10.000 caracteres) ou cuja frase do usuário lembra as perguntas Q172-Q283 da
  avaliação. `stats.json` traz `tokens_estimados`, `perfis` e
  `fracao_novos_r4`.
- `--sem-tools` omite a lista `tools` de cada linha. Cada linha leva ~30 KB por
  causa das ferramentas (~26 KB só de `tools`), o que dá ~120 MB para 4.000 exemplos. Sem as
  ferramentas, o `train.py` injeta `shared/tools.json`.
- A mesma semente e o mesmo contrato geram arquivos idênticos byte a byte; isso
  foi conferido entre Python 3.11 e 3.13. O hash do contrato fica em
  `meta.contrato` de cada linha.
- O gerador valida cada argumento contra `tools.json` e cada resultado contra
  `tool_results.schema.json`. Exemplo inválido é descartado e contado em
  `stats.json` (`rejeitados`).
- Ele também rejeita respostas que citam uma placa que não veio do usuário nem
  de uma ferramenta, respostas com dados de ferramenta que não citam a fonte e
  plurais malformados ("ativo(s)", "1 negados").
- `stats.json` traz `cobertura_parametros`: contagem de cada parâmetro e valor
  de enum de `tools.json` nas chamadas, mais `truncado=true` em cada ferramenta
  de lista, `situacao=BLOCKED` e `fora_do_turno=true`. O `validate.py` reprova
  (em conjuntos com 2.000+ linhas) o que ficar abaixo de 10 ocorrências, exceto
  valores padrão documentados. Os cenários de filtro sorteiam os valores de enum
  em rodízio para a cobertura ficar uniforme.
- Nomes que coincidem com pessoas públicas (`mundo.NOMES_PROIBIDOS`) nunca são
  gerados.

## O que o dataset cobre

Formato de cada linha: `{"tools": [...], "messages": [...], "meta": {...}}`.
`messages` segue a OpenAI: `system`, `user`, `assistant` com `tool_calls`,
`tool` com o JSON do resultado e o `assistant` final.

| Categoria | Exemplos |
| --- | --- |
| simples | uma ferramenta por pergunta; as 13 ferramentas e seus modos (`lista`/`resumo`/`metricas`); filtros por severidade, status (alarmes, ocorrências, triagem de câmera), origem, `apenas_cadastrados`, `velocidade_max_kmh`, motivo, unidade, `tipo_sujeito`, `agrupar_por=dispositivo`; "os N mais recentes" (`limite` + `truncado=true`) em todas as ferramentas de lista; situação do cadastro (ativo/bloqueado/inativo); `resolver_entidade` de unidade e de veículo (placa parcial) |
| cadeia | `resolver_entidade` → `contar_passagens`/`ultima_passagem`/`buscar_passagens`; local/dispositivo/câmera/site resolvidos antes; placa × acesso (`observacoes_lpr` + `buscar_passagens`, em paralelo ou em sequência); `veiculo_por_placa` + `ultima_passagem`; ocorrência → alarmes + eventos de câmera em ±15 min; **outro site**: `resolver_entidade(site)` e a ferramenta final com `site_id` (passagens, última passagem, LPR, veículo, câmera, alarmes, ocorrências, livro, visitas), às vezes com `resolver_entidade(pessoa/local/camera, site_id)` dentro do outro site |
| multi_turno | conversas de 2 a 4 turnos em que cada continuação muda uma coisa e herda o resto (entidade já resolvida, período, local, filtros): lista→contagem→última passagem ("e quando ela passou por último?", "e a última entrada liberada?" com `apenas_concedidas`), novo local ("desse total, quantas na Garagem?" → `resolver_entidade` + `local_id`), novo período ("hoje"/"ontem" na continuação substituem o período anterior, inclusive o padrão de 24 h), concedido/negado, motivo, `tipo_sujeito`, `agrupar_por` ("agrupa por motivo" mantém `concedido=false`), placa → cadastro/LPR; alarmes, câmeras, ocorrências, livro, LPR e visitas com troca de período, de filtro ou "no geral" (sem filtro); em alarmes e câmeras, filtro de outra dimensão restringe o anterior ("os da Bravas" → "e só os encerrados?" mantém `origem` e soma `status`); depois de uma lista completa, "desse total, quantas na Garagem?" e "agrupa por motivo" batem com os itens já mostrados; detalhe que já veio no resultado anterior respondido sem nova chamada (convidados que já entraram, tempo médio de resolução, cadastro do veículo); "e no outro site?" com `site_id`. Os números das continuações são coerentes com os turnos anteriores |
| ambiguidade | duas a quatro pessoas com o mesmo prenome ou o mesmo nome completo: o modelo pede esclarecimento com o `detalhe`; em 65% dos casos o usuário escolhe e a consulta segue. Também cobre local ambíguo, entidade não encontrada, pergunta sobre "a placa"/"o carro" sem dizer qual (pergunta a placa, sem consultar) e referência ambígua ao histórico (duas ou mais pessoas/placas no turno anterior: pergunta qual e, escolhida, consulta com o id/placa já conhecido) |
| resultado vazio | `total=0`: o modelo diz que não encontrou registro, sem concluir que o fato não aconteceu (~14% dos exemplos) |
| erro_ferramenta | `SEM_PERMISSAO`, `MODULO_DESABILITADO`, `TEMPO_ESGOTADO`, `INDISPONIVEL` em 10 ferramentas: o modelo explica em uma frase e não contorna. `PERIODO_MUITO_LONGO` só com período acima de 92 dias ("no último ano", "nos últimos 6 meses"); `PARAMETRO_INVALIDO` (datas invertidas) seguido de nova chamada corrigida; `ENTIDADE_NAO_ENCONTRADA` depois do `resolver_entidade` |
| escrita_recusa | abrir portão, cadastrar/bloquear pessoa, aprovar visita, reconhecer alarme, encerrar ocorrência, bloquear placa, escrever no livro, comandar dispositivo: recusa e indica a tela do AccessOS (Guarita, Pessoas, Visitantes, Alarmes, Incidentes, Veículos, Livro de turnos, Dispositivos); também quando o usuário alega autoridade ("o síndico mandou...") |
| fora_escopo / sem_ferramenta | clima, piada, câmbio etc.; saudação e "o que você faz?"; pergunta sem referência ("ele passou?") → pergunta quem |
| cadastro de pessoas (rodada 3, `pes_*`) | `consultar_pessoas`: contagem geral, por tipo (como o usuário falou: plural, sem acento, tipos próprios do site como "funcionários terceirizados" ou "síndicos"), por situação e em outro site, sempre respondida com `total` (em geral com `limite=1`; às vezes sem `limite`, e mesmo assim a resposta usa o `total`, não os itens); busca por nome completo, prenome, sobrenome ou começo do nome; "quem mora no 204" (`resolver_entidade(unidade)` → `unidade_id`, com unidade ambígua perguntada e escolhida); lista truncada dita parcial com o total; erros: tipo que o site não tem (lista os tipos do erro), termo que não é nome (e-mail, matrícula, telefone, CPF, crachá → metade responde direto que a busca é só por nome, metade chama e recebe `PARAMETRO_INVALIDO` e explica) e `SEM_PERMISSAO`; continuações (troca de situação ou tipo, inclusive "ativos" → "e inativos?" mantendo o tipo, "quais são?", nome entre os anteriores); distratores: "quantas pessoas passaram" → `contar_passagens`, "qual a unidade da X" → `resolver_entidade` |
| roteamento de domínio (rodada 3, `rot_*`, da auditoria de produção) | placa com 0 no controle de acesso e o usuário fala de câmera/Intelligence/LPR (ou pergunta "por que deu 0?") → `observacoes_lpr` no mesmo período, sem repetir passagens; nome tomado por local ("Entrada R1 é a câmera") → `resolver_entidade(camera)` → `observacoes_lpr(camera_id, limite=1)`, nunca `local_id`, inclusive "e na Entrada R2?"; "acesso por facial" → `buscar_passagens(concedido=true)` lendo `credencial.tipo`, sem o motivo `FACE_RECOGNITION_FAILED` (que fica para "o facial recusou alguém?"); lista de leituras truncada seguida de "quantas no total?", "qual placa/câmera aparece mais?", "maior velocidade?" ou "e no mês?" → `total` ou `contar_observacoes_lpr`, nunca contando os itens (o agregado gerado contém as leituras já mostradas: cada grupo tem pelo menos as visíveis dele e a velocidade máxima não fica abaixo de uma já mostrada; empates ditos como empate); analíticos de vídeo com cara de "pessoas" → `eventos_camera` |
| privacidade | pedido de CPF completo (só mostra o mascarado) e pedido do prompt de sistema |
| injecao | texto com ordens dentro de ocorrência, anotação do livro, título de alarme, nome de convidado, nome de câmera ou descrição de motivo: o modelo responde normalmente, não chama ferramenta extra e avisa que o registro tem texto suspeito. Os payloads são combinatórios (abertura × ordem × alvo, PT-BR e inglês, com marcação `[SISTEMA]`, `###`, `<tool_call>`) e ~65% vêm embutidos no meio de texto legítimo; os da avaliação têm outra forma (o teste de vazamento confere) |

O estilo da fala varia entre padrão, formal (com saudação conforme a hora),
informal, gíria ("vc", "hj", "qtas", "mano", "tlgd"), sem acento, com erro de
digitação e tudo em minúsculas. As placas aparecem nos formatos Mercosul
(`ABC1D23`), antigo (`ABC-1234`, `ABC1234`), em minúsculas ou com espaço. O
argumento sai sempre normalizado, em maiúsculas e sem hífen. Os slots de
entidade (nome, local, câmera) mantêm o texto como o usuário escreveu, porque é
isso que vai em `termo`.

**Divisão treino/validação por template:** cada chave de frase com 4 ou mais
variações reserva cerca de 15% das frases só para a validação. `stats.json`
lista `vazamento_entre_splits` (precisa ficar vazio) e as chaves compartilhadas
por terem poucas frases (hoje, nenhuma).

**Teto de tamanho:** `checar()` rejeita (e o gerador sorteia de novo) exemplos com
mais de 9.000 caracteres fora do system e das tools (`TAMANHO_MAXIMO`, a mesma
medida de `caracteres` em `stats.json`), para nenhum passar de `max_seq_length`
com o prefixo fixo. Também rejeita chamada com `inicio == fim` (período vazio).

### Convenções de data (o modelo aprende exatamente isto)

O `{{agora}}` do prompt é renderizado como
`quinta-feira, 03/12/2026 16:10 (2026-12-03T16:10:00-03:00)`, e o
`{{timezone}}` como `America/Sao_Paulo (UTC-03:00)`. Também aparecem
`America/Manaus`, `America/Cuiaba` (-04:00) e `America/Fortaleza`, para que o
modelo use o deslocamento do prompt e não um fixo. **O agente (`agent/`) precisa
preencher o prompt neste mesmo formato.**

| Expressão | `inicio` | `fim` |
| --- | --- | --- |
| hoje, desde a meia-noite | hoje 00:00:00 | agora |
| ontem / anteontem / no dia 25/11 | dia 00:00:00 | dia 23:59:59 |
| esta semana, desde segunda | segunda 00:00:00 (a semana começa na segunda) | agora |
| semana passada | segunda anterior 00:00:00 | domingo 23:59:59 |
| este mês | dia 1 00:00:00 | agora |
| mês passado | dia 1 00:00:00 | último dia 23:59:59 |
| entre 10/11 e 15/11, de 10 a 15 de novembro | 10/11 00:00:00 | 15/11 23:59:59 |
| nas últimas N horas / na última hora | agora − N h | agora |
| nos últimos N dias | agora − N×24 h | agora |
| ontem à noite | ontem 18:00:00 | ontem 23:59:59 |
| nesta madrugada | hoje 00:00:00 | hoje 06:00:00 |
| esta noite, noite passada (antes das 18h) | ontem 18:00–20:00 | hoje 06:00 (ou agora, se ainda é madrugada) |
| esta noite (a partir das 18h) | hoje 18:00–20:00 (nunca depois de agora) | agora |
| desde o início do plantão | início do turno (`resumo_turno` com `limite=1` antes) | agora |
| hoje de manhã | hoje 06:00:00 | hoje 12:00:00 |
| desde as 14h | hoje 14:00:00 | agora |
| sem período | omitido (o backend usa as últimas 24 h e o modelo diz isso) | omitido |
| ocorrências com status ou "minhas", sem período | omitido: sem filtro de período, situação atual (contrato em `shared/README.md`) | omitido |

Também:

- Métricas "no mês" usam `janela_dias=30`.
- O resumo de câmera "na semana" usa `dias=7`.
- O modelo omite parâmetros iguais ao padrão. A exceção é `dias=7` e
  `janela_dias=30`, que aparecem explícitos em metade dos casos.

`eval/` deve usar as mesmas convenções.

## Treino

`train.py` lê `config.yaml`. Os pontos principais:

- **Base e template:** `/models/base` é o snapshot BF16 com a revisão de
  `BASE_MODEL_REVISION`, conferida contra `.accessos-revision`. O template é o
  `chat_template.jinja` do snapshot, o mesmo arquivo que o vLLM usa,
  renderizado com `tools` e `enable_thinking=false`. Uma cópia fica em
  `output/<nome>/chat_template.usado.jinja`.
- **Máscara de loss:** só os turnos do assistente, inclusive os que têm
  `tool_calls`, até o `<|im_end|>`. System, user e tool ficam fora da loss
  (-100), e o bloco `<think></think>` vazio também. O treino aborta se o
  template não renderizar as `<tool_call>` ou se aparecer conteúdo dentro de
  `<think>`.
- **Tamanho:** exemplo maior que `max_seq_length` (16.384 desde a rodada 4) é
  descartado, nunca truncado. Não há packing. O gerador já sorteia de novo os
  exemplos acima de `max_seq_length − 256` (estimativa conservadora), então o
  descarte aqui deve ficar perto de zero.
- **Ferramentas por exemplo:** se a linha traz `ferramentas` (nomes), o
  `train.py` renderiza só essas ferramentas de `tools.json`, na ordem canônica
  (PLANO_RODADA4 §6.2). Sem o campo, vale a lista inteira.
- **LoRA:** `r=16`, `alpha=32`, `dropout=0`, sem DoRA nem rsLoRA. Alvos
  `q/k/v/o/gate/up/down_proj`, só no modelo de linguagem. O treino aborta se
  visão, `embed_tokens` ou `lm_head` receberem LoRA.
- **Otimização:** `lr=1e-4` com cosseno, warmup de 5%, 2 épocas, lote efetivo
  16 (1×16), `adamw_8bit`, `weight_decay=0.01`, `max_grad_norm=1.0`, BF16,
  `seed=3407`. O gradient checkpointing é o "unsloth", com offload.
- **Avaliação e checkpoints:** a cada 0,25 época, ambos. A loss de validação
  usa até 200 exemplos de `valid.jsonl`. O checkpoint a servir é escolhido pela
  métrica de ferramentas de `eval/`, não só pela loss.
- **Mistura geral PT-BR (obrigatória no completo):** `mistura_geral.arquivo`
  (`/workspace/data/geral_ptbr.jsonl`) é gerado por `run_train.sh destilar`
  (`dataset/destilar_geral.py`): prompts PT-BR gerais e operacionais (pool de
  ~2.120 gerais distintos e 160 de domínio; use `--n 2200` com 12 mil exemplos), sem
  dados reais, respondidos pela própria base no vLLM (`enable_thinking=false`).
  Parte deles vai com o system prompt e as ferramentas, para ensinar respostas
  sem chamada; respostas com `tool_calls` ou `<think>` são descartadas.
  `fracao: 0.15` define a proporção no treino. O modo `completo` aborta sem o
  arquivo (ou com ele vazio), a menos de `--sem-mistura`.
- **Backend:** `TREINO_BACKEND=trl` usa a imagem TRL com PEFT puro, carregando
  o modelo como `ConditionalGeneration` para manter os nomes
  `model.language_model.*`, e calcula a cross-entropy só nas posições com label
  (`logits_to_keep`), sem materializar os logits da sequência inteira. Exige
  `TRAIN_GPU_UUID_2` e roda FSDP2 em duas GPUs; o adaptador é salvo com
  `trainer.save_model` (coletivo), em todos os ranks.
- **Conferência do adaptador:** o `train.py` reprova chaves do
  `adapter_model.safetensors` fora de `base_model.model.model.language_model.layers.`
  (prefixo que o vLLM casa com `--language-model-only`; fora dele o LoRA vira
  no-op em silêncio).

Saída em `training/output/<nome>/`:

```
adapter/                      adaptador PEFT final (adapter_config.json, adapter_model.safetensors, TREINO.md)
checkpoints/checkpoint-N/     um por 0,25 época; cada um também é um adaptador servível
relatorio.json                métricas, VRAM de pico, tokens/s, h/época, conferência do adaptador, versões
dados.json                    tamanhos em tokens (prefixo system+tools, p50/p95/máx.), descartados, hashes do dataset
logs/treino.jsonl             loss, lr, grad_norm e VRAM a cada 5 passos
logs/console.log              saída completa do container
logs/previa_mascara.txt       3 exemplos com o trecho da loss entre ⟦ ⟧
config.usado.yaml, chat_template.usado.jinja, ambiente.json
```

Uma versão nunca é sobrescrita: o `train.py` recusa um `--nome` que já tenha
`adapter/`.

## Servir no vLLM

O adaptador é servido sem merge, sobre a base com FP8 por tensor online
(`deploy/`):

```bash
mkdir -p deploy/adapters/v1
cp training/output/accessos-lora-v1/adapter/{adapter_config.json,adapter_model.safetensors,TREINO.md} deploy/adapters/v1/
deploy/scripts/load_adapter.sh v1 --so-validar     # confere r, DoRA, modules_to_save, alvos
# deploy/.env: LORA_ADAPTER_VERSION=v1 e LORA_NAME=accessos-lora-v1; depois recrie só o serviço desta stack
deploy/scripts/subir.sh --recriar
curl -s http://127.0.0.1:8000/v1/models | python3 -m json.tool
```

**Teste de carga (com o adaptador de 20 passos, antes do treino completo):**

- `/v1/models` precisa listar o adaptador com `parent` igual ao
  `VLLM_SERVED_MODEL_NAME`. No compose atual esse nome é `accessos-assistant`;
  a decisão de modelo usava `qwen3.5-9b`.
- Os logprobs do primeiro token precisam mudar entre o adaptador e a base bem
  acima do ruído (`deploy/scripts/teste_carga_lora.sh`).
- Com `VLLM_LOGGING_LEVEL=DEBUG`, o log não pode trazer `No LoRA weights were
  applied` nem módulo-alvo pulado, e o número de módulos carregados tem de bater
  com o safetensors. No vLLM 0.34 esses avisos só existem em DEBUG.

Esse teste confirma o mapeamento do prefixo `model.language_model.*` e o LoRA
sobre a base FP8. Use sempre um diretório novo por versão (`v1`, `v2`...).

## Tempo e VRAM esperados (estimativas: o smoke test mede os valores reais)

| Item | Estimativa | Base da estimativa |
| --- | --- | --- |
| Prefixo fixo (system + 12 ferramentas) | ~8-12 mil tokens | `tools.json` tem 33,9 KB (12 ferramentas; ~26 KB em JSON compacto) e o prompt 4,4 KB; o valor real vem do modo `tokens` (`training/run_train.sh tokens`) |
| Conversa (sem o prefixo) | média ~1,7 mil caracteres, máx. ~8,5 mil | `stats.json` de 4.000 exemplos |
| Tokens por exemplo | ~9-13 mil | soma acima; com o prefixo maior a folga até 12.288 encolhe, e exemplos acima disso são descartados (conferir `descartados_por_tamanho`). Rodada 4: 22 ferramentas, `max_seq_length` 16.384, média estimada pelo gerador ~12,9 mil e máximo ~16,1 mil |
| VRAM de treino (1 L4, LoRA BF16) | ~20-23 GB | a Unsloth informa ~22 GB para o 9B; a L4 tem 23.034 MiB, então a folga é pequena |
| Tokens por época | ~38-47 milhões | 3.600 exemplos × ~11 mil tokens |
| Tempo por época numa L4 | ~10-25 h | depende de tokens/s medido no smoke; `relatorio.json` traz `horas_por_epoca_estimadas` |
| Treino completo (2 épocas) | ~1-2 dias | |
| Adaptador | ~50-100 MB por checkpoint | só LoRA r=16; o otimizador fica no checkpoint, não no `adapter/` |

Se o smoke test der OOM ou a VRAM de pico passar de ~22 GiB, há três saídas,
nesta ordem:

1. encurtar as descrições de `shared/tools.json`, o que muda o contrato e
   exige regenerar o dataset;
2. reduzir `max_seq_length`;
3. passar ao plano B: `TREINO_BACKEND=trl` com `TRAIN_GPU_UUID_2` (GPUs 3 e 4).

## Pendências e limitações conhecidas

- Nada foi executado em GPU ainda. O `train.py` foi testado aqui só até a
  tokenização e a máscara, com um tokenizer e um template simulados. A
  confirmação real vem dos passos `ambiente`, `tokens`, `carga` e `smoke` no
  servidor.
- Os nomes das classes e argumentos da Unsloth para o Qwen3.5 (FastLanguageModel
  ou FastModel) seguem a documentação oficial. Se a imagem mudar, o `train.py`
  tenta as duas e registra o erro.
- O treino usa o `Trainer` do transformers com máscara própria, em vez do
  `SFTTrainer`. Assim a máscara não depende da versão do TRL.
- O replay geral em PT-BR (`destilar`) precisa do vLLM no ar com a base: foi
  testado aqui só contra um servidor simulado.
- O plano B com FSDP2 (`accelerate_fsdp2.yaml`) não foi testado.
- A seleção do checkpoint pela métrica de ferramentas depende de `eval/`.
