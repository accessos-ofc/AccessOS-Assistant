# RUNBOOK - vLLM do AccessOS Assistant

Passo a passo para subir, testar, operar e remover o servidor de inferência do
assistente no servidor GPU, **sem afetar nada do que já roda lá** (FindFace na
GPU 0 e as demais stacks). O objetivo desta etapa é deixar o modelo **apto a
ser validado**; integração com backend e PWA vem depois.

Todos os comandos são executados **a partir de `deploy/`**, por um usuário que
já usa o Docker no host. Nenhum comando instala nada no host.

## 0. O que sobe

| Item | Valor |
| --- | --- |
| Projeto Compose | `accessos-assistant` (sempre `-p accessos-assistant`) |
| Container | `accessos-assistant-vllm` |
| Rede | `accessos-assistant-interna` (bridge própria) |
| Imagem | `vllm/vllm-openai:v0.34.0@sha256:20fdb089...1ce1` |
| Modelo base | `Qwen/Qwen3.5-9B` (BF16, revisão fixada em `BASE_MODEL_REVISION`), só o modelo de linguagem (`--language-model-only`) |
| Quantização | FP8 dinâmico online por tensor (`--quantization fp8_per_tensor`), KV cache BF16 |
| Contexto | 32.768 tokens |
| Ferramentas | `--enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser qwen3`, pensamento desligado (`enable_thinking=false`) |
| Nomes na API | `accessos-assistant` = modelo base sem LoRA; `accessos-lora-v1` = base + adaptador LoRA `adapters/v1` (se existir) |
| GPU | 1 GPU fixada por UUID (`VLLM_GPU_UUID`, GPU 2 no servidor atual) |
| CPU | `16-31,48-63` (nó NUMA1) |
| Porta | `127.0.0.1:8000` (nunca exposta fora do host) |
| Reinício automático | desligado (`restart: "no"`): toda subida passa por `scripts/subir.sh` e pelo preflight |

Arquivos:

| Arquivo | Para quê |
| --- | --- |
| `docker-compose.yml` | serviço `vllm` |
| `.env.example` | modelo do `.env` local (UUIDs, caminhos, parâmetros) |
| `vllm/entrypoint.sh` | guarda de GPU antes de qualquer import (aborta se não enxergar **exatamente** `VLLM_GPU_UUID`, se enxergar a GPU 0 ou se faltar `nvidia-smi`) e monta os argumentos do `vllm serve` |
| `scripts/subir.sh` | **único caminho de subida/recriação**: roda o preflight, faz o `up` e confere de fora a GPU vista pelo container (para o container se divergir) |
| `scripts/preflight.sh` | conferência somente leitura (alvos `vllm`, `recriar`, `treino`, `tudo`) |
| `scripts/preparar_dados.sh` / `scripts/remover_dados.sh` | criam e removem `ASSISTANT_DATA_DIR` com validação de caminho e marcador `.accessos-assistant` |
| `scripts/teste_carga_lora.sh` | prova que o adaptador não é no-op (parent, logprobs e logs DEBUG do vLLM) |
| `scripts/download_model.sh` | baixa o modelo base na revisão fixada, em container sem GPU |
| `scripts/smoke_test.sh` | `/health`, `/v1/models` e uma pergunta com ferramentas |
| `scripts/load_adapter.sh` | valida e carrega/troca adaptador LoRA |
| `perfis/rtx4000ada-20gb.env` | valores para a RTX 4000 Ada (20 GB) |
| `perfis/l4-emula-rtx4000ada.env` | emula na L4 o orçamento da RTX 4000 Ada (0,80) |
| `adapters/` | adaptadores LoRA versionados (`v1`, `v2`, ...) |

## 1. Pré-requisitos (só conferir)

```bash
docker version --format '{{.Server.Version}}'
docker compose version
docker info --format '{{.DefaultRuntime}} {{json .Runtimes}}'
nvidia-smi -L
python3 --version
curl --version | head -1
```

Esperado: Docker 29.x, Compose v2+, runtime padrão `nvidia`, 5 GPUs L4,
Python 3.10, curl. Se algo faltar, **pare**: este runbook não instala nada no host.

Entre no diretório do repositório (ajuste o caminho):

```bash
cd /caminho/para/AccessOS-Assistant/deploy
```

