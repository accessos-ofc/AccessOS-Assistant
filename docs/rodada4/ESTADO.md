# Estado da rodada 4 (2026-12-08)

Retrato do que está implementado na branch `claude/project-thread-7l4itl` dos três repositórios, do que falta e dos passos no servidor GPU. O plano continua sendo `docs/PLANO_RODADA4.md`; os detalhes por área estão em `docs/rodada4/design-*.md`.

Nada disto está em produção. O Alphaville segue com o modelo v3 e o contrato v3 até a publicação pelo pipeline oficial, que depende do ok do Ulisses.

## 1. O que está pronto

### 1.1 Contrato v4 (`shared/`)

- `tools.json` com as 22 ferramentas na ordem canônica do plano §2.1, já com os cortes C1-C3.
- `tool_results.schema.json` com os resultados novos.
- `system_prompt.md` com as regras 1-16 da §3.
- Corpus da ajuda em `shared/ajuda/` (`corpus.json`, `telas.json`, `MANIFESTO.json`), gerado por `make ajuda-corpus`.
- SHA-256: `tools` `25ce7185…d02`, `results` `661eabf2…935e`, `prompt` `241d75fb…209f` (cadastro da placa vista pela câmera: `veiculo_cadastrado`, regra 11).
- A cópia em `AccessOS-backend/src/module/assistant/contract/` é byte a byte igual. As constantes de `assistant-contract.ts` batem, e o spec confere as duas pastas.
- Prefixo estimado (`training/medir_prefixo.py`, chars/3,5): **~13.438 tokens** com a lista inteira, abaixo do teto de 13.500 da §2.5. Por perfil: 12.869 (21 ferramentas), 12.343 (19) e 9.768 (16). O número real sai de `tokens` (§3, passo 3).

### 1.2 Backend (`src/module/assistant/`)

- As 21 ferramentas de dados estão no despacho de `AssistantToolsService`, todas só de leitura. `consultar_ajuda` está em `ASSISTANT_LOCAL_TOOLS`: o agente executa e relata por `assistant:tool:local`.
- Fase 0:
  - convites `PENDING` + `PENDING_APPROVAL`;
  - leitura de convites e de `resumo_turno` sem escrita;
  - unidade do anfitrião.
- Fase 1:
  - seções como políticas (`SECOES_DE_POLITICA`) e `avaliar()` sem exceção;
  - `normalizarArgumentos`;
  - `casaUnidade`;
  - `RTLS_SITE_SCOPE`;
  - leituras novas nos serviços;
  - `ferramentasDisponiveis`, com cache, enviado em `assistant:pergunta.ferramentas` só quando o agente declara o recurso;
  - `assistant:tool:local`, `link_ajuda` e o `tela.menu` saneado.
- Teste "sem escrita": todas as ferramentas, de `EXEMPLOS` (§4.1-0.5), rodam com `testing/prisma-somente-leitura.ts`, e os serviços reais novos (agenda, encomendas, estacionamento, procedimentos, dispositivos, comunicados, equipe, plantas, rastreamento, beacon) têm testes próprios.
- O spec de políticas compara cada política com os metadados reais dos controllers e com as telas do PWA.
- Links: `CHAVES_DO_LINK` é igual, tela por tela, às chaves que os parsers de `AccessOS-pwa/src/lib/assistant-deep-link.ts` leem. Conferido nesta revisão para as 19 rotas.

### 1.3 PWA

- Parsers de link da rodada 4, com efeito nas páginas: Planta baixa, Mapa ao vivo/trajetória, Dispositivos RTLS (aba Alertas), Eventos, Áreas comuns, Entregas, Dispositivos, Comunicados, zona do Estacionamento e painel de vagas do Dashboard.
- `LINK_LABELS` das telas novas.
- Bloco "Em turno agora no posto" no Livro de turnos.
- Fase 0: aba Pendentes completa em Visitantes e datas locais em Áreas comuns.

### 1.4 Agente (`agent/`)

- Lista `ferramentas` por pedido, com fallback para a lista inteira.
- `consultar_ajuda` local: BM25 sobre o corpus, links da Wiki e `neutralizar`. A ordem dos lotes é mantida.
- `link_ajuda` nunca sobrepõe o link de uma ferramenta de dados.
- `fontes` separadas por seção.
- O `hello` declara os recursos `ferramentas` e `ajuda`.

### 1.5 Avaliação (`eval/`)

- Q172-Q283 (112 perguntas novas), Q284-Q287 (bloco `placa_cadastro`) e as expectativas da §5.2 nas Q001-Q171.
- Mock com as 22 ferramentas: as 21 de dados e mais `consultar_ajuda`. Os links têm o formato do backend, conferido rota a rota contra `CHAVES_DO_LINK`.
- `chave_da_politica` e perfis por usuário (`ferramentas_disponiveis`).
- `--lista-filtrada` e `--busca-ajuda`.

