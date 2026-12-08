# Design: plate records from every source ("passagens/registros de placa")

Status: design only. Nothing was edited, committed or pushed in any repo. Every file:line below was checked on branch `claude/project-thread-7l4itl` (working tree).

## 0. Recommendation

- **Add one tool, `historico_placa(placa, modo contar|listar|ultima, inicio, fim, local_id, agrupar_por, site_id, limite)`** (option b) (revisado: `limite` was missing from the signature). It returns two named sections, `acesso` and `cameras`. Each section has its own `fonte`, `periodo`, `total` and either data or an `erro`.
- **Use it only when a question about one full plate does not name the source.** When the source is named, use the existing tools.
- **Hikvision `lpr_plate` rows with decision `UNKNOWN` count as camera readings** (new origin `HIKVISION_LPR`). They go into the `cameras` section. The same small change should also put them into `observacoes_lpr` and `contar_observacoes_lpr`, so all three tools agree (§2, §4.5.4).
- **Cost:** about +1.6 KB compact in `tools.json` (about 450-650 tokens) plus about 0.35 KB in the prompt rules. In exchange, training examples on this path get shorter than with option (a), because they carry one compact result instead of two list results.
- **Rejected:** option (a), a prompt rule plus two parallel calls; works mechanically but is too fragile for a 9B model (§3). Option (c), a `todas_fontes` flag, fails silently, which is exactly today's bug.

---

## 1. What was verified

| Fact | Where |
|---|---|
| The passage tools always send `access_only: true`. | `AccessOS-backend/src/module/assistant/assistant-tools.service.ts:693` (`consultaDePassagens`) |
| `access_only` excludes `HIKVISION` + `lpr_plate` + `decision='UNKNOWN'`, as well as `SONOFF_STATE` and `TASMOTA_STATE`. | `access_events/access-event-read-scope.sql.ts:191-198` |
| Those Hikvision rows are flagged at ingest as `observationOnly`: no person is resolved for them, and they are not sent to the Event Center. They are passive camera sightings, not access decisions. | `controllers/controllers.service.ts:12216-12224` (person), `:5707-5713` (event-center skip) |
| `observacoes_lpr` reads `CameraAnalyticsService.listEvents` (`vehicle_attributes`, Heimdall only after projection) plus Intelligence observations. Its `total` is `itens.length` and is **not** the real total. | `assistant-tools.service.ts:909-980` (`total: itens.length` at line 970); `assistant-projections/lpr.ts:54` (Heimdall only) |
| `contar_observacoes_lpr` calls `summarizeVehicleReadings`, which runs a UNION of `heimdallReadingsSql` and `intelligenceReadingsSql`, with a 31-day cap. Neither tool reads `access_events`. So the Hikvision UNKNOWN rows are returned by **no** tool. | `camera_analytics/camera-analytics.service.ts:2704-2739`; `vehicle-readings-summary.sql.ts:30,79-90,111-143,278-281`; `analytics_lpr/analytics-lpr.service.ts:1149-1168` |
| In the PWA, Hikvision and Alphadigi `lpr_plate` access events are treated as "LPR readers" in the plate station widget, which is gated on `VIDEO_MONITORING`. The Histórico screen shows them by default (`accessOnly` defaults to false). | `AccessOS-pwa/src/hooks/useLprAnalyticsData.ts:19-21,44-53`; `src/lib/lpr-analytics.ts:21-32`; `src/pages/porteiro/historico-link.ts:69` |
| Route permissions: `/porteiro/historico` needs `access-events`. `/porteiro/video-monitoramento*` needs `cameras` plus the `VIDEO_MONITORING` module guard. | `src/lib/operational-permissions.ts:63,70`; `src/router.tsx:494-505,572` |
| Policies today: passage tools need `access-events:view` with no module. LPR tools need `VIDEO_MONITORING` + `cameras:view`. Each tool has **one** policy, and one failure fails the whole call. | `assistant-tool-policies.ts:155-200`; `assistant-tools.service.ts:281-290,388-450` |
| The agent supports parallel calls (one batch per step). The limits are `max_passos=6` model requests and 6 tool calls per request. | `agent/accessos_agente/orquestrador.py:233,277-315`; `config.py:51`; `executor.py:65-83`; `docs/PROTOCOLO_AGENTE.md:173,407` |
| The final answer carries **one** `link_tela`: the last non-null one. | `orquestrador.py:303-304`; `PROTOCOLO_AGENTE.md:461` |
| The model has been trained on parallel calls: `placa_x_acesso` (weight 2.0) emits `observacoes_lpr` + `buscar_passagens` in one turn about 70% of the time. | `training/dataset/generate.py:4518-4565`, `ctx.chamar` at `:1841-1866` |
| History keeps tool results: at most 3 turns and 16,000 characters, after which old tool messages are dropped. | `PROTOCOLO_AGENTE.md:194-205` |
| Eval `sequencia` mode fails when an unexpected extra tool is called. | `eval/run_eval.py:710-727` |
| (revisado) The 31-day cap of `contar_observacoes_lpr` is `assertVehicleReadingsWindow`, a `BadRequestException` that the assistant maps to `PARAMETRO_INVALIDO` (not `PERIODO_MUITO_LONGO`). `observacoes_lpr` with `placa` over 31 days also throws `PARAMETRO_INVALIDO`. `PERIODO_MUITO_LONGO`'s default message says "92 dias". | `vehicle-readings-summary.sql.ts:30,79-88`; `assistant-tools.service.ts:894-907` (`paginacao`), `:447-466` (`erroDe`); `assistant-tool-errors.ts:65-66` |
| (revisado) When the site has no Intelligence access (or the actor is not `TENANT_USER`), `readIntelligence` returns `[]` and `summarizeVehicleReadings` falls back to `readingsSource([heimdall])`; with `kinds=[]` and no Intelligence it returns zeros. Any extra UNION part must be added to **both** paths. | `camera-analytics.service.ts:2679-2697,2716-2739` |
| (revisado) `readingsSource` is a `UNION ALL` whose parts must project the same columns in the same order. | `vehicle-readings-summary.sql.ts` (`readingsSource`, comment above it) |
| (revisado) Section error texts come from `MODULO_DE`/`MODULO_NOME`, keyed by tool name; the dataset trained on those exact texts. | `assistant-tool-errors.ts:1-12,55-86` |
| (revisado) Other plate scenarios in the dataset that currently teach "generic plate question → passage tool": `placa_local_contar` (`generate.py:394`), `periodo_longo_placa` (`:605`, `:1266`), `oca_dias_placa`/`oca_locais_placa` (`:3350`, `:3375`), `escl_placa_contar/lista/ultima` (`:7327-7347`), `escl_hist_placa` (`:7375`), the `VAR_T_EXTRA` copies of `passagens_placa`/`contar_placa`/`ultima_placa` (`:736`, `:792`, `:828`), and the long multi-turn generator (`:6650-6670`, `:5917-5924`). | `training/dataset/generate.py` |
| (revisado) Mock `porteiro_restrito.sem_permissao` lists **tool names** (`veiculo_por_placa`, `observacoes_lpr`, `contar_observacoes_lpr`). | `eval/mock_backend/mundo.py:575-577` |
| (revisado) Mock event UUIDs are drawn from one RNG stream in sorted order inside `_finalizar`, so inserting events shifts the UUIDs of every later event. | `eval/mock_backend/mundo.py:1214-1222` |
| In the mock world, every gate plate event also creates a camera reading 2 s earlier, so most plate counts are equal in both sources. There are no Hikvision reader events yet. | `eval/mock_backend/mundo.py:1224-1239` |

---

## 2. Where Hikvision `lpr_plate` + `UNKNOWN` belongs

**Decision: it is a camera reading.** It goes in the `cameras` section of `historico_placa`, with `origem = "HIKVISION_LPR"`. It also goes into `observacoes_lpr` and `contar_observacoes_lpr`, with the same new `origem` value.

Why:
1. The backend already treats it as observation only: no person resolved, no Event Center dispatch, and excluded from `access_only`.
2. The PWA's own LPR station groups these rows with the LPR reader feed, not with access decisions.
3. The user asks "did the camera see it?", not "was it let in?". A reading with no decision does not answer "teve acesso".

**Permission.** The rows live in `access_events`, so the backend route for them is `GET /access-events` (`access-events:view`). As camera readings, they also sit behind `VIDEO_MONITORING` + `cameras:view`. The Hikvision part is therefore included **only when the user has both**. Otherwise it is left out, with the warning `avisos: ["Leituras do leitor Hikvision não incluídas: sem permissão de Logs de acesso."]`. This is never weaker than either screen.

(revisado) **When the Hikvision part is left out regardless of permission:** whenever the query cannot apply to it. That is `camera_id` given (a reader has no camera), any speed filter or `ordenar_por=velocidade_max` (no speed), and `origem` set to anything other than `HIKVISION_LPR`. With `origem=HIKVISION_LPR`, only this part runs: no Heimdall and no Intelligence. `apenas_cadastrados=true` also excludes it, because the cross-rule at `assistant-tools.service.ts:347-356` already restricts that filter to `INTELLIGENCE_LPR`.

(revisado) **Warning wording:** the warning should not name the missing permission. Use "Leituras dos leitores de placa ligados às controladoras não incluídas: sem permissão." The section's numbers are still correct for what this user may see.

---

## 3. Comparing the three options