## 2. Configurar o `.env`

```bash
cp .env.example .env
chmod 600 .env
nvidia-smi -L
```

Edite o `.env`:

- `VLLM_GPU_UUID`: UUID da **GPU 2** (copie da saída de `nvidia-smi -L`).
- `TRAIN_GPU_UUID`: UUID da **GPU 3**.
- `GPU_PROIBIDA_UUID`: UUID da **GPU 0** (FindFace). O preflight confere que
  é mesmo a GPU de índice 0 e o entrypoint aborta se o container a enxergar.
  `nenhuma` só vale numa máquina dedicada com uma única GPU (ex.: RTX 4000 Ada).
- **Nunca** use o UUID da GPU 0 (FindFace) em `VLLM_GPU_UUID` nem em `TRAIN_GPU_UUID*`.
- `VLLM_CPUSET`/`TRAIN_CPUSET`/`TRAIN_CPUSET_MEMS`: CPUs e memória do nó NUMA
  da GPU escolhida. O preflight reprova CPU fora desse nó ou no nó da GPU 0.
- `BASE_MODEL_REVISION`: hash de commit atual do modelo:

```bash
curl -s https://huggingface.co/api/models/Qwen/Qwen3.5-9B | python3 -c 'import json,sys; print(json.load(sys.stdin)["sha"])'
```

- `ASSISTANT_DATA_DIR`: caminho absoluto **dedicado**, terminado em
  `accessos-assistant` (ex.: `/srv/dados/accessos-assistant`). Não crie à mão:
  o passo 3 cria e marca o diretório. O preflight soma o que ainda vai ser
  gravado em cada disco (imagens, modelo, caches, saídas do treino) e reprova se
  sobrar menos que `PREFLIGHT_RESERVA_PRODUCAO_GB` para a produção.

O `.env` está no `.gitignore` e nunca deve ir para o Git.

## 3. Preparar diretórios

```bash
./scripts/preparar_dados.sh
```

O script lê o `.env` com o mesmo parser do preflight e do Compose (nunca com
`grep | cut`, que erra com comentários na linha), valida o caminho (absoluto,
terminado em `accessos-assistant`, fora de `/`, `/srv`, `/var/lib/docker` etc.),
recusa diretório existente e não vazio sem o marcador `.accessos-assistant`,
cria só o que falta e faz `chown` **sem** `-R`, apenas no que ele criou.

## 4. Preflight (somente leitura)

```bash
./scripts/preflight.sh
```

Ele confere, sem alterar nada:

- `GPU_PROIBIDA_UUID` é a GPU de índice 0; o UUID do vLLM existe, **não é a GPU 0**, não tem processo de computação e tem menos de 500 MiB usados (a leitura de processos falhando reprova: falha fechada);
- nenhum container (rodando **ou parado** com `restart` automático) usa essa GPU, seja por UUID, por índice, por `all`, por `DeviceRequests` com `Count=-1`/`N` ou por imagem CUDA legada sem `NVIDIA_VISIBLE_DEVICES` (que no runtime padrão `nvidia` herda todas as GPUs);
- o container `accessos-assistant-vllm` ainda não existe (ou, no alvo `recriar`, é o desta stack), nenhum outro container roda a imagem do vLLM e a porta está livre;
- o espaço livre de cada disco menos o que ainda vai ser gravado nele fica acima de `PREFLIGHT_RESERVA_PRODUCAO_GB`, e `ASSISTANT_DATA_DIR` tem o marcador do passo 3;
- `VLLM_CPUSET` está contido no nó NUMA da GPU escolhida e fora do nó da GPU 0.

Só continue com `Preflight APROVADO`. Normalmente você não precisa chamá-lo:
`scripts/subir.sh` e `training/run_train.sh` o executam antes de cada subida.
Para conferir também a GPU de treino:

```bash
./scripts/preflight.sh tudo
```

## 5. Foto da GPU 0 antes de subir

Guarde o estado da GPU do FindFace para comparar depois:

```bash
nvidia-smi --query-gpu=index,uuid,memory.used,utilization.gpu --format=csv > /tmp/accessos-gpu-antes.csv
nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv > /tmp/accessos-apps-antes.csv
cat /tmp/accessos-gpu-antes.csv
```

## 6. Baixar a imagem e o modelo