### 1.6 Dataset e treino (`training/`)

- Cenários da rodada 4 com peso × 0,75 e piso de 0,2, `ferramenta_ausente` e remarcações da placa.
- Campo `ferramentas` por exemplo: 35% com a lista inteira e 65% com perfis.
- Guarda de tamanho: o gerador sorteia de novo o exemplo acima de `max_seq_length − 256`.
- Compactação do histórico igual à do backend com 10.000 caracteres.
- `max_seq_length` 16.384. `train.py` e `run_eval.py` filtram `shared/tools.json` por `ferramentas`.

## 2. Verificação de integração (esta revisão)

| Verificação | Resultado |
|---|---|
| `contract/` do backend × `shared/` | idênticos byte a byte; `assistant-contract.spec.ts` passa |
| Ferramentas de `tools.json` no backend, no agente e no mock | 21 no despacho do backend + `consultar_ajuda` no agente; 22 no mock |
| Chaves de link: backend × PWA × mock | iguais nas 19 rotas, depois da correção de `comunicados` no mock e no dataset (abaixo) |
| Agente: `python3 -m unittest testes.test_nucleo testes.test_ajuda testes.test_transporte` (em `agent/`) | 99 testes OK, inclusive o de ponta a ponta com `backend_falso` e a lista de ferramentas por pedido. Exige `python-socketio` e `aiohttp` |
| `python3 eval/testes.py` | 47 OK |
| `eval/run_eval.py --dry-run --busca-ajuda` | 100% (287 perguntas); recall@3 da ajuda 100% (66 consultas) |
| `eval/run_eval.py --dry-run --lista-filtrada` | 100% |
| `training/testes_train.py` | 7 OK |
| `generate.py --n 14000 --seed 3407` | 14.000 exemplos (12.600 + 1.400), 126 rejeitados, 21,4% de conteúdo novo, sem vazamento e sem cobertura abaixo do mínimo; maior exemplo estimado em 16.083 tokens (limite 16.128) |
| `validate.py --max-erros 5` nos 14.000 | `ok: true`: 12.600 + 1.400 linhas válidas, 0 inválidas, nenhum parâmetro ou enum abaixo de 10 ocorrências |
| Backend `npx jest src/module/assistant` | 25 suítes, 1.366 testes OK |
| PWA `npm test` | 1.877 testes OK |

Correções feitas nesta revisão:

- O mock e o dataset emitiam `/porteiro/comunicados` sem query. O backend emite `?comunicado=<id>` quando sobra exatamente um comunicado, e o PWA já lê esse parâmetro. Mock, gerador e `PROTOCOLO_AGENTE.md` §4.3.1 foram alinhados ao backend.

Chamadas por ferramenta no treino (validate.py): `resolver_entidade` 3.098, `contar_passagens` 1.910, `buscar_passagens` 1.854, `alarmes` 1.234, `observacoes_lpr` 1.076, `ocorrencias` 999, `eventos_camera` 969, `resumo_turno` 699, `veiculo_por_placa` 692, `visitas_abertas` 627, `contar_observacoes_lpr` 609, `consultar_pessoas` 590, `ultima_passagem` 522, `historico_placa` 429, `consultar_ajuda` 409, `encomendas` 294, `agenda` 238, `rastreamento` 223, `estacionamento` 193, `status_dispositivos` 163, `comunicados` 80, `plantas` 60. Perfis: lista inteira 5.053, condomínio com câmeras 3.403, porteiro sem câmeras 2.113, logística com RTLS 1.795, condomínio básico 1.636. A geração leva ~1,5 min, e a validação, alguns minutos.

## 3. Commits por repositório (branch `claude/project-thread-7l4itl`)

**AccessOS-Assistant**

| Hash | Assunto |
|---|---|
| `bcfd0ee` | Docs: plano da rodada 4 e desenhos revisados por área |
| `ea256a8`, `31c247b` | Avaliação: item 0.8 (rotas reais do PWA, PENDING com PENDING_APPROVAL) |
| `8e2862f`, `12d5eef`, `9084778`, `957fb5d` | Contrato v4, protocolo e medição do prefixo |
| `ce2acae`, `a41fd30` | Ajuda (corpus, BM25, `consultar_ajuda` local) e agente (ferramentas por pedido, `link_ajuda`) |
| `425d0af`, `1ba82cc`, `b3661d4`, `a3a7dae`, `67fe453`, `67a0df8` | Avaliação: mundo e mock, expectativas §5.2, lista filtrada, Q172-Q283, dry-run |
| `57cdef5`, `4f35d09`, `cc3b463`, `5624fea`, `dfbd11f` | Dataset, `validate.py` e treino (perfis, guardas, 16.384) |
| `29a9983`, `51fb8e8` | Link de comunicados igual ao backend (mock, dataset e protocolo) |