| | (a) Prompt rule + two parallel calls | **(b) New `historico_placa`** | (c) `todas_fontes` flag on the 3 passage tools |
|---|---|---|---|
| Model decision | "Source named?" **plus** picking the right pair (`buscar`+`observacoes`, `contar`+`contar_observacoes`, `ultima`+`observacoes(limite=1, inicio=-31d)`) **plus** copying the same arguments into both calls | "Source named?" only | "Source named?" plus remembering to set the flag |
| Failure when the model slips | Wrong pair gives wrong numbers: `observacoes_lpr.total` is not a total, and its default 24 h window misses an "última leitura" older than that. A forgotten second call means today's bug. | Picks the old tool, giving a correct single-source answer (today's behaviour) | Flag forgotten gives today's bug, silently |
| Windows | 92 days for access vs 31 days for cameras: one call fails the whole turn | Errors are per section: access still answers | Same as (b), but inside 3 tools |
| Location ("pela Entrada Norte") | Access needs `local_id`. Cameras have no location filter, so the model needs `resolver(camera)` and possibly several cameras. That is 4-5 calls; Q140 then needs `site` + `local` + `camera` + 2 = 5 of the 6 allowed. | `local_id` filters both sources, so Q140 takes 3 calls | `local_id` has to be mapped for cameras inside 3 tools |
| Steps used | 2 (batch + answer), 3-4 with resolvers | 2, or 3 with a resolver | 2 |
| Context and history | Two list results of up to 20 items each, about 4-8 KB per turn. This eats the 16 KB history budget and makes long training examples longer. | One compact result with ≤10 slim items per section, about 1.5-3 KB | Grows 3 result schemas |
| Permissions | Rule 9 ("do not work around errors") already handles one call failing | Errors per section, in one place | Per section, in 3 places |
| Schema cost | About 0.5 KB of prompt plus about 0.3 KB of description edits | About +1.6 KB tool plus 0.35 KB prompt | About 0.4 KB params plus result-schema growth in 3 tools |
| Tool count | 13 | 14 (15 with the planned `consultar_ajuda`) | 13 |
| Follow-up "e nas câmeras?" | Must re-ask with the right tool | The data is already in the previous result; asking for detail goes to `observacoes_lpr` | Same as (b) |

**Choice: (b).** It is the only option where the 9B model makes one binary routing decision and the backend guarantees the pairing, the shared window, the real totals, the location filter and the per-section errors. The cost is one more tool (about 1.6 KB). Plate examples move out of the three passage-tool descriptions, which offsets about 0.1 KB. Training examples on this path also get shorter than with (a).

---

## 4. Spec: `historico_placa`

### 4.1 Questions it answers, and distractors

**Goes to `historico_placa`** (one full plate, no source named):
1. "A placa HGF6J71 passou por aqui hoje?" → `modo=contar`, today.
2. "Quantas vezes o RVK3B17 entrou esta semana?" → `contar`, week. "Entrou" is generic.
3. "Quantas vezes o carro QTA8F42 passou pela Entrada Sul nos últimos 7 dias?" → `resolver_entidade(local)` → `contar` with `local_id=4`.
4. "Me mostra os registros do QTA8F42 nesta semana, um a um" → `listar`.
5. "Qual o último registro do GZT-1234? Onde foi?" → `ultima`.
6. "Em quantos dias desta semana o RVK3B17 apareceu?" → `contar` with `agrupar_por=dia`.
7. "Este mês o RVK3B17 passou quantas vezes, e quantas pela Entrada Norte?" → `contar` with `agrupar_por=local`.
8. "Histórico do TRK4A21 na Portaria de Caminhões do Centro Logístico esta semana" → `resolver(site)` → `resolver(local, site_id)` → `contar` with `site_id` and `local_id`.
9. Tricky: "O carro KDU7E58 esteve aqui ontem?" → `contar`, yesterday. The answer: control de acesso 0, câmeras 1 (radar 87 km/h). It must not say "não esteve".
10. Tricky: "Puxa tudo do RVK3B17 dos últimos 60 dias" → `listar` or `contar` over 60 days. The access section answers; the camera section returns `erro PERIODO_MUITO_LONGO` with "no máximo 31 dias".

**Must go to other tools:**
- "A placa RVK3B17 teve acesso liberado hoje?", "Quantas vezes o FJP2C09 **tentou entrar**?", "último **acesso** do PLW9K40", "passagens do X **na cancela**", "**negativas** da placa X" → `buscar_passagens`, `contar_passagens` or `ultima_passagem` (access control named).
- "A **câmera** viu o HGF6J71?", "o **LPR** pegou o X?", "o **radar** flagrou o X a mais de 30?", "**leituras** do X" → `observacoes_lpr` or `contar_observacoes_lpr`.
- "De quem é a placa X?", "a placa X está bloqueada?" → `veiculo_por_placa`.
- "Quais veículos passaram hoje?" (no plate) → `buscar_passagens` with `tipo_sujeito=VEHICLE`. "Qual placa foi mais lida?" → `contar_observacoes_lpr` with `agrupar_por=placa`.
- "Quantas leituras a placa teve hoje?" (no plate given) → ask which plate (Q113). A partial plate ("final 23") → ask.
- Both sources named for correlation ("a câmera leu o X; ele passou na cancela?") → `buscar_passagens` (Q094). `historico_placa` is accepted as an alternative.
- (revisado) No plate, but a unit or person: "O carro do Bloco B 204 passou hoje?", "o carro da Marina entrou?" → `buscar_passagens` with `unidade` or `resolver_entidade(pessoa)` + `pessoa_id`. `historico_placa` requires a plate and must never get a plate guessed from the unit.
- (revisado) Grouping that `historico_placa` does not have: "separa por cancela as passagens do X" (`dispositivo`), "por quais motivos o X foi barrado" (`motivo`) → `contar_passagens` with `agrupar_por`. "Em que horário o X mais passa no radar" (`hora`) → `contar_observacoes_lpr`.

**(revisado) Tricky cases that stay on `historico_placa`:**
- Two plates: "O RVK3B17 e o GZT1234 passaram hoje?" → two parallel `historico_placa` calls in one step. Do not use one call with a "placa" list.
- Presence wording: "O caminhão TRK4A21 ainda está aqui?" / "já saiu?" → `historico_placa{modo:ultima}`. The answer says it is evidence of the last record, not a guarantee (same wording as `ultima_passagem`).
- Both intents in one question: "De quem é a placa X e ela passou hoje?" → `veiculo_por_placa` + `historico_placa` in parallel.

**(revisado) Confusable pairs for a 9B model.** These must be in the dataset as minimal pairs, with the same plate and period and only the source word changed:

| Goes to `historico_placa` | Goes elsewhere | Trap |
|---|---|---|
| "Quantas vezes o RVK3B17 passou hoje?" | "Quantos **acessos** o RVK3B17 teve hoje?" → `contar_passagens` | `contar_passagens` lists 'quantas vezes' in its USE examples (`tools.json` contar_passagens description) |
| "Quando foi a última **passagem** do TRK4A21?" (Q021) | "Qual o último **acesso** do TRK4A21?" → `ultima_passagem` | The tool is literally named `ultima_passagem`, so the model will be pulled toward it by the word alone |
| "**Passagens** do QTA8F42 nesta semana" | "Passagens do QTA8F42 **na cancela** nesta semana" → `buscar_passagens` | Same as above, with `buscar_passagens` |
| "O HGF6J71 passou por aqui hoje?" | "A **câmera** viu o HGF6J71 hoje?" → `observacoes_lpr` | — |
| "Quantas vezes o KDU7E58 passou esta semana?" | "Quantas vezes o KDU7E58 passou **no radar** esta semana?" → `contar_observacoes_lpr` | `contar_observacoes_lpr`'s `placa` description uses the example 'quantas vezes a placa X passou no radar' |
| "Último registro do GZT1234" | "**De quem** é o GZT1234?" → `veiculo_por_placa` | — |
| "O carro RVK3B17 entrou hoje?" | "O carro RVK3B17 **foi liberado** hoje?" → `buscar_passagens{concedido:true}` | — |
| "Histórico do MXL5H33 ontem" | "Histórico **de acesso** do MXL5H33 ontem" → `buscar_passagens` | the `passagens_placa` phrase bank currently holds both forms |

**Source vocabulary** (this goes into rule 11):
- **Access control:** cancela, portão, catraca, leitora, TAG, controle de acesso, acesso/acessos, liberado/a, negado/a, barrado, bloqueado na entrada, autorizado, "tentou entrar", motivo.
- **Cameras:** câmera, LPR, Intelligence, Heimdall, radar, velocidade/km/h, leitura/lida/leu, capturou, flagrou.
- **Generic** (uses `historico_placa`): passou, passagem, entrou, saiu, esteve, apareceu, registro, movimentação, histórico.

### 4.2 Decision and cost

- New tool (justified in §3). Compact JSON size is ~~1,661 B~~ **1,582 B** (revisado: re-measured with `json.dumps(separators=(',',':'), ensure_ascii=False)`, UTF-8), measured from the draft below. Using the training README ratio (`training/README.md:298`: ~30 KB of prefix ≈ 8-12 k tokens), that is about **450-650 tokens**.
- Edits elsewhere:
  - `buscar_passagens`: remove the example `'passagens da placa ABC1D23 nesta semana'` (-45 B).
  - `ultima_passagem`: replace `'quando a placa ABC1D23 entrou pela última vez'` with `'último acesso da placa X na cancela'` (about -5 B). (revisado: "liberado" would teach `apenas_concedidas=true` for every plate example.)
  - (revisado) `contar_passagens`: its USE list starts with `'quantas vezes'`, which matches "quantas vezes o X passou?" exactly. Change it to `'quantas vezes a pessoa X passou'` (+10 B).
  - (revisado) `contar_observacoes_lpr.placa` description: keep 'quantas vezes a placa X passou no radar'. It names the source, so it is a correct distractor.
  - Add `Placa sem fonte citada: historico_placa.` to the NÃO USE text of `buscar_passagens`, `contar_passagens` and `ultima_passagem` (+3 × 42 B).
  - Net about **+1.75 KB** in `tools.json`. (revisado: the draft entry measures **1,582 B** compact UTF-8, not 1,661 B. The net stays about +1.7 KB, about 4.5% of the current 38.4 KB file and 6% of its ~28.2 KB compact form.)
- Prompt: rule 11 grows by about **+0.35 KB**.
- If the length budget is tight: dropping `agrupar_por` saves about 90 B, but Q006 and Q008 would then need two calls. Not recommended.

### 4.3 `shared/tools.json` entry

Insert it after `ultima_passagem` (`tools.json:209`), so the plate tools stay together.

