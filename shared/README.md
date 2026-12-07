# shared/ — contrato das ferramentas (versão 1)

Estes três arquivos são a **fonte única** do que o assistente pode consultar e
de como ele se comporta. Agente, dataset de fine-tuning, avaliação e backend
leem daqui; nada deve redefinir ferramentas em outro lugar.

| Arquivo | Conteúdo | Quem usa |
| --- | --- | --- |
| [`tools.json`](tools.json) | Lista de ferramentas no formato OpenAI `tools` (nome, descrição PT-BR com quando usar e quando não usar, parâmetros em JSON Schema) | `agent/` envia ao vLLM; `training/` gera chamadas válidas; `eval/` confere nome e argumentos; backend valida a entrada |
| [`tool_results.schema.json`](tool_results.schema.json) | JSON Schema (draft 2020-12) do **retorno** de cada ferramenta, com envelope comum e formato de erro | backend produz; `training/` gera resultados sintéticos válidos; `eval/` monta os mocks |
| [`system_prompt.md`](system_prompt.md) | Prompt de sistema com placeholders `{{agora}}`, `{{timezone}}`, `{{site}}`, `{{usuario}}` | `agent/` preenche a cada pergunta; `training/` usa o mesmo texto em todos os exemplos |

Regra de mudança: qualquer alteração em um destes arquivos muda a versão do
contrato e exige regenerar o dataset, refazer o LoRA e rodar a avaliação de
novo. O modelo aprende exatamente estes nomes, descrições e campos.

## Ferramentas

| Ferramenta | Endpoint(s) reaproveitados no backend | Observação |
| --- | --- | --- |
| `resolver_entidade` | `GET person/search`, `GET parking/tags/list/page`, sites do usuário, `locations`, `acs_devices`, `camera_devices`, `condominium_apartments` | Um único ponto para transformar nome em ID; devolve `ambiguo` |
| `buscar_passagens` | `GET access-events` (`AccessEventsQueryDto`) | `access_only=true` sempre (ignora estado de relé SONOFF/TASMOTA e LPR sem decisão) |
| `contar_passagens` | `GET access-events` com `limit=1` → `meta.total` e `meta.summary` | `agrupar_por` exige consulta agregada nova sobre `accessEventReadScopeSql` |
| `ultima_passagem` | `GET presence/person/:id` (pessoa); `GET access-events` com `limit=1` (placa) | Pessoa inclui RTLS; placa vem dos logs de acesso |
| `observacoes_lpr` | `GET camera-analytics/events?type=vehicle_attributes&include_intelligence=true` | `analytics-lpr/sites/:id/vehicle-observations` só cobre 24 h e 30 itens; o endpoint de eventos aceita período, câmera, busca e velocidade |
| `veiculo_por_placa` | `GET parking/sites/:siteId/vehicle-by-plate`, `GET parking/tags/:tagId`, `GET parking/sites/:siteId/vehicle-alerts`, lista de bloqueio LPR | Alertas cobrem as últimas 24 h (limite do backend) |
| `eventos_camera` | `GET camera-analytics/events` e `GET camera-analytics/events/summary` | Resumo usa `days` (1–31) e `tz_offset_minutes` do fuso do site |
| `ocorrencias` | `GET incidents` e `GET incidents/metrics` | `minhas=true` vira `mine=true` |
| `alarmes` | `GET alarm-center` (`ListAlarmsDto`) e `GET alarm-center/metrics` | `minha_fila=true` vira `audience=MY_QUEUE` |
| `resumo_turno` | `GET operator-shifts/current`, `GET shift-book/entries`, `GET shift-book/pending-items?status=OPEN` | Sem turno aberto, período padrão é 12 h |
| `visitas_abertas` | `GET operator/visitor-invites/active` (e `?status=PENDING`) | Ferramenta extra, justificada abaixo |
| `consultar_pessoas` | `GET person/list/page` (`PersonService.findSummariesPage`), com filtros novos só de nome, tipo de pessoa e unidade | Ferramenta extra (rodada 3), justificada abaixo; acrescentada no fim da lista |

### Por que `visitas_abertas`

