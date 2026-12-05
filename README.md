# AccessOS Assistant

Assistente em linguagem natural do AccessOS. Um LLM servido por vLLM, rodando
apenas em GPUs ociosas de um servidor local, responde perguntas do PWA
("quantas vezes a placa ABC1D23 passou pela entrada principal?", "última
passagem da Marina Quintela") chamando ferramentas somente leitura que executam no
backend do AccessOS com as permissões do usuário.

Arquitetura completa: [docs/ARQUITETURA.md](docs/ARQUITETURA.md).

## Princípios

1. O modelo não acessa banco de dados: só pede ferramentas, e o backend aplica
   tenant, permissões e escopo de site.
2. O fine-tuning (LoRA) ensina vocabulário do AccessOS e uso de ferramentas;
   nenhum dado real de pessoa entra nos pesos.
3. O agente abre uma conexão de saída `wss://` para o backend, no mesmo padrão
   das controllers. O vLLM nunca é exposto fora do host.
4. V1 é somente leitura.
5. Deve caber em uma RTX 4000 Ada (20 GB).

## Isolamento de GPU (regra dura)

Este serviço **não pode** impactar os serviços existentes nem usar GPUs em uso.
No servidor atual a GPU 0 é do FindFace e nunca deve ser usada. No modo nativo
(padrão, sem Docker) cada processo recebe só `CUDA_VISIBLE_DEVICES=<UUID>` e é
conferido por PID no `nvidia-smi` (antes, durante a subida e por uma vigia
contínua); no modo Docker, os containers fixam a GPU por UUID
(`NVIDIA_VISIBLE_DEVICES=<UUID>`), porque o runtime padrão do Docker no host é
`nvidia` e entregaria todas as GPUs.

## Disco (regra dura)

O assistente inteiro (repositório, uv, Python, venvs, modelo, caches, logs e
treino) vive no disco de dados `/srv/dados`. O disco do sistema (`/`, com
`/var/lib/docker` e `/home`) não recebe nada: os scripts do modo nativo recusam
rodar se `ASSISTANT_DATA_DIR` estiver no mesmo sistema de arquivos de `/`, e o
Docker de produção não é alterado. Ver [deploy/nativo/README.md](deploy/nativo/README.md).

| Papel | GPU |
| --- | --- |
| Servir modelo (vLLM) | 2 |
| Fine-tuning / avaliação | 3 |
| Reserva | 1 e 4 |

Os UUIDs das GPUs ficam no `.env` local do servidor (fora do Git).

## Estrutura

| Pasta | Conteúdo |
| --- | --- |
| `deploy/` | runbook, modo nativo (`deploy/nativo/`, padrão) e compose (alternativa) do vLLM (etapa 2) |
| `agent/` | serviço que conecta ao backend por WebSocket e orquestra ferramentas (etapa 3) |
| `training/` | dataset e scripts de LoRA (etapa 4) |
| `eval/` | conjunto fixo de perguntas e métricas |

## Etapas

1. Mapeamento e arquitetura (este commit)
2. vLLM isolado e escolha do modelo base
3. Integração backend + PWA e validação em um site
4. Fine-tuning LoRA e portabilidade para RTX 4000 Ada