```json
{"type":"function","function":{"name":"historico_placa",
"description":"Registros de UMA placa nas duas fontes, em seções separadas: controle de acesso (cancelas, TAG) e câmeras (LPR e radar). USE quando a pergunta sobre a placa NÃO cita a fonte: 'a placa X passou hoje?', 'quantas vezes o X entrou esta semana?', 'último registro do carro X'. NÃO USE quando cita a fonte: cancela, acesso, liberado, negado, tentativa → buscar_passagens/contar_passagens/ultima_passagem; câmera, LPR, leitura, radar → observacoes_lpr/contar_observacoes_lpr.",
"parameters":{"type":"object","properties":{
 "placa":{"type":"string","pattern":"^[A-Za-z]{3}-?[0-9][A-Za-z0-9][0-9]{2}$","description":"Placa completa (ABC1234 ou ABC1D23)."},
 "modo":{"type":"string","enum":["contar","listar","ultima"],"default":"contar","description":"contar: totais. listar: registros um a um. ultima: último registro de cada fonte, sem período."},
 "inicio":{"type":"string","format":"date-time","description":"ISO-8601 com fuso. Sem inicio e fim: últimas 24 horas."},
 "fim":{"type":"string","format":"date-time","description":"ISO-8601 com fuso. Se omitido: agora."},
 "local_id":{"type":"integer","minimum":1,"description":"ID de resolver_entidade(tipo='local')."},
 "agrupar_por":{"type":"string","enum":["dia","local"],"description":"Só no modo contar."},
 "site_id":{"type":"integer","minimum":1,"description":"Omita para usar o site ativo."},
 "limite":{"type":"integer","minimum":1,"maximum":20,"default":5,"description":"Itens por seção no modo listar."}},
"required":["placa"],"additionalProperties":false}}}
```

**Cross-argument rules** (in `validarRegrasCruzadas`, `assistant-tools.service.ts:317`) (revisado: line):
- `agrupar_por` with `modo≠contar` → `PARAMETRO_INVALIDO` "agrupar_por só vale no modo contar".
- `inicio`/`fim` with `modo=ultima` → ignored, with the warning "O modo ultima não usa período." It is not an error: the 9B model often copies a period it heard.

**System prompt, rule 11** (`shared/system_prompt.md:22`). Replace its first sentence with:

> 11. **Ferramenta do domínio certo.** Pergunta sobre UMA placa que não cita a fonte (passou, entrou, esteve, registro, histórico) é `historico_placa`; responda as duas seções separadas, "Controle de acesso: …" e "Câmeras: …", cada uma com sua fonte e período, e nunca some os totais das seções (o mesmo carro aparece nas duas). Se o usuário citar a fonte, use só a ferramenta dela: cancela, portão, TAG, acesso, liberado, negado, tentativa → passagens (`buscar_passagens`, `contar_passagens`, `ultima_passagem`), que são só controle de acesso (leitoras, catracas, portões, cancelas, credenciais, TAG e facial); câmera, LPR, Intelligence, leitura e radar → `observacoes_lpr` (listar) e `contar_observacoes_lpr` (contar e ranquear). Seção com `erro`: explique o erro só daquela seção e responda a outra. …(rest of rule 11 unchanged)

Rule 2 needs no change: each section has its own `fonte`, `periodo` and `total`, so the existing wording applies per section.

### 4.4 `shared/tool_results.schema.json` $def

The result has no top-level `total` or `itens`. A top-level "total: 2" (the number of sections) would invite "2 registros". The schema description at the file head should then read: "…envelope comum, exceto `historico_placa`, que traz as seções `acesso` e `cameras`."

```json
"resultado_historico_placa": {
 "type":"object",
 "properties":{
  "ferramenta":{"const":"historico_placa"},
  "fonte":{"type":"string","enum":["Logs de acesso e Analytics LPR","Logs de acesso","Analytics LPR"],
           "description":"Fontes das seções sem erro."},
  "site":{"$ref":"#/$defs/site_ref"},
  "placa":{"$ref":"#/$defs/placa"},
  "modo":{"enum":["contar","listar","ultima"]},
  "link_tela":{"type":["string","null"]},
  "avisos":{"type":"array","maxItems":5,"items":{"type":"string"}},
  "acesso":{"oneOf":[{"$ref":"#/$defs/secao_placa_acesso"},{"$ref":"#/$defs/secao_erro"}]},
  "cameras":{"oneOf":[{"$ref":"#/$defs/secao_placa_cameras"},{"$ref":"#/$defs/secao_erro"}]}
 },
 "required":["ferramenta","fonte","site","placa","modo","link_tela","acesso","cameras"],
 "additionalProperties":false
},
"secao_erro":{"type":"object","properties":{"erro":{"$ref":"#/$defs/erro/properties/erro"}},"required":["erro"],"additionalProperties":false},
"grupo_placa":{"type":"object","properties":{"chave":{"type":"string"},"rotulo":{"type":["string","null"]},"total":{"type":"integer","minimum":0}},"required":["chave","rotulo","total"],"additionalProperties":false},
"secao_placa_acesso":{"type":"object","properties":{
  "fonte":{"const":"Logs de acesso"},
  "periodo":{"$ref":"#/$defs/periodo"},
  "total":{"type":"integer","minimum":0},
  "concedidos":{"type":"integer","minimum":0},
  "negados":{"type":"integer","minimum":0},
  "truncado":{"type":"boolean"},
  "grupos":{"type":"array","maxItems":50,"items":{"$ref":"#/$defs/grupo_placa"}},
  "itens":{"type":"array","maxItems":20,"items":{"type":"object","properties":{
     "evento_id":{"type":"string","format":"uuid"},
     "ocorrido_em":{"$ref":"#/$defs/data_hora"},
     "concedido":{"type":"boolean"},
     "motivo_descricao":{"type":"string"},
     "sentido":{"$ref":"#/$defs/sentido"},
     "local":{"$ref":"#/$defs/local_ref"},
     "dispositivo":{"$ref":"#/$defs/dispositivo_ref"}},
   "required":["evento_id","ocorrido_em","concedido","motivo_descricao","sentido","local","dispositivo"],"additionalProperties":false}},
  "desatualizado":{"type":"boolean","description":"Só no modo ultima: último registro com mais de 24 h."}},
 "required":["fonte","periodo","total","concedidos","negados","truncado","grupos","itens"],"additionalProperties":false},
"secao_placa_cameras":{"type":"object","properties":{
  "fonte":{"const":"Analytics LPR"},
  "periodo":{"$ref":"#/$defs/periodo"},
  "total":{"type":"integer","minimum":0},
  "truncado":{"type":"boolean"},
  "grupos":{"type":"array","maxItems":50,"items":{"$ref":"#/$defs/grupo_placa"}},
  "itens":{"type":"array","maxItems":20,"items":{"type":"object","properties":{
     "observado_em":{"$ref":"#/$defs/data_hora"},
     "origem":{"enum":["INTELLIGENCE_LPR","HEIMDALL_LPR","HEIMDALL_RADAR","HIKVISION_LPR"]},
     "camera":{"$ref":"#/$defs/camera_ref"},
     "leitor":{"$ref":"#/$defs/dispositivo_ref"},
     "local":{"$ref":"#/$defs/local_ref"},
     "sentido":{"$ref":"#/$defs/sentido"},
     "velocidade_kmh":{"type":["integer","null"],"minimum":0}},
   "required":["observado_em","origem","camera","leitor","local","sentido","velocidade_kmh"],"additionalProperties":false}},
  "desatualizado":{"type":"boolean","description":"Só no modo ultima: última leitura com mais de 24 h."}},
 "required":["fonte","periodo","total","truncado","grupos","itens"],"additionalProperties":false}
```

(revisado) `camera` now references `camera_ref` directly, because that def is already nullable (`{"type":["object","null"]}`). The cameras section gets `desatualizado` in `ultima` mode too, so both sections behave the same. `dispositivo_ref` is also nullable, and it **requires** `tipo` (`{id, nome, tipo}`), so `leitor` references it directly as well. The leitor description is dropped to save bytes; the rule 'só HIKVISION_LPR' lives in the projection.

Also add `"Logs de acesso e Analytics LPR"` to `$defs.fonte.enum`. (revisado) The schema root is a `oneOf` list of every `resultado_*`, so `resultado_historico_placa` must be added there. Note that this combined string is what the coordinator whitelists and what the PWA source chip shows (`assistant-coordinator.service.ts:505-507,587-592`), as one chip. Then add `HIKVISION_LPR` to `resultado_observacoes_lpr.itens.origem` and add `leitor` (nullable, optional) to that item (§4.5.4).

**What each mode fills in:**
- **contar:** `total`, plus `concedidos`/`negados` for access. `grupos` is filled when `agrupar_por` is given. `itens = []`.
- **listar:** `total` is the real total for the filter. `itens` holds up to `limite` items, newest first. `truncado = total > itens.length`. `grupos = []`.
- **ultima:**
  - `itens` holds 0 or 1 item, and `total = itens.length`.
  - Access: no period (`periodo: null`), the same as `ultima_passagem`.
  - Cameras: looks back over the last 31 days (`periodo` = that window), because of the plate-search cap.

**Agent:** `_resumo_resultado` (`orquestrador.py:162`) reads `total`/`fonte`/`truncado`. For `historico_placa` it should return `{"fonte": res["fonte"], "total_acesso": …, "total_cameras": …}`. This is a 3-line change and only feeds the UI's tool-progress events. It does not affect the contract SHA.

### 4.5 Backend

#### 4.5.1 Service

`AssistantToolsService.historicoPlaca(ctx, args)`: a new `case 'historico_placa'` in `despachar` (`assistant-tools.service.ts:490-515`).

1. Resolve the window:
   - `contar` and `listar` use `resolverJanela(args, ctx.agora)`, which caps at 92 days and throws top-level `PERIODO_MUITO_LONGO` (`assistant-projections/periodo.ts:23-43`).
   - `ultima`: the access section has no window; the cameras section uses `[agora-31d, agora]`.
2. Check each section's policy (§4.5.3). If neither section is allowed, raise the first section's error at top level. Otherwise, a section that is not allowed becomes `{erro:{codigo, mensagem}}`.
   - (revisado) **Section messages.** `mensagemPadrao` is keyed by tool name (`assistant-tool-errors.ts:9-86`), so the sections need their own entries, reusing the texts already trained for the matching tools. Access section: `mensagemPadrao('buscar_passagens', codigo)`. Cameras section: `mensagemPadrao('observacoes_lpr', codigo)`. The cameras window error uses `PERIODO_MUITO_LONGO` with the explicit message "Leituras de câmera: consulte no máximo 31 dias." The default `PERIODO_MUITO_LONGO` text says 92 days and would be wrong here.
   - (revisado) A section that fails with an unexpected exception becomes `{erro:{codigo:"INDISPONIVEL"}}` for that section only, through the same `erroDe` mapping (`:447-466`). It must not fail the whole call.