Imagem (~20 GB no disco do Docker; não usa GPU). Rode o preflight antes
(passo 4): ele já conta esses 20 GB no disco do Docker. Nenhum script faz
`pull` implícito (`--pull=never`):

```bash
docker compose -p accessos-assistant --env-file .env pull vllm
```

Modelo base (~19 GB). Roda dentro da imagem do vLLM com `--runtime runc`
(sem GPU), CPU no NUMA1, e grava `SHA256SUMS` e `.accessos-revision`:

```bash
./scripts/download_model.sh
```

Este é o único passo que acessa o Hugging Face. O serviço roda com
`HF_HUB_OFFLINE=1`.

## 7. Subir

```bash
./scripts/subir.sh
```

O `subir.sh` é o **único** caminho de subida documentado (nunca `docker compose
up` direto). Ele roda o preflight com o mesmo `.env` que o Compose vai usar,
faz o `up -d --no-deps vllm`, espera o container e confere **de fora** que ele
enxerga exatamente `VLLM_GPU_UUID`; se não, para o container na hora. Também
compara o número de processos da GPU 0 antes e depois. Dentro do container a
GPU aparece como "GPU 0", mas é a GPU física 2.

Defesa em profundidade: o `vllm/entrypoint.sh` repete a guarda antes de importar
o vLLM (aborta se faltar `nvidia-smi`, se a GPU visível não for exatamente
`VLLM_GPU_UUID` ou se a GPU 0 aparecer) e o Compose exige `VLLM_GPU_UUID` e
`GPU_PROIBIDA_UUID` preenchidos. Conferência manual na primeira subida:

```bash
docker exec accessos-assistant-vllm nvidia-smi -L
grep '^VLLM_GPU_UUID=' .env
```

Se aparecer mais de uma GPU, ou um UUID diferente, derrube na hora:

```bash
docker compose -p accessos-assistant down
```

A primeira subida leva vários minutos: carrega 19 GB, quantiza em FP8,
roda o `torch.compile` e captura os CUDA graphs. Acompanhe:

```bash
docker compose -p accessos-assistant logs -f --tail 100 vllm
```

Pronto quando aparecer `Application startup complete` e o healthcheck ficar
`healthy`:

```bash
docker inspect -f '{{.State.Health.Status}}' accessos-assistant-vllm
```

## 8. Smoke test

```bash
./scripts/smoke_test.sh
```

O script espera `/health`, lista `/v1/models` e pergunta "Quantas vezes a placa
ABC1D23 passou hoje?" com `shared/tools.json` e `shared/system_prompt.md`. Ele
aprova só se vier pelo menos um `tool_calls` com ferramenta existente,
argumentos JSON válidos para o schema e nenhum `<think>`. Também imprime
`prompt_tokens`, que mede o tamanho real do prefixo (system + ferramentas).
**Anote esse número**: ele define o custo do treino e o tempo de prefill.

Outras perguntas e o adaptador:

```bash
./scripts/smoke_test.sh --pergunta "Qual foi a última passagem da placa BRA2E19?"
./scripts/smoke_test.sh --pergunta "Quais alarmes críticos estão abertos?"
./scripts/smoke_test.sh --modelo accessos-lora-v1
```

Chamada manual:

```bash
curl -s http://127.0.0.1:8000/v1/models | python3 -m json.tool
curl -s http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"accessos-assistant","messages":[{"role":"user","content":"Responda em uma frase: o que é LPR?"}],"temperature":0,"max_tokens":128}' \
  | python3 -m json.tool
```

Se `VLLM_API_KEY` estiver preenchido, acrescente
`-H "Authorization: Bearer <chave>"` nas chamadas a `/v1/*`.

## 9. Logs e estado

```bash
docker compose -p accessos-assistant ps
docker compose -p accessos-assistant logs --tail 200 vllm
docker compose -p accessos-assistant logs -f vllm
docker inspect -f '{{.State.Status}} {{.State.Health.Status}} reinícios={{.RestartCount}}' accessos-assistant-vllm
curl -s http://127.0.0.1:8000/metrics | grep -E '^vllm:(num_requests_running|num_requests_waiting|kv_cache_usage_perc|prefix_cache_hits)'
```