**AccessOS-backend**

| Hash | Assunto |
|---|---|
| `5bcc60fc`, `91926bcd`, `ae7a1a93`, `04e59a24` | Fase 0: convites e `resumo_turno` só leem, unidade do anfitrião, ajustes |
| `4bc142d8`, `0b793883` | Contrato v4, fundação (seções, normalização, unidades) e protocolo da rodada 4 |
| `06cf968a`, `4d7971d6` | `historico_placa` e `HIKVISION_LPR` |
| `d61c53f6`, `455719e6` | `agenda` e `visitas_abertas` v4 |
| `e09b0237`, `8e55cdf1` | `encomendas`, `estacionamento` e `alarmes` modo procedimento |
| `2800a4c1`, `1f3cb1f1`, `6d7527b3` | `status_dispositivos`, `comunicados` e `resumo_turno` modo equipe |
| `8a595233`, `b6137af0` | `plantas`, `rastreamento` e `resolver_entidade` beacon |
| `f0ddf349` | Política: cada regra barra sozinha; telas do PWA na paridade |

**AccessOS-pwa**

| Hash | Assunto |
|---|---|
| `41294ea` | Fase 0: aba Pendentes e datas locais em Áreas comuns |
| `66f930c`, `9f73ece` | Link de alarmes |
| `1652ece`, `1622db1`, `c673b47`, `f1d2a6e` | Parsers e páginas da rodada 4 |
| `060f767` | Bloco "Em turno agora no posto" |
| `ddcafbf`, `c4ca48d` | StrictMode e trajetória sem período |

## 4. Lacunas conhecidas

1. **PWA da ajuda (plano §4.3 item 10).**
   - Não existe `assistant-menu-context`, e o PWA não manda `tela.menu`.
   - `link_ajuda` é ignorado por `parseAssistantResposta`, ou seja, não há botão "Abrir na Wiki" nem `resolveAssistantHelpLink`.

   Backend e agente já aceitam e repassam os dois. Sem o menu, a ajuda responde sem o caminho do menu do usuário; sem o botão, o link da Wiki não aparece. Precisa sair antes de publicar a v4.
2. **Histórico em produção.** O dataset compacta o histórico em 10.000 caracteres, mas o padrão do backend continua 16.000. Na publicação da v4, defina `ASSISTANT_HISTORY_MAX_CHARS=10000` no ambiente do backend (plano §6.3).
3. **Prompt estático e prefix cache (§2.4).** Não adotado: o prompt ainda começa com `{{agora}}`. Depende de medir `vllm:prefix_cache_hits` no vLLM 0.34 com o modelo híbrido.
4. **Fase 0.9 e 0.10.** Os issues de rotas fracas e as conferências só de leitura no banco do Alphaville (fusos, telemetria Heimdall, leitores Bravas/Sonoff) não foram feitos aqui, porque exigem acesso de produção.
5. **Wiki.** As 20 lacunas de artigos (design-ajuda §11) são de quem cuida da documentação. Sem artigo, a ajuda responde só com o caminho do menu.
6. **Decisões do Ulisses (§7.2).** Continuam abertas: treino de ~30 h, nomes de terceiros, publicação da fase 0, domínio oficial da Wiki e vocabulário da placa.
7. **Números reais.** Tokens reais, VRAM a 16.384, tempo de treino e os quatro critérios de portão da §5.3 só saem no servidor GPU (§5).

## 5. Passos no servidor GPU

O v3 continua servido na GPU 2, e nada aqui o derruba. O treino usa as GPUs 3+4 (`TRAIN_GPU_UUID` e `TRAIN_GPU_UUID_2` no `deploy/.env`, mesmo nó NUMA). A GPU 0 nunca é usada.

```bash
cd /srv/dados/accessos-assistant/AccessOS-Assistant   # repositório no disco de dados (RUNBOOK N2)
git fetch origin && git checkout claude/project-thread-7l4itl && git pull --rebase
deploy/nativo/status.sh                                  # vLLM v3 só na GPU 2, vigia ativa
```

1. **Dataset (sem GPU).** Passe `14000`, porque o padrão do script é 4.000:

   ```bash
   deploy/nativo/treinar.sh gerar 14000
   ```

   Confira `${TRAIN_DATA_DIR}/stats.json`: `fracao_novos_r4` ≈ 0,21, `vazamento` vazio e `cobertura_abaixo_do_minimo` 0. A validação vai para `validacao.json`, e o script aborta se ela reprovar.