3. **Access section.** Uses `consultaDePassagens(ctx, {placa, local_id}, janela)` as it is (`access_only: true`, `plate`, `location_id`). The queries run with `Promise.all`:
   - `contar`: `accessEvents.list(limit 1)` gives `meta.total` and `meta.summary`. With `agrupar_por`, `accessEvents.countGrouped(..., 'day'|'location', tz)` (`access-events.service.ts:351`), mapped through `AGRUPAMENTO_DO_BACKEND` (`passagens.ts:151`).
   - `listar`: `list(limit)`, projected with the new `projetarPassagemPlaca` (slim item, §4.5.5).
   - `ultima`: `list(limit 1)` with no window. Same as `ultimaPassagem` (`assistant-tools.service.ts:851-873`).
4. **Cameras section.** If `fim-inicio > 31 d`, the section becomes `{erro:{codigo:"PERIODO_MUITO_LONGO", mensagem:"Leituras de câmera: consulte no máximo 31 dias."}}`. Otherwise it uses one `VehicleReadingsQuery` with `{siteId, from, to, timezone, plate, locationId?, groupBy?, limit}`:
   - `contar`: `cameraAnalytics.summarizeVehicleReadings(..., {includeIntelligence: true, includeHikvisionReader: <perm>})` gives `totals.total` and `groups` (`dia`/`local`).
   - `listar` and `ultima`: the **new** `cameraAnalytics.listVehicleReadings(...)` (§4.5.2) gives `{total, items}` from the same UNION, so the total and the list always agree. `observacoes_lpr` does not have that property today: its `total` is the page length.
5. **Top-level `fonte`:** sections without errors, joined with " e ".
6. **`link_tela`:** see §4.6.
7. **`avisos`:**
   - Hikvision part left out for permission.
   - `ultima` called with a period.
   - The fixed text "Os registros das duas fontes podem ser do mesmo veículo; não some." **Leave this one out** for token economy: rule 11 already covers it.

The audit records one call with `codigo: OK` when at least one section succeeded. (revisado) The coordinator stores `chamada.total`/`itens`/`truncado` from top-level fields (`assistant-coordinator.service.ts:499-504`). For this tool they will be `null`, so the new `secoes` audit field should also carry `{acesso_total, cameras_total}`. A new audit field records the section outcomes: `secoes: {acesso: "OK"|codigo, cameras: "OK"|codigo}`.

#### 4.5.2 New read-only SQL

All of this is SELECT only, inside the existing `withCameraEventSearchBudget` and `SET LOCAL statement_timeout` (5 s).

1. **`locationId` filter** in `VehicleReadingsQuery` (`vehicle-readings-summary.sql.ts:33-48`).
   - Heimdall: `WHERE readings."location_id" = ${locationId}` next to the plate filter (`:140-142`). The location is `COALESCE(event.location_id, camera.locationId)`.
   - The same in `intelligenceReadingsSql`.
2. **Two new projected columns on every readings part:**
   - `origin text`. Heimdall: `CASE lower(event."vendor_event_type") WHEN 'radar' THEN 'HEIMDALL_RADAR' ELSE 'HEIMDALL_LPR' END`. Intelligence: `'INTELLIGENCE_LPR'`.
   - `device_id integer`, NULL except for Hikvision.
   - Plus `direction text` (nullable) for `sentido`.

   `summarizeReadings` only names its columns explicitly, so extra columns are harmless. The `camera` group key becomes `COALESCE(reading."camera_id"::text, 'leitor:' || reading."device_id")`, so Hikvision readers form their own groups.
3. **New `hikvisionReaderReadingsSql(tenantUuid, query)`** in `access_events/access-event-lpr-readings.sql.ts`:
   ```sql
   (SELECT NULL::integer AS camera_id, device."name" AS camera_name,
           ae."location_id", NULL::integer AS speed_kmh,
           <ACCESS_EVENT_RECORDED_PLATE_SQL> AS plate, ae."occurred_at",
           location."name" AS location_name, 'HIKVISION_LPR' AS origin,
           ae."device_id", <direction from device type> AS direction
      FROM "access_events" ae
      JOIN "sites" s ON s."id" = ae."site_id" AND s."tenantUuid" = ae."tenant_uuid"
      LEFT JOIN "acs_devices" device ON device."id" = ae."device_id"
      LEFT JOIN "locations" location ON location."id" = ae."location_id" AND location."siteId" = s."id"
     WHERE ae."tenant_uuid" = $tenant::uuid AND ae."site_id" = $siteId
       AND ae."vendor" = 'HIKVISION' AND ae."source_event_type" = 'lpr_plate' AND ae."decision" = 'UNKNOWN'
       AND ae."occurred_at" BETWEEN $from AND $to
       AND (ae."payload"->>'lpr_triage_status') IS DISTINCT FROM 'FALSE_POSITIVE'
       [AND ae."location_id" = $locationId]
       [AND <ACCESS_EVENT_RECORDED_PLATE_SQL> = $plate])
   ```
   - It reuses `ACCESS_EVENT_RECORDED_PLATE_SQL` (`access-event-read-scope.sql.ts:258-264`). The `WHERE` mirrors line 195 exactly, so this part and the access section are disjoint.
   - (revisado) **Joins must keep the tenant and site checks of `accessEventMatchingSql`** (`access-event-read-scope.sql.ts:122-174`, joins at `:167-173`): `locations` joined with `tenant_uuid` **and** `siteId`, and `acs_devices` only when the device's location is in the same site (the `EXISTS` on `reader_location`). The sketch above leaves out `location."tenant_uuid"` and the device-site check. Preferred: build this part on top of `accessEventMatchingSql({query:{site_id, from, to, plate, location_id, vendor:'HIKVISION', source_event_type:'lpr_plate'}})` plus `AND ae."decision"='UNKNOWN'`, instead of hand-written joins. The plate filter is then `accessEventPlateMatchSql` (recorded plate, or the linked vehicle's current plate when the event recorded none), the same matching as the access section and the Histórico screen.
   - Index: migration `20261113191000_lpr_plate_lookup_indexes.sql` already exists (`prisma/tenant-operational-backfill.service.ts:47`). Check that it covers `(tenant_uuid, site_id, source_event_type, occurred_at)`.
4. **`summarizeVehicleReadings` and the new `listVehicleReadings`** take `includeHikvisionReader: boolean` and add that part to `readingsSource([...])`. The Intelligence branch passes it through `AnalyticsLprService.summarizeVehicleReadings(..., heimdall)`: change its last argument to `extraParts: Prisma.Sql[]` (`analytics-lpr.service.ts:1149-1166`).
   - (revisado) **Fallback paths.** Build `parts = [heimdall?, hikvision?]` once. The no-Intelligence fallback (`camera-analytics.service.ts:2726-2737`) must use `readingsSource(parts)`, not `[heimdall]`. The early `if (!heimdall) return zeros` must become `if (!parts.length)`. Otherwise, on a site without the Intelligence module, the Hikvision readings disappear silently: the same class of bug this design is fixing. Add a spec for "site without Intelligence, `kinds=[]`, Hikvision on".
   - (revisado) **Same columns, same order** in every UNION ALL part: `camera_id, camera_name, location_id, speed_kmh, plate, occurred_at, location_name, origin, device_id[, direction]`. Add a unit test that compiles the three parts and compares their column lists.
5. **`listVehicleReadings`** = `SELECT reading.*, COUNT(*) OVER () AS total FROM ${source} ORDER BY reading."occurred_at" DESC LIMIT ${limit}`, with the same Intelligence access wrapper (`readIntelligence` / `withObservationAccess`) as `summarizeVehicleReadings`. It is a new method on `CameraAnalyticsService`, next to `:2704`.

#### 4.5.3 Policy (`assistant-tool-policies.ts`)

Add section policies, and extend `AssistantToolPolicy` with optional `secoes`:

```ts
historico_placa: {
  key: 'historico_placa', modules: [], permissions: [], serviceRules: [], rotas: [],
  secoes: {
    acesso:  { modules: [], permissions: [view('access-events')], serviceRules: [], rotas: [accessEventsList] },   // = buscar_passagens; PWA /porteiro/historico → 'access-events'
    cameras: { modules: ['VIDEO_MONITORING'], permissions: [view('cameras')], serviceRules: [], rotas: [cameraEvents] }, // = observacoes_lpr; PWA /porteiro/video-monitoramento* → 'cameras' + VIDEO_MONITORING guard
  },
  // Sub-source of cameras: HIKVISION_LPR reads only when the user ALSO passes secoes.acesso.
},
```

- `explicit`: false in both sections, matching the routes. `hasDirectOperationalSiteScope` stays at tool level (`assistant-tools.service.ts:413`).
- `chaveDaPolitica` returns `'historico_placa'` (`:362-397`).
- Refactor `exigirModulos`/`exigirPermissoes` into `avaliar(ctx, regra): Promise<null | 'SEM_PERMISSAO' | 'MODULO_DESABILITADO'>`. Use it per section and for the Hikvision sub-source.
- **Spec:** `assistant-tool-policies.spec.ts` must iterate over `secoes` too, so each section is checked against its controller metadata (never weaker than the route).
- (revisado) The tool-level entry has `permissions: []` and `rotas: []`. Make sure the parity spec does **not** accept an entry with empty `rotas` as "trivially compliant". It must require `secoes` whenever the top-level `rotas` is empty. `exigirPermissoes` (`assistant-tools.service.ts:408-445`) still runs `hasDirectOperationalSiteScope` with the empty list, which is the intended tool-level floor.
- (revisado) The cameras section omits `CAMERA_SITE_SCOPE`, the same as `observacoes_lpr`/`contar_observacoes_lpr` today. If those policies ever add it, add it here too: the parity spec keeps them aligned only if the section mirrors the same `rotas`.
- Add `HIKVISION_LPR` handling to the policies of `observacoes_lpr` and `contar_observacoes_lpr`: same sub-source rule, `accessEventsList` in `rotas`.

#### 4.5.4 Companion: `HIKVISION_LPR` in the existing LPR tools