Os logs são rotacionados (5 arquivos de 50 MB). O vLLM não grava o conteúdo
das perguntas nos logs, porque `--enable-log-requests` está desligado.

## 10. Uso de GPU e isolamento

Todas as GPUs, a cada 5 s (Ctrl+C para sair):

```bash
nvidia-smi --query-gpu=index,uuid,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw --format=csv -l 5
```

Só a GPU do assistente:

```bash
nvidia-smi -i "$(grep '^VLLM_GPU_UUID=' .env | cut -d= -f2)"
```

CPU e RAM do container:

```bash
docker stats --no-stream accessos-assistant-vllm
```

Prova de que **nenhum processo do assistente está na GPU 0**. A saída deve ser vazia:

```bash
GPU0="$(nvidia-smi -i 0 --query-gpu=uuid --format=csv,noheader)"
nvidia-smi --query-compute-apps=gpu_uuid,pid --format=csv,noheader | awk -F', ' -v g="$GPU0" '$1 == g {print $2}' | sort > /tmp/accessos-pids-gpu0.txt
docker top accessos-assistant-vllm -eo pid | tail -n +2 | tr -d ' ' | sort > /tmp/accessos-pids-vllm.txt
comm -12 /tmp/accessos-pids-gpu0.txt /tmp/accessos-pids-vllm.txt
```

Comparação da GPU 0 com a foto do passo 5. A memória e o número de processos
do FindFace devem seguir na mesma faixa:

```bash
cat /tmp/accessos-gpu-antes.csv
nvidia-smi --query-gpu=index,uuid,memory.used,utilization.gpu --format=csv
grep -c "$GPU0" /tmp/accessos-apps-antes.csv
nvidia-smi --query-compute-apps=gpu_uuid --format=csv,noheader | grep -c "$GPU0"
```

Prova de que a porta só existe no loopback. Deve aparecer `127.0.0.1:8000` e nunca `0.0.0.0:8000`:

```bash
ss -ltn | grep ':8000 '
docker port accessos-assistant-vllm
```

## 11. Teste de carga do adaptador (obrigatório antes do treino completo)

Antes de investir horas de GPU, prove que um adaptador PEFT treinado no
checkpoint BF16 carrega sobre a base FP8 online. Use um adaptador de ~20
passos gerado pelo `training/`:

```bash
mkdir -p adapters/v0-carga
# copie adapter_config.json e adapter_model.safetensors para adapters/v0-carga/
./scripts/load_adapter.sh v0-carga --so-validar
```

O `load_adapter.sh --so-validar` também lê o cabeçalho do
`adapter_model.safetensors` e reprova chaves fora do prefixo
`base_model.model.model.language_model.layers.` (o prefixo que o vLLM casa com
`--language-model-only`; o treino confere o mesmo no `train.py`).

No `.env`, defina `LORA_ADAPTER_VERSION=v0-carga`, `LORA_NAME=accessos-lora-carga`
e, **só para este teste**, `VLLM_LOGGING_LEVEL=DEBUG`. Depois:

```bash
./scripts/subir.sh --recriar
./scripts/smoke_test.sh --modelo accessos-lora-carga
./scripts/teste_carga_lora.sh accessos-lora-carga
```

O `teste_carga_lora.sh` aprova só se:

1. `accessos-lora-carga` aparece em `/v1/models` com `parent=accessos-assistant`;
2. os logprobs do primeiro token mudam entre base e adaptador bem acima do
   ruído medido repetindo a base (no vLLM 0.34 um módulo cujo nome não casa é
   pulado **em silêncio**, e o adaptador continua listado);
3. o log DEBUG não traz `No LoRA weights were applied` nem módulo-alvo pulado,
   e o número de módulos carregados é igual ao esperado pelo safetensors.

Depois volte `VLLM_LOGGING_LEVEL=INFO` e rode `./scripts/subir.sh --recriar`.

## 12. Trocar de adaptador

Valide o adaptador e veja como trocar:

```bash
./scripts/load_adapter.sh v2
```

- **Padrão** (`VLLM_ALLOW_RUNTIME_LORA_UPDATING=0`): o script valida o
  adaptador (rank <= 16, sem DoRA, sem `modules_to_save`, sem
  `embed_tokens`/`lm_head`/torre de visão) e mostra os comandos para recriar só
  o serviço com `LORA_ADAPTER_VERSION=v2` (`./scripts/subir.sh --recriar`).