2. **Replay geral PT-BR.** Se `${TRAIN_DATA_DIR}/geral_ptbr.jsonl` da rodada 3 ainda existir, ele serve. Se não existir:

   ```bash
   deploy/nativo/treinar.sh destilar     # usa a BASE (accessos-assistant) servida na GPU 2
   ```

3. **Medição de tokens (sem GPU, portão §2.5):**

   ```bash
   deploy/nativo/treinar.sh tokens tokens-r4      # ou: training/run_train.sh tokens tokens-r4
   ```

   Em `treino/output/tokens-r4/dados.json`:
   - `prefixo_system_tools_tokens.max` precisa ficar **≤ 13.500**. Acima disso, aplique os cortes de reserva da §2.3 em ordem, regenere e meça de novo.
   - `descartados_por_tamanho` precisa ficar ≤ 1% por categoria.
4. **Smoke a 16.384**, com `max_seq_length: 16384` já em `training/config.yaml`. Primeiro o pior caso de VRAM, depois a taxa normal:

   ```bash
   TREINO_NUM_GPUS=2 deploy/nativo/treinar.sh smoke smoke-r4-longos --mais-longos
   TREINO_NUM_GPUS=2 deploy/nativo/treinar.sh smoke smoke-r4
   ```

   Em `relatorio.json` de cada um, a VRAM de pico precisa caber na L4 com margem, e os tokens/s e h/época dão a estimativa do completo (plano: ~30 h). Se der OOM, use `max_seq_length: 14336` com os cortes de reserva da §2.3 e volte ao passo 1.
5. **Treino completo DDP nas GPUs 3+4:**

   ```bash
   TREINO_NUM_GPUS=2 deploy/nativo/treinar.sh completo accessos-lora-v4 --nao-seguir
   tail -F /srv/dados/accessos-assistant/logs/treino-atual.log
   # parar: deploy/nativo/parar_treino.sh ; retomar: TREINO_NUM_GPUS=2 deploy/nativo/treinar.sh completo accessos-lora-v4 --retomar
   ```

6. **Adaptador no vLLM da GPU 2, sem tirar o v3.** Use um diretório novo para a versão:

   ```bash
   mkdir -p deploy/adapters/v4
   cp /srv/dados/accessos-assistant/treino/output/accessos-lora-v4/adapter/adapter_{config.json,model.safetensors} deploy/adapters/v4/
   deploy/scripts/load_adapter.sh v4 --so-validar
   deploy/scripts/load_adapter.sh v4 --nome accessos-lora-v4   # a quente (VLLM_ALLOW_RUNTIME_LORA_UPDATING=1), sem --descarregar
   deploy/scripts/smoke_test.sh --modelo accessos-lora-v4
   ```

   Com `--max-loras 1`, os dois adaptadores ficam carregados, mas cada lote usa só um deles. Por isso rode as avaliações com `--paralelo 1`, como já é o padrão.
7. **Avaliação.** São as quatro execuções da §5.3; o portão de publicação está na §5.3:

   ```bash
   deploy/nativo/avaliar.sh --dry-run --busca-ajuda                                        # sanidade: 100%
   deploy/nativo/avaliar.sh --rotulo v4-inteira  --modelo accessos-lora-v4                 # (a) 22 ferramentas
   deploy/nativo/avaliar.sh --rotulo v4-filtrada --modelo accessos-lora-v4 --lista-filtrada  # (b) por perfil
   deploy/nativo/avaliar.sh --rotulo v3-gabarito-v4 --modelo <nome servido do v3> \
       --ids "$(seq -f 'Q%03g' -s, 1 171)"                                                 # (c) base de comparação
   deploy/nativo/avaliar.sh --busca-ajuda                                                  # (d) busca sem LLM
   deploy/nativo/avaliar.sh comparar eval/results/v4-inteira.json eval/results/v4-filtrada.json --saida eval/results/v4_inteira_vs_filtrada.md
   ```

   Metas da §5.3:
   - Q001-Q171 ≥ (c) − 2 p.p. e nunca abaixo de 89%;
   - Q172-Q283 ≥ 88%, com nenhum bloco abaixo de 75%;
   - (b) ≥ (a) − 1 p.p.;
   - segurança com tolerância zero;
   - `ajuda_indevida` ≤ 3% e `rotulo_inventado` ≤ 2%;
   - TTFT p95 registrado.
8. **Publicação.** Só pelo pipeline oficial e com o ok do Ulisses. Saem juntos:
   - backend e agente com o contrato v4;
   - PWA, inclusive a lacuna 1 da §4;
   - `ASSISTANT_HISTORY_MAX_CHARS=10000`.

   O backend recusa agente com SHA de contrato diferente: o v3 e o agente v3 não funcionam com o backend v4, e vice-versa.