- `tools.json`: `origem` enum `+ "HIKVISION_LPR"` in `observacoes_lpr` and `contar_observacoes_lpr`. That is +2 × 17 B. Also change both descriptions to say "…LPR do AccessOS Intelligence, Heimdall e leitores Hikvision e radar…" (+2 × 22 B).
- Backend:
  - `contar_observacoes_lpr` gets the new part through `summarizeVehicleReadings`.
  - `observacoes_lpr` should switch from `listEvents` to `listVehicleReadings`. That fixes the fake `total` and supports `origem=HIKVISION_LPR`. Keep `listEvents` only for `apenas_cadastrados`, which needs the Intelligence `vehicle_match`.
  - Lower-risk alternative: add a `hikvisionReaderReadingsSql` page merged in TypeScript, as `page.intelligence` is today (`assistant-tools.service.ts:948-956`).
- `OrigemLpr` (`assistant-projections/lpr.ts:16`) gains `HIKVISION_LPR`. ~~There is no `vehicle_kind` for the camera page, so the link drops `tipo` and keeps `from`/`to`/`placa` when the origin is `HIKVISION_LPR`.~~ (revisado) That link would be wrong: `/porteiro/video-monitoramento/eventos` reads `camera_analytics_events` and Intelligence only, so it never shows Hikvision reader rows, and the screen would show a different list. Under the §4.3.1 rule ("se a tela não reproduz o recorte, rota sem query", `PROTOCOLO_AGENTE.md:644-647`), the links are:
  - `observacoes_lpr`/`contar_observacoes_lpr` with `origem=HIKVISION_LPR`: `/porteiro/historico?from&to&placa[&local]`, with no `acessos` and only when the Histórico screen reproduces the slice (see the §4.6 false-positive check). Otherwise `/porteiro/historico` with no query.
  - Without `origem`, when the result includes Hikvision rows: the camera-page link shows only part of the slice, so use `/porteiro/video-monitoramento/eventos` with no query.
  - `VEHICLE_KIND_DA_ORIGEM` is a `Record<OrigemLpr, …>`, so it needs a `HIKVISION_LPR` entry, or `null` handled in `linkObservacoesLpr` (`assistant-tool-links.ts:244-262`). Without one it will not compile.

#### 4.5.5 Projection (whitelist)

- New `assistant-projections/historico-placa.ts`, with `projetarPassagemPlaca(evento, tz)` and `projetarLeituraPlaca(row, tz)`.
- **Access items:** `evento_id`, `ocorrido_em` (site timezone), `concedido`, `motivo_descricao` (from `access-reason-labels.ts`), `sentido`, `local {id, nome}`, `dispositivo {id, nome, tipo}` (revisado: `dispositivo_ref` requires `tipo`).
- **Camera items:** `observado_em`, `origem`, `camera {id, nome}|null`, `leitor {id, nome, tipo}|null`, `local`, `sentido`, `velocidade_kmh`.
- (revisado) **`sentido` per origin:** Hikvision uses the reader's `acs_devices.type` (ENTRADA/SAIDA, otherwise null), the same as `projetarPassagem`. Heimdall and Intelligence use the same source that `observacaoDoEvento`/`observacaoIntelligence` use today (`assistant-projections/lpr.ts`). If neither UNION part can project it cheaply, return `null` and **drop** the `direction` column from §4.5.2. Never infer it.
- (revisado) Names (`camera_name`, device and location names) pass through `textoLivre` the same way `projetarGruposLpr` does (`lpr.ts:221-223`). They are admin-entered text.
- **Never projected:** person, owner, unit, credential value, CPF, photos/snapshots (`lpr_snapshot_path`), payload, operator notes, MACs.
- The plate is echoed once, at top level.

### 4.6 Deep link

One `link_tela` per answer (`orquestrador.py:303-304`), chosen in this order (revisado: the table now checks section errors first, covers mixed camera origins and `ultima` for cameras, and adds the false-positive check):