- **Troca a quente**: defina `VLLM_ALLOW_RUNTIME_LORA_UPDATING=1` no `.env`,
  recrie o container uma vez e depois rode:

```bash
./scripts/load_adapter.sh v2 --descarregar accessos-lora-v1
```

A troca a quente fica só em memória e se perde no reinício. Para persistir,
atualize o `.env`. Use sempre um diretório novo por versão: recarregar pesos
diferentes no mesmo caminho reaproveita o prefix cache antigo.

## 13. Variantes A/B para a avaliação

A avaliação em `eval/` roda contra exatamente esta configuração. As variantes
abaixo são só para comparar; volte ao padrão no final. Para cada uma, edite o
`.env`, depois recrie e rode o smoke test:

| Variante | Mudança no `.env` |
| --- | --- |
| KV cache FP8 | `VLLM_KV_CACHE_DTYPE=fp8` |
| FP8 por canal | `VLLM_QUANTIZATION=fp8_per_channel` |
| Orçamento exato da RTX 4000 Ada na L4 | `VLLM_GPU_MEMORY_UTILIZATION=0.80` (cerca de 18,4 GB, o mesmo que 0,90 de 20 GB) |

```bash
./scripts/subir.sh --recriar
./scripts/smoke_test.sh
```

Para a variante 0,80 há um perfil pronto, aplicado depois do `.env`:

```bash
ENV_FILES=.env:perfis/l4-emula-rtx4000ada.env ./scripts/subir.sh --recriar
ENV_FILES=.env:perfis/l4-emula-rtx4000ada.env ./scripts/smoke_test.sh
```

## 14. Parar e remover (sem afetar nada)

Parar e manter o container:

```bash
docker compose -p accessos-assistant stop
docker compose -p accessos-assistant start
```

Remover o container e a rede `accessos-assistant-interna`. Modelo, caches e
adaptadores ficam no disco:

```bash
docker compose -p accessos-assistant down
```

O `-p accessos-assistant` garante que só esta stack é tocada. **Nunca** use
estes comandos neste host:

- `docker compose down` em outro diretório;
- `docker system prune`;
- `docker rm -f $(docker ps -q)`;
- `docker network prune`;
- qualquer comando sem filtrar pelo projeto `accessos-assistant`.

Conferência depois de parar. Não deve sobrar nada do projeto, e a GPU 2 volta
a menos de 500 MiB:

```bash
docker ps -a --filter label=com.docker.compose.project=accessos-assistant
nvidia-smi --query-gpu=index,memory.used --format=csv
```

O serviço usa `restart: "no"`: não volta sozinho depois de um reboot nem
reinicia em loop se falhar (um loop numa GPU errada criaria um contexto CUDA a
cada tentativa). Depois de um reboot, suba de novo com `./scripts/subir.sh
--recriar`, que repete o preflight.

## 15. Rollback

| Situação | Ação |
| --- | --- |
| Adaptador novo pior que o anterior | No `.env`, volte `LORA_ADAPTER_VERSION`/`LORA_NAME` para a versão anterior e recrie com `./scripts/subir.sh --recriar` |
| Parâmetro novo (contexto, memória, variante) quebrou a subida | Volte o valor no `.env` (compare com `.env.example`) e recrie com `./scripts/subir.sh --recriar` |
| Imagem nova com problema | Volte `VLLM_IMAGE` para o digest anterior, que está no histórico do Git do `.env.example`, e recrie com `./scripts/subir.sh --recriar` |
| Desligar o assistente | `docker compose -p accessos-assistant down` |
| Remover tudo do host | Veja os comandos abaixo |

Para remover tudo do host, derrube a stack e apague os dados:

```bash
docker compose -p accessos-assistant down
./scripts/remover_dados.sh
```

O `remover_dados.sh` usa o mesmo parser e as mesmas validações do
`preparar_dados.sh`, exige o marcador `.accessos-assistant`, recusa se o
container ainda existir, pede confirmação e apaga só `models/` e `cache/`
(depois `rmdir` da raiz, que só funciona se ela estiver vazia).

Para remover também a imagem, confira antes que nenhum outro container a usa.
A primeira listagem deve ser vazia:

```bash
docker ps -a --filter ancestor=vllm/vllm-openai:v0.34.0 --format '{{.Names}}'
docker image rm vllm/vllm-openai:v0.34.0
```

Nenhum passo deste runbook altera containers, redes, volumes ou configurações
de outras stacks. Por isso o rollback nunca precisa tocar nelas.

## 16. Perfil RTX 4000 Ada (20 GB)

Mesma imagem, mesmo modelo base e revisão, mesmo adaptador e mesmas flags.
Muda só o orçamento de memória e o paralelismo. Os valores ficam em
`perfis/rtx4000ada-20gb.env`:

| Parâmetro | L4 (padrão) | RTX 4000 Ada |
| --- | --- | --- |
| `VLLM_GPU_MEMORY_UTILIZATION` | 0.85 (~19,1 GiB; **não** reproduz a RTX) | 0.90 (~18 GiB) |
| `VLLM_MAX_MODEL_LEN` | 32768 | 32768 |
| `VLLM_MAX_NUM_SEQS` | 16 | 8 |
| `VLLM_MAX_CUDAGRAPH_CAPTURE_SIZE` | 32 | 16 |
| `VLLM_KV_CACHE_DTYPE` | auto (BF16) | auto (BF16) |
| `VLLM_MEM_LIMIT` / `VLLM_SHM_SIZE` | 48g / 8g | 32g / 4g |
| `VLLM_CPUSET` | 16-31,48-63 | CPUs da máquina (ajuste) |

Orçamento estimado:

| Parcela | Tamanho |
| --- | --- |
| Pesos (embed e lm_head em BF16, cerca de 4,1 GB; o resto em FP8, cerca de 7,2 GB) | ~11,3 GB |
| KV cache BF16 (só as 8 camadas de atenção completa) | 32 KiB/token, ~1 GiB por sequência de 32k |
| Estado do DeltaNet | ~50 MB por sequência |
| Adaptador r=16, ativações e CUDA graphs | ~2-3 GB |
| **Total com uma sequência de 32k** | **~15 GB** |

Na máquina de destino, com o `.env` local preenchido (UUID da RTX, caminhos, `VLLM_CPUSET`):

```bash
ENV_FILES=.env:perfis/rtx4000ada-20gb.env ./scripts/subir.sh
ENV_FILES=.env:perfis/rtx4000ada-20gb.env ./scripts/smoke_test.sh
```

Numa máquina dedicada com uma única GPU, use `GPU_PROIBIDA_UUID=nenhuma` no
`.env` local (o preflight só aceita isso se o host tiver exatamente 1 GPU) e
preencha `VLLM_CPUSET` com CPUs reais da máquina (o perfil traz `PREENCHER`, que
o preflight reprova).

Se faltar memória, aplique um passo de cada vez:

1. `VLLM_MAX_NUM_SEQS=4`.
2. `VLLM_KV_CACHE_DTYPE=fp8`, que precisa ser validado em `eval/`.
3. `VLLM_MAX_MODEL_LEN=16384`, o mínimo aceito para o produto.

Antes de levar à RTX, rode na L4 o perfil `perfis/l4-emula-rtx4000ada.env`
(seção 13), que reproduz o mesmo orçamento (0,80 da L4 = 0,90 da RTX).

## 17. Troubleshooting