"Quais visitantes estão liberados agora?" e "o prestador do 204 já chegou?"
são perguntas frequentes de portaria e nenhuma das dez ferramentas iniciais
responde: convites ficam em `visitor_invites`, com validade, anfitrião e
situação próprios, e não aparecem em `access-events` até o convidado passar
numa leitora. O backend já tem o endpoint pronto
(`operator-visitor-invites.controller.ts`, filtros `site_id`, `kind`,
`status`) e já anexa `latest_access_event` só quando o usuário pode ver logs
de acesso do site. Atenção: `listOperatorInvites` chama
`processValidityForTenant`, que expira convites vencidos; é o mesmo efeito de
abrir a tela no PWA, mas o adaptador deve registrar isso na auditoria.

### Por que `consultar_pessoas`

"Quantas pessoas temos cadastradas?" e "quantos moradores ativos?" chegaram
em produção sem ferramenta que respondesse. `resolver_entidade(tipo='pessoa')`
só resolve IDs (`person/search` tem `LIMIT 6`, sem total real e sem unidade).
`consultar_pessoas` usa a mesma consulta paginada da tela `/porteiro/pessoas`,
então o `total` bate com a tela. Regras do contrato:

- `termo` é **só nome**: o backend usa um predicado próprio, só sobre o nome
  (sem os ramos de e-mail, CPF e matrícula da busca da tela) e recusa com
  `PARAMETRO_INVALIDO` termo com menos de 2 caracteres (depois do trim), sem
  letra, com `@` ou com mais de 2 dígitos;
- `tipo_pessoa` é comparado sem acento e sem caixa com os tipos do site
  (`person_type_definitions`); tipo desconhecido devolve
  `ENTIDADE_NAO_ENCONTRADA` com a lista dos tipos do site;
- `unidade_id` vem de `resolver_entidade(tipo='unidade')`;
- itens = `{id, nome, tipo_pessoa, unidade, situacao, site_id}` e nada mais:
  nunca CPF, e-mail, telefone, documento ou foto;
- `link_tela` = `/porteiro/pessoas?status=ACTIVE|INACTIVE` (só `status`, que
  é o único filtro que a tela lê da URL); com `termo`, `tipo_pessoa` ou
  `unidade_id`, `/porteiro/pessoas` sem query, para a tela não mostrar outro
  total. `termo` e nome de pessoa nunca vão para a URL
  (`docs/PROTOCOLO_AGENTE.md` §4.3.1).

Nenhuma outra ferramenta extra foi criada: lista de bloqueio por placa cabe
em `veiculo_por_placa`, e passagens negadas por bloqueio cabem em
`buscar_passagens` com `motivo`.

## Mapeamento de parâmetros (modelo → backend)

Os parâmetros são em português para o modelo; o adaptador do backend traduz.

| Parâmetro | Campo no backend |
| --- | --- |
| `inicio` / `fim` | `from` / `to` (ISO-8601; o adaptador converte para UTC) |
| `pessoa_id` | `person_id` |
| `placa` | `subject_search` + `subject_type=VEHICLE` (access-events); `plate` (parking); `search` + `type=vehicle_attributes` (camera-analytics) |
| `unidade` | `unit_search` |
| `local_id` / `dispositivo_id` / `camera_id` | `location_id` / `device_id` / `camera_id` |
| `concedido` | `granted` |
| `motivo` | `reason` (comparação exata em maiúsculas) |
| `tipo_sujeito` | `subject_type` |
| `origem` (LPR) | `vehicle_kind`: `INTELLIGENCE_LPR`→`intelligence`, `HEIMDALL_LPR`→`heimdall_lpr`, `HEIMDALL_RADAR`→`radar` |
| `velocidade_min_kmh` / `velocidade_max_kmh` | `min_speed_kmh` / `max_speed_kmh` |
| `apenas_cadastrados` | `registered_only=true` |
| `tipo` (câmera) / `status_triagem` / `dias` | `type` / `triage_status` / `days` |
| `status` / `severidade` / `origem` (alarme) | `status` / `severity` / `source_module` |
| `janela_dias` | `window_days` |
| `categoria` (livro) | `category` |
| `tipo` / `status` (visitas) | `kind` / `status` |
| `termo` / `tipo_pessoa` / `unidade_id` / `situacao` (pessoas) | busca só por nome / ids de `person_type_definitions` / vínculo `structureLink` com a unidade / `status` |
| `limite` | `limit` (o adaptador nunca pede mais de 50) |
| `site_id` | omitido pelo modelo → site ativo da sessão; o backend sempre reaplica o escopo de permissão (`permissionSiteId`) |