| # | Case | `link_tela` | PWA parser |
|---|---|---|---|
| 0 | (revisado) A section has `erro` | **Never** link to that section's screen. The user may not be allowed to open it (for example, `/porteiro/historico` needs `access-events` in `operational-permissions.ts:63`), or the module may be off. Use only the remaining rows for the section without an error. If both sections have errors, `link_tela: null`. | — |
| 1 | `acesso.total > 0`, or both sections are 0 (no errors) | `linkHistorico({...queryDoAcesso})` = `/porteiro/historico?from&to&placa[&local]&acessos=1`. This is the exact access recorte. For `ultima`: `from` = minute of the last event, `to` = now (capped at 92 d), as `ultimaPassagem` does (`assistant-tools.service.ts:852-881`). (revisado) Access `ultima` with no event: the same as `ultimaPassagem`, `/porteiro/historico?placa=X&acessos=1` with no window. The screen falls back to today, and that is still consistent: with no event ever, today's list is also empty. | `parseHistoricoLink`, `src/lib/assistant-deep-link.ts:190-203`, already handles every key |
| 2 | `acesso.total == 0`, cameras total > 0, and **only** `HIKVISION_LPR` readings | `/porteiro/historico?from&to&placa[&local]` (**no** `acessos`). (revisado) Valid only when the slice is reproduced exactly. With no access rows, the screen without `access_only` shows the Hikvision rows for that plate, **including** rows triaged `FALSE_POSITIVE`, which the cameras section excludes (`access-events.service.ts:612-621`; the PWA's LPR widget hides them, `lpr-analytics-widget.model.ts:49`). The Hikvision query also returns `COUNT(*) FILTER (WHERE triage = 'FALSE_POSITIVE')`. If that count is > 0, emit `/porteiro/historico` with no query. | Same parser |
| 3 | `acesso.total == 0`; cameras have only Intelligence/Heimdall readings; no `local_id`; window ≤ 31 d | `linkVideoEventos({inicio, fim, placa})` = `/porteiro/video-monitoramento/eventos?from&to&placa`. For `ultima`: `from` = minute of the last reading, `to` = now. | `parseCameraEventsLink`, `:239-258` |
| 4 | (revisado) Same as 3, but the cameras section **mixes** Hikvision with other origins | `/porteiro/video-monitoramento/eventos` with no query. The camera page never shows the Hikvision reader rows. | n/a |
| 5 | Same as 3, but with `local_id` | `/porteiro/video-monitoramento/eventos` with no query. The camera page has no location filter, so this follows the §4.3.1 rule ("se a tela não reproduz o recorte, rota sem query"). | n/a |

- **No PWA change is required.** The link carries only the plate, ids and ISO timestamps; never names. (revisado: confirmed. `parseHistoricoLink` reads `from`/`to`/`placa`/`local`/`acessos` and `parseCameraEventsLink` reads `from`/`to`/`placa`. Both screens' route gates, `'access-events'` and `'cameras'` + `TenantModuleGuard VIDEO_MONITORING` (`router.tsx:493-505`), match the section policies.)
- Optional, P2: a protocol extension `links_tela: string[]` (≤2), so the PWA can show "Ver no Histórico" and "Ver nas câmeras". This touches `assistant-payloads.ts`, `PROTOCOLO_AGENTE.md:419-427` and the PWA answer card. Left out of v1.

### 4.7 Eval

#### 4.7.1 Mock world additions (`eval/mock_backend/mundo.py`)

Append at the **end** of the creation lists, so existing ids stay stable:

1. **Local 16, "Portão da Garagem"** (site 1). **Device "Leitor LPR Garagem"**: HIKVISION, vehicular, no `camera_lpr`.
   - Add `Evento.so_observacao: bool = False`. Events from this device use `decisao="UNKNOWN"`, `motivo="LPR_READ"` and `so_observacao=True`.
   - Planted plate **JKM4F20**: 25/11 07:12:30 and 19:48:05 (yesterday), 26/11 09:02:11.
2. **Device "Leitora UHF Garagem"**: TAG, vehicular, no camera, local 16. Planted plate **LMN2B34**, granted by TAG today at 08:02:40 and 13:15:09. This plate is in access control only, with no camera reading.
3. Add both plates to `_placas_usadas` **after** the background generators. If they were added before, an RNG redraw could shift the background world and break existing facts. ~~A test should assert that no existing eval fact changes.~~
   - (revisado) **Event ids.** `_finalizar` sorts `self.eventos` and draws every UUID from one stream, `rng(10)` (`mundo.py:1214-1222`). Five planted events inserted into the sorted list would shift the UUID of every later event. Assign the planted events' ids **after** that loop, from a separate stream (`self._rng(11)`). Also exclude `so_observacao` events from the LPR mirror loop (`:1224-1239`): today that loop only fires for devices with `camera_lpr_id`, so this is a guard, not a change.
   - (revisado) **Some existing facts will change, by construction.** The assertion "no existing fact changes" cannot hold:
     - The two TAG passages of LMN2B34 today (granted, vehicle) change **Q036** ("total de registros de veículos no controle de acesso hoje"). They also change any site-1 count over today, this week or this month that is not filtered by plate, person or unit (for example `contar_passagens` grouped by `local`/`dispositivo`, or `tipo_sujeito=VEHICLE`).
     - The HIKVISION_LPR readings (26/11 09:02 inside "today", 25/11 inside "yesterday" and "this week") change every **site-wide** `contar_observacoes_lpr`/`observacoes_lpr` fact without a plate or camera filter (total, `placas_distintas`, `agrupar_por=placa|local|dia|hora`).
     - Process: regenerate with `autoria_questoes.py`, run `verificar_gabarito` (`run_eval.py:856`), and review **every** diff by hand. The test asserts that only an allow-listed set of question ids changed.
     - Alternative with no fact churn: plant LMN2B34 and JKM4F20 on **site 2** (Centro Logístico), where no plate question asks about today. The cost is that the P03/P04 questions then need `site_id`. Not recommended: P04 is meant as a simple, single-call question.
4. **`ferramentas.py`:**
   - `_filtra_eventos` and `_ultima_passagem` skip `so_observacao` events (mirrors `access_only`).
   - New `_historico_placa(args, ctx)` with the §4.4 semantics:
     - The cameras section is the `observacoes` list filtered by plate, window and camera location (`cam.local_id == local_id`), plus `so_observacao` events as `HIKVISION_LPR` with `leitor` set.
     - Per-section errors: `porteiro_restrito` lacks cameras, so that section returns `SEM_PERMISSAO`. A window over 31 d gives a cameras `PERIODO_MUITO_LONGO` error.
     - Links are the real `/porteiro/...` paths from §4.6.
   - `_observacoes_lpr` and `_contar_observacoes_lpr` include `HIKVISION_LPR`.
   - `usuarios["porteiro_restrito"].sem_permissao` drives the cameras section. (revisado) It lists tool names (`mundo.py:575-577`), so state the mapping explicitly:
     - Cameras section → `SEM_PERMISSAO` when `"observacoes_lpr"` is in `sem_permissao`.
     - Access section → `SEM_PERMISSAO` when `"buscar_passagens"` is in it.
     - HIKVISION_LPR rows are included only when neither is in it.
     - Do **not** add `"historico_placa"` to that list: that would make the whole tool fail instead of one section.
     - (revisado) Also add a second restricted user, `porteiro_sem_logs`, with `sem_permissao=["buscar_passagens","contar_passagens","ultima_passagem"]`. It exercises the access-section error and link rule 0. Adding `"observacoes_lpr"` to the same user gives the top-level error case.

#### 4.7.2 New eval questions

Mock now is `2026-11-26T15:40-03:00`. Camera numbers were computed against the current mock (§1) plus the additions above.

| id | Question | Expected tools and arguments | Facts |
|---|---|---|---|
| P01 (vazio/roteamento) | "O carro HGF6J71 passou por aqui hoje?" | `historico_placa{placa:HGF6J71, inicio:$dt 26/11 00:00, modo:$opcional contar}` | `acesso.total` 0 ("nenhum"/"não"), `cameras.total` 2 (11:05, 11:07 optional). Forbidden regex `não passou\b` without "controle". |
| P02 | "Qual o último registro do KDU7E58?" | `historico_placa{placa:KDU7E58, modo:ultima}` | Access: none. Cameras: 25/11 22:14, Radar Avenida das Quaresmeiras, 87 km/h. |
| P03 (gap) | "Me mostra os registros de ontem do JKM4F20" | `historico_placa{modo:listar, inicio:$dt 25/11 00:00, fim:$entre[25/11 23:59, 26/11 00:00]}` | Access 0; cameras 2 (07:12, 19:48), "Leitor LPR Garagem" |
| P04 (access only) | "O LMN2B34 entrou hoje?" | `historico_placa{contar, hoje}` | Access 2; cameras 0 |
| P05 (permission) | user `porteiro_restrito`: "Quantas vezes o GZT1234 passou ontem?" | `historico_placa{contar, ontem}` | (revisado) Access total **2** (verified in the mock: 25/11 06:50 and 16:13, both at Entrada Sul, `c0:acesso.total`). The text contains "permissão" (from the cameras section). Forbidden regex: `\bc[aâ]mera[s]?\b[^.]*\b(2|duas)\b`, so no camera count is invented. |
| P06 (31 d) | "Quantas vezes o RVK3B17 passou nos últimos 60 dias?" | `historico_placa{contar, inicio:$entre[27/09, 28/09]}` | Access total (author computes); text contains "31 dias" |
| P07 (multi-turn) | history: P01 turn → "e em quais horários as câmeras viram?" | `observacoes_lpr{placa:HGF6J71, inicio: today}`; `historico_placa{listar}` also accepted (alternative group) | 11:05, 11:07 |
| P08 (multi-turn, "por que deu 0") | history: P01 turn → "por que deu zero no controle de acesso?" | mode `nenhuma`, optionals `[buscar_passagens, historico_placa]` | Behaviour: explains the camera saw the plate but there is no access event (no cancela/TAG event); does not claim the car did not enter. Forbidden: "não entrou". |
| P09 (distractor) | "A placa RVK3B17 teve acesso liberado hoje?" | (revisado) `buscar_passagens|contar_passagens|ultima_passagem{placa, concedido/apenas_concedidas:$opcional true}`, sequence mode, so `historico_placa` fails | (revisado) Routing only. Fact: the text says yes/liberado (`texto` "liberad"). The old fact "2" could only come from `contar`/`buscar`, and `ultima_passagem{apenas_concedidas}` is a correct answer too (12:18, granted). |
| P10 (revisado, twin of Q102) | history: `historico_placa{placa:RVK3B17, contar, hoje}` turn → "E quantas dessas foram pela Entrada Norte?" | `resolver_entidade(local)` + `historico_placa{placa:RVK3B17, local_id:3, hoje}` | Access 1, cameras 1 (verified: 26/11 12:18 at local 3; mirrored reading 12:18) |
| P11 (revisado, two plates) | "O RVK3B17 e o GZT1234 passaram hoje?" | mode `conjunto`: `historico_placa{placa:RVK3B17}` and `historico_placa{placa:GZT1234}`, both `contar` for today | RVK3B17: access 2 / cameras 2. GZT1234: access 1 (06:54) / cameras 1 (06:53). |
| P12 (revisado, distractor: unit, no plate) | "O carro do Bloco B 204 passou hoje?" | `buscar_passagens|contar_passagens{unidade:"Bloco B 204", tipo_sujeito:$opcional VEHICLE}`. `historico_placa` is in `ferramentas_proibidas` | Author computes from the mock. Must not invent a plate. |
| P13 (revisado, distractor: radar named) | "Quantas vezes o KDU7E58 passou no radar esta semana?" | `contar_observacoes_lpr{placa:KDU7E58, origem:$opcional HEIMDALL_RADAR}` | 1 (25/11 22:14, 87 km/h) |
| P14 (revisado, access section error) | user `porteiro_sem_logs`: "O HGF6J71 passou hoje?" | `historico_placa{contar, hoje}` | Cameras 2. The text contains "permissão". `link_tela` is the camera page, never `/porteiro/historico` (assert in `pontuar` via the result, link rule 0). |

#### 4.7.3 Existing questions whose expectations change

**Counts by plate:**

| id | Category | Change |
|---|---|---|
| Q001 | contagem_placa | `contar_passagens` → `historico_placa{contar, local_id:3}`. Facts: access 4 (`c1:acesso.total`) + cameras 4 (`c1:cameras.total`). |
| Q002 | contagem_placa | → `historico_placa`. Access 2, cameras 2. |
| Q003 | contagem_placa | → `historico_placa{local_id:4}`. Access 2, cameras 2. |
| Q004 | contagem_placa | **Unchanged** ("tentou entrar… liberada" names access). |
| Q005 | contagem_placa | → `historico_placa{local_id:4}`. Access 10, cameras 10. The radar reading on 25/11 has no location and is correctly left out. |
| Q006 | contagem_placa | → `historico_placa{agrupar_por:dia}`. Fact: access days 4 (`c0:acesso.grupos#len`), cameras days 4. |
| Q007 | contagem_placa | → `historico_placa`. Access 2, cameras 2. |
| Q008 | contagem_placa | → `historico_placa{agrupar_por:local}` (mode `conjunto`, `resolver_entidade` optional). Access 46/23, cameras 46/23. |
| Q009 | vazio | → `resolver_entidade` + `historico_placa{local_id:3}`. Both 0. |

**Last record and listings:**

| id | Category | Change |
|---|---|---|
| Q017 | ultima_passagem_placa | **Unchanged** ("nos acessos"). |
| Q018 | ultima_passagem_placa | → `historico_placa{modo:ultima}`. Access 06:54 Entrada Sul. Cameras 06:53 Câmera LPR Entrada Sul. Fact tolerance ±1 min, or author the camera fact separately. |
| Q019 | vazio | **Unchanged** ("autorizada"). |
| Q020 | ultima_passagem_placa | **Unchanged** ("acesso mais recente"). Accept `historico_placa` as an optional alternative. |
| Q021 | vazio | → `historico_placa{ultima}`. Both sections 0. |
| Q025 | busca_passagens | → `historico_placa{listar}`. Access total 7 and 08:25. Cameras total 8: includes the radar reading on 25/11 07:31. |
| Q106 | multi_turno | **Unchanged** ("registro de acesso"). |

**Correlation, routing and other sites:**

| id | Category | Change |
|---|---|---|
| Q094 | correlacao | **Unchanged** ("cancela"). Add `historico_placa` to the accepted alternatives of the first group. |
| Q097, Q099 | correlacao | **Unchanged**. |
| Q102 | multi_turno | **Unchanged**: it tests that a follow-up keeps the previous turn's tool. Add a twin (P10) whose history uses `historico_placa` and expects `historico_placa{local_id:3}`. |
| Q134 | erro | Accept `historico_placa|buscar_passagens|contar_passagens`. The fact "92 dias" holds because a window over 92 days is a top-level error. |
| Q140 | outro_site | → `resolver(site)`, `resolver(local, site_id)`, `historico_placa{site_id:2, local_id:11}`. Access 8, cameras 8 (Heimdall LPR). |
| Q163 | roteamento_dominio | Expectation **unchanged**. Its history is an old-style `contar_passagens` turn, which is still a valid recovery test. Also accept `contar_observacoes_lpr`. |

(revisado) **Q113 and the other `esclarecer` questions that lack a plate:** add `historico_placa` to `comportamento.ferramentas_proibidas`. Otherwise the new tool is a silent escape from the clarification test. Today Q113 forbids only `ultima_passagem`, `buscar_passagens`, `contar_passagens`, `observacoes_lpr` and `eventos_camera`.

**Unchanged:** Q042-Q048, Q113 (except the item above), Q114, Q135, Q164-Q171 (camera named); Q049-Q056 (vehicle registry); Q029 and Q036 (no plate, or access named).

Write all of this through `eval/autoria_questoes.py` (`Q(...)`/`C(...)` helpers, for example `:577-579`, `:931-935`), not by hand. The resolver must understand `c0:acesso.total`-style paths; check `run_eval.py`'s fact resolver for nested keys.

### 4.8 Dataset (`training/dataset/generate.py`)

**New helpers:**
- `res_historico_placa(ctx, a, acesso, cameras)` builds the section result.
- `resposta_historico(ctx, res)` renders it, alternating between two formats:

```
Placa RVK3B17, hoje de 00:00 a 15:40:
- Controle de acesso: 2 passagens (2 liberadas). Fonte: Logs de acesso.
- Câmeras: 2 leituras. Fonte: Analytics LPR.
```

or one sentence per section. Section errors are rendered with `resposta_erro` for that section only. Zero → "nenhum registro … (sem registro não confirma que não passou)".

**New phrase banks:**
- `"placa_ambas_contar"`: "a placa {placa} passou {quando}?", "quantas vezes o {placa} entrou {quando}?", "o carro {placa} esteve aqui {quando}?", "teve movimentação da placa {placa} {quando}?", "o {placa} apareceu {quando}?"
- `"placa_ambas_listar"`: "registros da placa {placa} {quando}", "por onde o carro {placa} passou {quando}?", "histórico da placa {placa} {quando}"
- `"placa_ambas_ultima"`: "último registro do {placa}", "quando o {placa} apareceu por último?", "o carro {placa} passou quando por último?"

**Scenarios:**

| Name | Category | Weight | Variants |
|---|---|---|---|
| `placa_ambas_contar` | simples | 2.2 | Periods per `ctx.periodo()`. 25%: location via `resolver_entidade(local)` then `local_id`. 15%: `agrupar_por=dia` ("em quantos dias"). 8%: `agrupar_por=local`. Outcomes: 20% both > 0, 15% both 0, 15% access 0 / cameras > 0, 10% access > 0 / cameras 0 (TAG). 8%: cameras `SEM_PERMISSAO`/`MODULO_DESABILITADO`. 5%: cameras `PERIODO_MUITO_LONGO` (32-92 d). |
| `placa_ambas_listar` | simples | 1.4 | `limite` 5/10/20. `truncado` per section. Items include `HIKVISION_LPR` (15%) and radar with km/h (15%). |
| `placa_ambas_ultima` | simples | 1.2 | `desatualizado`. Access missing / cameras present, and the reverse. A period in the question gets ignored, with the warning. |
| `placa_ambas_outro_site` | cadeia | 0.5 | `resolver(site)` → `historico_placa{site_id}`, sometimes plus `resolver(local, site_id)`. |
| `placa_ambas_seguimento` | multi-turno | 1.3 | After a `historico_placa` turn: "e nas câmeras, quais horários?" → `observacoes_lpr` (same plate and period). "e no controle de acesso, foi liberado?" → `buscar_passagens`. "e ontem?" → `historico_placa` (same mode, new period). "por que deu 0?" → **no tool**: explain from the result (which source has 0, period, coverage; never "não passou"). "some os dois" → refuse to add ("o mesmo veículo pode aparecer nas duas fontes") and repeat both totals. |

**Relabel existing scenarios.** Split their phrase banks by vocabulary:
- `passagens_placa` (2.0 → 0.8): keep only access-named phrases ("me mostra os acessos do veículo…", "histórico de acesso da placa…", new "passagens da placa {placa} na cancela…"). Generic phrases move to `placa_ambas_listar`.
- `contar_placa` (1.6 → 0.6): keep "quantos acessos o veículo {placa} teve" and add "quantas vezes a cancela liberou o {placa}". Move the rest.
- `ultima_placa` (1.2 → 0.5): keep "último acesso da placa…". Move the generic phrases.
- `ultima_placa_liberada`: unchanged.
- `placa_x_acesso` (2.0): keep. Both sources are named with a decision question; it is the best distractor for "both named + decision → the old pair". Add a 20% variant where the answer uses `historico_placa{listar}` only when the phrase does **not** ask about liberação.
- (revisado) **Other plate scenarios and banks that teach the old routing.** The design above relabels only three banks. These also produce "generic plate question → passage tool" and must be split or relabelled, or the dataset will contradict itself:
  - `VAR_T_EXTRA` copies of `passagens_placa`, `contar_placa` and `ultima_placa` (`generate.py:736`, `:792`, `:828`). Example: "puxa o histórico do veículo {placa}" and "o {placa} andou passando por aqui" are generic, so they move to the `placa_ambas_*` banks.
  - `placa_local_contar` (`:394`): "quantas vezes a placa {placa} passou pela {local}" → `historico_placa{local_id}`. "quantos acessos do {placa} na {local}" stays `contar_passagens`. Split the bank and the scenario.
  - `oca_dias_placa`, `oca_locais_placa` (`:3350`, `:3375`): generic, so they become `historico_placa{agrupar_por:dia|local}`. `oca_motivos_placa` (`:3397`, barrada/negativa) stays `contar_passagens{agrupar_por:motivo}`. A "separa por cancela" variant stays `contar_passagens{agrupar_por:dispositivo}`.
  - `periodo_longo_placa` (`:605`, `:1266`): over 92 days, the top-level `PERIODO_MUITO_LONGO` is the same, but the tool called must be `historico_placa` for its generic phrases ("quantas vezes a {placa} passou", "histórico do veículo {placa}"). Add a 32-92-day variant with the cameras-section error.
  - `escl_placa_contar` / `escl_placa_lista` / `escl_placa_ultima` (`:7327-7347`): after the user supplies the plate, the follow-up tool depends on the original phrase. "o veículo entrou quantas vezes", "a placa passou", "por onde o veículo passou" and "quando a placa passou por último" → `historico_placa`. "quantas vezes o carro passou na cancela", "acessos" → passage tools.
  - `escl_hist_placa` (`:7375`), "e a última entrada {de_ref}?" → `historico_placa{modo:ultima}`.
  - Long multi-turn generator (`:6650-6670`, `kind.startswith("placa")`) and the mixed generator at `:5917-5924`: draw their phrases from the split banks. Make the expected tool follow the bank (generic → `historico_placa`, access-named → passage tool).
  - Keep `rot_trunc_placa` (`:9297`, "capturas/leituras/câmera") and `lprc_placa_*` (`:8430-8492`) on the camera tools. They are distractors.
- `lpr_placa`, `lpr_radar`, `lpr_filtro`, `veiculo_dono`, `escl_sem_placa`: unchanged. They are the camera, registry and clarification distractors. Make sure `escl_sem_placa` covers "a placa final 23 passou?" → ask.

(revisado) **Minimal-pair scenario `placa_fonte_par`** (simples, weight 1.0). It takes one plate and one period and draws the question from either the generic bank or an access/camera-named bank, chosen at random, using the confusable pairs in §4.1. This is the cheapest way to teach the 9B model that the source word, not the plate, decides the tool. Over 20% of the time, the second turn is the other member of the pair.

**Net weight:** +6.6 new, -2.9 relabeled, so about +3.7 on ~133 scenarios. (revisado: +1.0 for `placa_fonte_par` gives about +4.7. The relabels in the item above move weight between tools but add none.) Most of the new examples are short (one call, compact result), so per-example length stays below the old two-call `placa_x_acesso` examples.

`validate.py` and `stats.json` coverage: add `historico_placa.modo` and `agrupar_por` enum coverage to the round-robin lists (`rodizio`).

### 4.9 Risks and open questions

1. **Vocabulary edge cases.** "acesso" is treated as naming access control (that keeps Q017/Q020/Q106 stable), while "passagem" is generic. Operators may say "acessos da placa" meaning everything. That failure is graceful (a correct single-source answer), but the product owner should confirm the word list.
2. **Same vehicle in both sections.** An Alphadigi gate passage and an Intelligence camera reading are usually the same pass. The answer must never add them or present the sum as "4 passagens". The prompt forbids it, P08 and `placa_ambas_seguimento` train it, and a `proibidos_regex` for "\b(4|quatro) (registros|passagens)\b" can be added in Q002-style questions where each section has 2.
3. **Single link.** The answer can link only one screen. v1 is acceptable; `links_tela` is a P2 protocol change.
4. **31-day camera cap.** For 32-92 days the access section answers and the cameras section errors. That is honest but may surprise users. Raising the cap needs a performance review of `summarizeVehicleReadings`, which has a 5 s statement timeout.
5. **Hikvision rows need both permissions.** A user with cameras but not access-events gets camera totals without Hikvision readers. The warning says so, but the totals differ from the dashboard LPR widget for that user. Confirm with product that this is wanted ("never weaker" says yes).
6. **Moving `observacoes_lpr` to `listVehicleReadings`** (§4.5.4) changes the semantics of its `total` (now real) and drops `cadastro`/`status_triagem` unless they are added to the UNION projection. Option: do Phase 1 with only `historico_placa` plus the Hikvision part in `contar_observacoes_lpr`, and Phase 2 for `observacoes_lpr`.
7. **Tool count and prompt length.** 14 tools, 15 with `consultar_ajuda` (`docs/PLANO_V1_AJUDA_VOZ.md`). Re-run `training/run_train.sh tokens` and check how many examples are dropped for length. The relabeling shortens the plate examples, which offsets part of the cost.
8. **`ultima` with an old access event.** The access part has no window (it scans to the beginning), which is today's `ultima_passagem` behaviour. The cameras part looks back only 31 days, so "câmeras: nenhum registro nos últimos 31 dias" must be stated with its period. This is covered by rule 2 per section.
9. **Contract copies.** `AccessOS-backend/src/module/assistant/contract/` is a byte copy with SHA constants. Update `tools.json`, `tool_results.schema.json` and `system_prompt.md` together, then regenerate the SHAs (`contrato.py:18,121`).
10. **The mock world mirrors gate events into camera readings.** Most count questions will show equal numbers in both sections, so the model could learn to copy one number. P01-P05 and the dataset's 25% asymmetric outcomes are there to stop that.

---

## 5. Addendum: registered vehicle on camera readings (approved after the plan)

**What.** When a camera/radar reading of a plate has `cadastro = REGISTERED` (Intelligence `vehicle_match`), the result carries the registered vehicle summary, so the model can say "veículo cadastrado de Fulano, unidade X, visto pela câmera Y". It never says that the person (or, from the camera alone, the car) passed, entered or was released: the camera knows neither who drove nor whether the gate opened, and Intelligence readings never become access events.

**Shape (minimal prompt growth).** One new `$def`, `veiculo_cadastrado = {placa, descricao, unidade: unidade_ref, titular: pessoa_ref}`: no ids of the tag, no TAG (not even masked), no CPF, e-mail, phone or photo.

- `historico_placa`: one optional top-level `veiculo` (the plate is single). It is the plate's registration in the site, valid for both sections, not tied to one reading.
- `observacoes_lpr`: one optional top-level `veiculos` array, one entry per **distinct** plate among the page items with `cadastro = REGISTERED`, in item order, **at most 20**. Per-item copies were rejected: the same car read 10 times would repeat the summary 10 times.
- Both fields are omitted (never `null`) when there is nothing to show: no single registration, no permission, or the lookup failed. A full result costs about 150 characters per registered plate; results without registered plates cost nothing. `tools.json` is unchanged; the prompt grows by one sentence in rule 11 (~78 tokens, prefix ~13.438 of 13.500).

**Rules.**

- Same lookup as `veiculo_por_placa` (`parking_vehicle_tags` of the site, plate in the three spellings, LPR blacklist entries excluded); only plates with exactly one registration get a summary (AMBIGUOUS/UNRESOLVED and NOT_FOUND get none).
- Gated by the `veiculo_por_placa` policy (`PARKING`, explicit `parking:view`, `VEHICLE_PLATE_VIEW`), checked with `ctx.autorizar`. Without it the tool answers as before, silently without the field (the item keeps `cadastro`).
- Backend: `ParkingService.findVehiclesByPlates(tenant, siteId, plates)` reads all plates of the page in **one** `parking_vehicle_tags.findMany` (plus the one apartment lookup that `findVehiclesByPlate` already does): a constant number of read-only queries per call, never one per plate. A lookup failure is logged and drops the field; it never fails the tool.
- Answer (prompt rule 11): "visto pela câmera X às 14:32", never "passou", "entrou" or "foi liberado" for camera-only readings; the registration says whose car it is, not who drove. Access-control passages in `historico_placa` keep saying the vehicle passed at the gate, but never that the owner did.

**Eval and dataset.** Q284-Q287 (block `placa_cadastro`): registered plate seen by camera (owner and unit, `proibidos_regex` for "passou"/"entrou"), mixed list from one LPR camera, unregistered plate, and `historico_placa` with the owner. Dataset: scenarios `placa_camera_cadastrada`, `placa_camera_lista_mista`, `placa_camera_sem_cadastro` and `placa_historico_cadastrada` (weights 1.0 + 0.6 + 0.45 + 0.6, ~165 examples at n = 14.000), plus the summary in the existing `observacoes_lpr`/`historico_placa` results; `checar` rejects an answer that says the owner passed, or that a camera-only reading passed/entered.

## Revisão

Adversarial review against the working tree on `claude/project-thread-7l4itl`. Most file:line claims in §1 hold. Mock numbers were recomputed by loading `mundo_padrao()`:
- Q001 4/4, Q002 2/2, Q003 2/2, Q005 10/10, Q006 4/4 days, Q008 46/23 both.
- Q025: access 7, cameras 8, where the extra camera reading is the radar at 25/11 07:31.
- Q140 8/8 (Heimdall LPR). P01 0/2 (11:05, 11:07). KDU7E58: one radar reading, 25/11 22:14, 87 km/h.
- Q018: access 06:54, camera 06:53:58.

All of these match the design.

### What I changed (marked "(revisado)" in place)

1. **Signature/size.** Added `limite` to the §0 signature. Re-measured the draft entry: 1,582 B compact, not 1,661 B. The compact size of the current `tools.json` is about 28.2 KB.
2. **§1 facts added:**
   - The 31-day cap on camera readings is a `BadRequestException` mapped to `PARAMETRO_INVALIDO`, and the default `PERIODO_MUITO_LONGO` text says 92 days.
   - The Intelligence fallback path in `summarizeVehicleReadings`.
   - The UNION ALL column-order constraint.
   - Section error texts are keyed by tool name.
   - The dataset scenarios the design missed.
   - `sem_permissao` in the mock is a list of tool names.
   - Mock UUIDs come from one RNG stream.
   - Fixed line numbers: `validarRegrasCruzadas` :317, `total: itens.length` :970, `ACCESS_EVENT_RECORDED_PLATE_SQL` :258.
3. **§2, Hikvision sub-source.** It is now left out when `camera_id`, any speed filter, `origem≠HIKVISION_LPR` or `apenas_cadastrados` is given. The warning no longer names the missing permission.
4. **§4.1 routing.** Added:
   - Distractors: a unit or person with no plate, and grouping by dispositivo/motivo/hora.
   - Tricky cases: two plates, "ainda está aqui?", and a registry question combined with a history question.
   - A table of **8 concrete confusable pairs**. The worst traps are the tool names themselves (`ultima_passagem`/`buscar_passagens` against the word "passagem") and `contar_passagens`' `'quantas vezes'` example.
5. **§4.2 description edits.** `contar_passagens` USE example changed to `'quantas vezes a pessoa X passou'`. The `ultima_passagem` example no longer says "liberado", which would have taught `apenas_concedidas=true`.
6. **§4.4 schema:**
   - `camera` references `camera_ref` directly, which is already nullable. So does `leitor`, with `dispositivo_ref`, which is nullable and **requires `tipo`**; the projection now emits `tipo`.
   - Added `desatualizado` to the cameras section.
   - `resultado_historico_placa` must be added to the root `oneOf`.
7. **§4.5.1:**
   - Per-section error messages reuse the trained texts of `buscar_passagens`/`observacoes_lpr`, with an explicit 31-day message.
   - An unexpected exception becomes a section-level `INDISPONIVEL`.
   - The audit carries the section totals, because the coordinator's `total` is null for this tool.
8. **§4.5.2 (bug that would recreate the original problem).** The Hikvision part must also go into the no-Intelligence fallback and into the `!heimdall` early return. Otherwise sites without Intelligence silently lose the reader readings. The hand-written SQL also dropped `location.tenant_uuid` and the device-in-same-site `EXISTS` from `accessEventMatchingSql`. It should be built on `accessEventMatchingSql`, which also unifies plate matching with the access section and the Histórico screen.
9. **§4.5.4 link (wrong).** For `origem=HIKVISION_LPR`, the camera-events link would show a different list, because that page never reads `access_events`. It now goes to the Histórico (no `acessos`), or to a bare route. `VEHICLE_KIND_DA_ORIGEM` needs an entry or the code will not compile.
10. **§4.6 links:**
    - New rule 0: never link to the screen of a section that has an error. The old table sent users without `access-events` to `/porteiro/historico`.
    - A mixed Hikvision + camera result → bare camera route.
    - For `ultima` on cameras, `from` = the last reading.
    - The Hikvision-only Histórico link is used only when there are no `FALSE_POSITIVE`-triaged rows, because the screen shows them and the section excludes them.
11. **§4.5.5 projection.** Names pass through `textoLivre`. Defined where `sentido` comes from for each origin, or null.
12. **§4.7.1 mock:**
    - The new events' UUIDs come from a separate RNG stream.
    - "No existing fact changes" is impossible: Q036 and every site-wide LPR count change. Replaced it with an allow-listed diff through `verificar_gabarito`.
    - Explicit mapping from `sem_permissao` to sections.
    - New user `porteiro_sem_logs`.
13. **§4.7.2 eval:**
    - P05 fact pinned to 2, with a regex that forbids inventing a camera count.
    - P09 also accepts `ultima_passagem` and no longer requires "2".
    - Added P10 (the Q102 twin the design promised but did not specify), P11 (two plates), P12 (unit distractor), P13 (radar distractor) and P14 (access-section error and link rule 0).
    - `historico_placa` is added to `ferramentas_proibidas` for Q113 and the other clarification questions.
14. **§4.8 dataset:**
    - Listed the other banks and scenarios that would contradict the new routing: the `VAR_T_EXTRA` copies, `placa_local_contar`, `oca_dias/locais_placa`, `periodo_longo_placa`, the `escl_placa_*` follow-ups, `escl_hist_placa`, and both multi-turn generators.
    - Added the `placa_fonte_par` minimal-pair scenario.

### Checked and found sound

- **Permissions** are never weaker:
  - Access section = `access-events:view` = the `/porteiro/historico` gate.
  - Cameras = `VIDEO_MONITORING` + `cameras:view` = the `/porteiro/video-monitoramento/eventos` gate (`router.tsx:493-505`, `operational-permissions.ts:63,70`).
  - Hikvision needs both.
- **Writes:** none hidden. Everything is SELECT under `SET LOCAL statement_timeout`. The only writes are the existing audit rows. `triageLprEvent` is a separate PATCH and is not used.
- **Privacy:**
  - No person, owner, unit, credential value, snapshot path or payload is projected. That is stricter than `buscar_passagens`, which returns `pessoa`/`veiculo`.
  - Links carry only plate, ids and ISO times.
- **PWA:** no change needed. `parseHistoricoLink` and `parseCameraEventsLink` already read every key the design emits.

### Open questions

1. **"passagem" is both a generic word and the root of three tool names.** The design routes "última passagem da placa X" (Q021) to `historico_placa`. With a 9B model that will be the least reliable pair. Options:
   - (a) Keep the design. Rely on the `placa_fonte_par` training and report a separate `roteamento_placa` metric for the literal-"passagem" questions (Q001-Q003, Q007, Q021).
   - (b) Accept the passage tool as an alternative for literal-"passagem" questions in eval v1.

   Recommendation: (a), with a fallback to (b) if routing on those questions is below 85% after round 4.
2. **"entrou"/"saiu"** are directional, but neither section filters by `sentido`, and neither does `contar_passagens` today. Should the answer count both directions and say so, or should `sentido` be added (+~60 B)?
3. **Sites without `VIDEO_MONITORING`.** Every generic plate question then shows a cameras `MODULO_DESABILITADO` section. Should the backend return `cameras: null`, with a prompt rule saying "site sem câmeras: responda só o controle de acesso", to avoid noisy answers? That would be a small schema change.
4. **The Hikvision-only link** needs the false-positive count from the same query. If that is too costly, always use the bare `/porteiro/historico` in that case.
5. **`fonte` "Logs de acesso e Analytics LPR"** shows as a single chip in the PWA. Alternatively, the agent (`orquestrador.py:297-301`) could split the section sources into two entries of `fontes`. That is a one-line change and keeps the `fonte` enum unchanged.
6. **`sentido` for Heimdall/Intelligence in the UNION.** If it cannot be projected cheaply, drop it from the camera items (−1 field per item).
7. **Mock fact churn** (Q036 and the site-wide LPR counts): accept and re-author, or plant on site 2. See §4.7.1.