| Sintoma | Causa provável | Ação |
| --- | --- | --- |
| `required variable VLLM_GPU_UUID is missing` | `.env` ausente ou incompleto | Preencha o `.env` (seção 2) |
| `entrypoint` aborta com "GPUs visíveis ... diferem" ou "enxerga a GPU proibida" | `NVIDIA_VISIBLE_DEVICES`/`device_ids` não aplicados ou UUID errado no `.env` | O container já saiu sem tocar a GPU. Confira `docker inspect accessos-assistant-vllm --format '{{json .Config.Env}}'` e o `.env`; `down` |
| `subir.sh` diz "Container PARADO" | O container enxergou GPU diferente de `VLLM_GPU_UUID` | Não suba de novo antes de investigar (runtime padrão, `.env`) |
| `required variable GPU_PROIBIDA_UUID is missing` | `.env` antigo | Acrescente `GPU_PROIBIDA_UUID` (UUID da GPU 0) |
| `unknown device` / `nvidia-container-cli: device error` | UUID errado ou com placeholder | Copie de novo de `nvidia-smi -L` |
| `config.json não existe` no log | Modelo não baixado ou `BASE_MODEL_DIRNAME` errado | `./scripts/download_model.sh`; confira `ls "$DADOS/models"` |
| `CUDA out of memory` na subida | Orçamento apertado | Reduza `VLLM_MAX_NUM_SEQS`, depois `VLLM_MAX_MODEL_LEN`; KV FP8 só se a eval aprovar |
| `assert num_cache_lines >= batch` | Bug conhecido (vllm#34571) com lotes altos | Mantenha `VLLM_MAX_CUDAGRAPH_CAPTURE_SIZE=32` e `VLLM_MAX_NUM_SEQS=16` ou menos |
| `Unknown quantization method fp8_per_tensor` | Imagem diferente da fixada | Confira `VLLM_IMAGE` (v0.34.0 com digest) |
| Erro ao acessar `huggingface.co` | Serviço roda offline de propósito | O modelo precisa estar baixado; não desligue `HF_HUB_OFFLINE` |
| Healthcheck em `starting` por muito tempo | Primeira compilação | Acompanhe os logs; o `start_period` é de 20 min. O cache em `cache/vllm` acelera os próximos reinícios |
| `unhealthy` e reinícios | Erro no engine | `docker compose -p accessos-assistant logs --tail 300 vllm`; se repetir, `down` e investigue |
| Ferramenta vem como texto (`<tool_call>` / `<function=` em `content`) | Parser não reconheceu a chamada | Confira `--tool-call-parser qwen3_coder` nos logs do entrypoint; registre o caso em `eval/` (argumentos aninhados ou com aspas) |
| Resposta com `<think>` ou `reasoning` | Pensamento ligado | Confira `--default-chat-template-kwargs` no log do entrypoint; não envie `enable_thinking` no request |
| `LoRA rank ... is greater than max_lora_rank` | Adaptador com r > 16 | Treine com r=16 ou aumente `VLLM_MAX_LORA_RANK` e recrie |
| Adaptador carrega e a saída não muda | Nomes de módulos não mapeados (o vLLM pula em silêncio) | `./scripts/teste_carga_lora.sh` com `VLLM_LOGGING_LEVEL=DEBUG` (seção 11); `./scripts/load_adapter.sh vN --so-validar` confere o prefixo `base_model.model.model.language_model.layers.` |
| `/v1/load_lora_adapter` retorna 404 | Troca a quente desligada | `VLLM_ALLOW_RUNTIME_LORA_UPDATING=1` e recrie, ou use o caminho de recriar |
| `/v1/models` retorna 401 | `VLLM_API_KEY` definido | Envie `Authorization: Bearer` (os scripts já fazem isso) |
| Porta 8000 ocupada | Outro serviço no host | Troque `VLLM_HOST_PORT` no `.env` (os scripts leem do `.env`) |
| Primeira resposta lenta e as seguintes rápidas | Prefill do prefixo de ferramentas (milhares de tokens) | Esperado; o prefix caching do vLLM reaproveita o prefixo nas próximas |
| Memória da GPU 0 mudou depois da subida | Variação normal do FindFace ou vazamento de isolamento | Rode a prova da seção 10. Se algum PID do container aparecer na GPU 0, faça `down` imediato |

## 18. Checklist "apto para validação"

- [ ] Preflight aprovado e foto da GPU 0 guardada.
- [ ] `docker exec accessos-assistant-vllm nvidia-smi -L` mostra só a GPU 2.
- [ ] Healthcheck `healthy`; `ss` mostra só `127.0.0.1:8000`.
- [ ] `./scripts/smoke_test.sh` aprovado para a base; `prompt_tokens` anotado.
- [ ] Prova de isolamento da seção 10 com saída vazia; GPU 0 na mesma faixa.
- [ ] Teste de carga do adaptador (seção 11) aprovado por `./scripts/teste_carga_lora.sh`, e `VLLM_LOGGING_LEVEL` de volta a `INFO`.
- [ ] Adaptador final em `adapters/vN` com `./scripts/smoke_test.sh --modelo accessos-lora-vN` aprovado.
- [ ] Perfil `perfis/l4-emula-rtx4000ada.env` sobe e passa no smoke test (portabilidade para a RTX 4000 Ada).