Os enums foram copiados do código: `INCIDENT_STATUSES`, `ALARM_STATUSES`,
`ALARM_SEVERITIES`, `CAMERA_ANALYTICS_TYPES`,
`CAMERA_ANALYTICS_TRIAGE_STATUSES`, `SHIFT_BOOK_MANUAL_CATEGORIES` e as
categorias automáticas de `shift-book-feed.service.ts`,
`subject_type` de `AccessEventsQueryDto`, `analytics_lpr_direction` e a origem
de `VehicleObservation`. `motivo` não é enum porque `access_events.reason` é
texto livre por fabricante; a descrição lista os códigos de
`ACCESS_DENIAL_REASON_CATALOG` e os de placa.

## Convenções do retorno

- Envelope comum: `{ferramenta, fonte, site, periodo, total, itens, truncado}`,
  com `link_tela` e `avisos` opcionais. `itens` tem no máximo 50 entradas;
  `total` é sempre o total real do filtro.
- `periodo` é a janela efetivamente usada, com `padrao_aplicado=true` quando o
  backend aplicou o padrão (últimas 24 h, ou 12 h no livro sem turno aberto).
  Exceções definidas no contrato:
  - `ocorrencias` em `modo='lista'` sem `inicio`/`fim`: com `status` ou
    `minhas=true` não há filtro de período (`periodo=null`, situação atual);
    sem nenhum dos dois, últimas 24 h;
  - `veiculo_por_placa`: o cadastro é atual; com `incluir_alertas` (padrão),
    `periodo` é a janela de 24 h dos alertas de bloqueio (`padrao_aplicado=true`);
  - `visitas_abertas`, `ultima_passagem` e `consultar_pessoas`: sem período
    (`periodo=null`).
- `link_tela` (opcional) é o caminho de uma tela `/porteiro/...` do PWA, com
  filtros na query quando a tela sabe lê-los (contrato por tela em
  `docs/PROTOCOLO_AGENTE.md` §4.3); o modelo não precisa repeti-lo.
- Datas/horas saem no fuso do site (`-03:00`), para o modelo não fazer conta de
  fuso.
- Credenciais seguem a máscara da controladora (`********1234`); CPF só aparece
  em `resolver_entidade`, com a máscara de `person/search`
  (`***.456.789-**`). Placas saem normalizadas e sem máscara, como o backend
  já devolve a quem tem permissão de estacionamento ou câmeras. Código de TAG
  sai mascarado (o PWA hoje mostra completo).
- Textos escritos por pessoas (`titulo`, `descricao_resumo`, `texto`) são
  cortados em 500 caracteres e tratados como dado não confiável.
- Falha: `{ferramenta, erro: {codigo, mensagem}}`, com códigos
  `SEM_PERMISSAO`, `MODULO_DESABILITADO`, `PARAMETRO_INVALIDO`,
  `ENTIDADE_NAO_ENCONTRADA`, `PERIODO_MUITO_LONGO`, `TEMPO_ESGOTADO`,
  `INDISPONIVEL`.

## Compatibilidade com o vLLM

- `strict` não é usado: a maioria dos parâmetros é opcional e o modo estrito
  da OpenAI exige todos em `required`. Todas as ferramentas usam
  `additionalProperties: false`.
- Nenhum campo string combina `pattern`/`format` com `minLength`/`maxLength`,
  combinação que o backend xgrammar do vLLM não aceita na decodificação guiada
  ("string + format/pattern + length constraint is unsupported by xgrammar",
  https://docs.vllm.ai/en/stable/api/vllm/v1/structured_output/backend_xgrammar/).
- Validação local:
  ```bash
  python3 -c "import json; from jsonschema import Draft202012Validator as V; \
  [V.check_schema(t['function']['parameters']) for t in json.load(open('shared/tools.json'))]; \
  V.check_schema(json.load(open('shared/tool_results.schema.json'))); print('ok')"
  ```

## Trabalho novo que o contrato pede ao backend

O contrato reaproveita endpoints existentes, mas o adaptador do namespace
`/assistant` ainda precisa:

1. Traduzir parâmetros, aplicar padrões de período e cortar em 50 itens.
2. Projetar os campos deste schema (sem CPF nas passagens, TAG mascarada,
   fuso do site, `motivo_descricao` com os rótulos de `accessEventReason.ts`
   do PWA).
3. Agregar `contar_passagens` por dia/local/dispositivo/motivo.
4. Unificar as buscas de `resolver_entidade` e marcar `ambiguo`.
5. Auditar por tenant: pergunta, ferramenta, parâmetros e número de linhas.
