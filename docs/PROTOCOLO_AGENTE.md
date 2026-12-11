# Protocolo agente ↔ backend ↔ PWA (v1, texto)

> Contrato de integração da rodada de código da v1. Quem escreve `agent/`, o módulo
> `src/module/assistant/` do AccessOS-backend e `src/features/assistant/` do AccessOS-pwa
> implementa **exatamente** o que está aqui. O que não está aqui fica fora da rodada.
>
> Escopo desta rodada: **só texto** (a voz, só transcrição, entrou depois: §11). Sem bloco
> `<contexto_sessao>`. O PWA já envia o contexto de tela; o backend valida e guarda no registro,
> mas **não** o injeta no prompt.
>
> **Rodada 4 (contrato v4, [PLANO_RODADA4.md](PLANO_RODADA4.md)).** Entram: 22 ferramentas em
> `shared/tools.json`; `consultar_ajuda`, executada no próprio agente e só relatada ao backend
> (§3.9); a lista de ferramentas por pedido (§3.10); e as telas novas de `link_tela` (§4.3.1).
> Os campos novos do protocolo só circulam quando o agente os declarou em `recursos` no `hello`
> e o backend os confirmou no ack (§3.4), então os dois lados podem ser publicados em qualquer
> ordem. Os detalhes de cada ferramenta (serviço, política, projeção) estão em `docs/rodada4/`.
> **Voz, fase 1 (§11).** Só transcrição, negociada pelo recurso `voz` do `hello`: o áudio vai do
> PWA ao agente, volta como texto editável e segue como pergunta escrita.
> **Fala, voz fase 3 (§12).** Resposta falada com TTS no servidor, negociada pelo recurso `fala`:
> o PWA pede a fala da resposta de uma pergunta ditada e recebe PCM em pedaços. Sem mudança em
> `shared/` nem nos hashes do contrato.
> Convenção: `repo/caminho:linha`. **(novo)** marca o que ainda não existe.
> Base: [PLANO_V1_AJUDA_VOZ.md](PLANO_V1_AJUDA_VOZ.md) §2.0, §2.1, §4.4, §5.2 e §5.3;
> contrato do modelo em [`shared/`](../shared/README.md).

## 0. Decisões

1. Dois namespaces Socket.IO no backend: `/assistant` para o agente (token de serviço, uma
   conexão só, a mais nova substitui a anterior) e `/assistant-user` para o PWA (mesma
   autenticação do `/ws`). O PWA **não** usa eventos no `/ws` (justificativa em §1.4).
2. O backend é a única autoridade de identidade. Ele gera o `requestId` (128 bits), guarda dono,
   usuário, tenant e site, monta o histórico e executa as ferramentas com a identidade do dono.
   O agente só cita `requestId`; qualquer outro campo de identidade vindo dele é ignorado.
3. O agente é sem estado: recebe o histórico pronto no formato OpenAI chat, preenche
   `shared/system_prompt.md`, conversa com o vLLM e pede ferramentas ao backend.
4. Cada ferramenta passa pela mesma cadeia de autorização das rotas HTTP equivalentes
   (módulo, permissão operacional, escopo direto de site), sempre com um site explícito.
   Isso deixa o assistente igual ou mais restrito que o PWA.
5. O backend valida a entrada de cada ferramenta contra `shared/tools.json` e a saída contra
   `shared/tool_results.schema.json`. Se a saída não passar no schema, o agente recebe
   `INDISPONIVEL`, nunca um resultado fora do formato treinado.
6. A funcionalidade é ligada por tenant com a chave de módulo nova `ASSISTANT`
   ("Assistente IA"), no mesmo catálogo e no mesmo painel dos outros módulos.
7. A v1 roda com **uma instância** do backend atendendo os dois namespaces. Não há adaptador
   compartilhado de Socket.IO (PLANO §2.0 e §8.3).

## 1. Componentes e namespaces

Fluxo: PWA → `/assistant-user` → registro e histórico no backend → `/assistant` → agente → vLLM
(`127.0.0.1`); cada ferramenta pedida pelo agente volta ao backend, que a executa com a
identidade do dono do pedido.

Arquivos novos no backend (`src/module/assistant/`, registrado em `src/app.module.ts`):
`assistant.module.ts`, `assistant-agent.gateway.ts`, `assistant-user.gateway.ts`,
`assistant-request.registry.ts`, `assistant-tools.service.ts`, `assistant-tool-policies.ts`,
`assistant-projections/*.ts`, `assistant-audit.service.ts`, `assistant-rate-limiter.ts` e
`contract/` (cópia de `tools.json` e `tool_results.schema.json`, ver §1.1).

### 1.1 `/assistant` (agente)

- Gateway no molde de `AccessOS-backend/src/module/controllers/controllers.gateway.ts:111-122`:
  `transports: ['websocket']`, `cors.credentials: false`, `maxHttpBufferSize: 1_048_576`.
- **Handshake:** `auth: { token }`. O backend compara `sha256(token)` com `sha256(ASSISTANT_AGENT_TOKEN)`
  (e com `ASSISTANT_AGENT_TOKEN_PREVIOUS`, se definido, para rotação) usando
  `crypto.timingSafeEqual` sobre os dois digests de 32 bytes. Hashear antes evita vazar o
  tamanho. Sem `ASSISTANT_AGENT_TOKEN` no ambiente, toda conexão é recusada.
- **Sem tenant no handshake.** Ao contrário de `controllers.gateway.ts:3518-3530`, o handshake
  não traz `tenantUuid`, usuário nem site; qualquer campo além de `token` é ignorado.
- Handshake com cabeçalho `Origin` é recusado: o agente não é navegador.
- Gate de pacotes: `gateSocketPacketsUntilReady` (`src/module/auth/socket-packet-admission.ts`)
  com `ready` resolvido só depois de `assistant:agent:hello` aceito (§3.4). Antes disso, só
  `assistant:agent:hello` é processado.
- **Uma conexão só, a mais nova substitui.** Quando um novo agente conclui o `hello`, o backend
  desconecta o anterior (`disconnect(true)`) e encerra os pedidos em andamento dele com
  `ASSISTENTE_INDISPONIVEL`. Um handshake com token errado ou `hello` recusado **não** derruba o
  agente atual.
- **Contrato:** o backend guarda uma cópia de `shared/tools.json` e
  `shared/tool_results.schema.json` em `src/module/assistant/contract/` com os SHA-256 em
  constantes. Um teste do backend recalcula os hashes. No `hello`, o agente manda os hashes dos
  arquivos que ele carregou; se divergirem, o `hello` é recusado com `CONTRATO_DIVERGENTE`.
  Valores na data deste documento (contrato v4, rodada 4; a cópia do backend e as constantes de
  `contract/assistant-contract.ts` mudam junto quando a fase 2 for publicada):
  `tools.json` = `25ce7185e5a5aad0a100b28592a7d702455102814a349d1211f779392ea58d02`,
  `tool_results.schema.json` = `661eabf238932ea32f5dcff6ed614248a2d29f3604e91b4bfd490c2d8802935e`,
  `system_prompt.md` = `241d75fbac27fbf66e3278e9d588953b305bc4b23baafe77344855c1a2ab209f`
  (este último só é registrado na auditoria; o backend não usa o prompt).
- O token autentica o serviço e não dá acesso a dados (`docs/ARQUITETURA.md`, Segurança).
  mTLS na frente do backend pode ser somado quando a infraestrutura permitir.

### 1.2 `/assistant-user` (PWA)

- Autenticação **idêntica** ao `/ws` (`src/module/websocket/websocket.gateway.ts`):
  - mesmo decorador de CORS (`:33-41`, `createOriginGuard`, `credentials: true`);
  - `extractToken` (`:414-437`: `Authorization: Bearer`, `handshake.auth.token` ou cookie de
    sessão com `handshake.auth.client`);
  - `authenticateClient` (`:328-345`: `AuthService.checkToken`, recusa `partner_context_ended`
    e `context_changed`);
  - `authSessionContext.trackSocket`/`forgetSocket` (`:79-114`, `:64-67`);
  - `gateSocketPacketsUntilReady(client, ready, assertSocketCurrent)` (`:69-77`): a sessão é
    revalidada **a cada pacote** recebido;
  - `assertSocketCurrent` (`:350-364`) também roda antes de cada ferramenta e antes de cada
    emissão ao PWA, no padrão de `respondToCurrentClient` (`:371-405`). Se falhar, o pedido é
    abortado e o socket é desconectado.
- Para não duplicar código, o backend extrai `extractToken`, `authenticateClient` e
  `assertSocketCurrent` para `src/module/auth/user-socket-auth.ts` **(novo)** e os dois gateways
  passam a usá-lo. Comportamento do `/ws` não muda.
- **Diferenças em relação ao `/ws`:** não entra em nenhuma sala (`/ws` entra em `tenantRoom` e
  `tenantUserRoom`, `:94-96`); só aceita `accountType === 'TENANT_USER'` com `activeTenant` e sem
  `partner_context`; recusa tenant bloqueado (`TenantAccessStatusService.resolve`,
  `src/module/auth/tenant-access-status.service.ts:67`, mesma regra do `AuthGuard`);
  `maxHttpBufferSize: 65_536`.
- Na conexão, se `ASSISTANT` não estiver ativo para o tenant, o backend emite
  `assistant:status {disponivel:false, motivo:"MODULO_DESABILITADO"}` e desconecta.
- Quando a conexão fica pronta, o backend emite `assistant:ready` e, logo depois,
  `assistant:status`. O PWA só envia `assistant:ask` depois de `assistant:ready`, por causa do
  gate de 16 pacotes e 20 s (`socket-packet-admission.ts:4-5`).

### 1.3 Uma instância

O agente abre uma conexão para `ASSISTANT_BACKEND_URL` e o registro vive em memória. Por isso o
deploy da v1 encaminha `/assistant` e `/assistant-user` para a **mesma** instância do backend
(o `docker-compose.yml` do backend hoje tem uma só). Se houver mais de uma, a instância sem
agente responde `ASSISTENTE_INDISPONIVEL`. Distribuir exige registro compartilhado (PLANO §8.3).

### 1.4 Por que `/assistant-user` e não eventos no `/ws`

O código não deixa o `/ws` mais simples nem mais seguro para este caso:

1. **Isolamento do tempo real operacional.** O `/ws` é compartilhado por várias partes do PWA:
   o socket do vídeo com lease (`AccessOS-pwa/src/lib/backend-websocket.ts:78-161`), o da sessão
   que recebe `tenant-modules:updated` (`src/contexts/AuthContext.tsx:113,673`) e o de
   `hooks/useSocket.ts`. O gate de admissão desconecta o socket inteiro quando algo falha
   (`socket-packet-admission.ts:20-27`), e `tenant:subscribe` também derruba o socket em caso de
   divergência (`websocket.gateway.ts:146-154`). Um erro ou rajada do assistente derrubaria
   alarmes, vídeo e módulos.
2. **Sem salas.** O `/ws` coloca todo socket nas salas do tenant (`:94-96`). No namespace
   dedicado não há sala alguma, e a resposta só sai por `socket.emit` no socket dono. Isso torna
   impossível um vazamento por broadcast.
3. **Limites próprios.** Buffer, taxa e concorrência ficam separados. A voz (§11) usa pedaços
   binários e limites que não cabem no `/ws`.
4. **Acoplamento.** `WebsocketGateway` depende de `ControllersService` via `forwardRef`
   (`:55-56`). O módulo do assistente fica independente e pode ser desligado sem tocar no `/ws`.
5. **Custo baixo.** É um socket a mais por aba, aberto **só** quando o usuário abre o painel pela
   primeira vez. A autenticação é reaproveitada por `user-socket-auth.ts`.

## 2. Registro de pedidos e conversas

### 2.1 Registro (`assistant-request.registry.ts`, em memória)

`requestId` = `crypto.randomBytes(16).toString('hex')` (32 caracteres hex minúsculos). Entrada:

```ts
type AssistantRequest = {
  requestId: string;          // 128 bits, gerado no backend
  auditId: string;            // randomUUID(), único id que vai para a auditoria
  clientRef: string;          // do PWA, para idempotência
  ownerSocketId: string;      // socket /assistant-user dono
  owner: WsTokenPayload;      // payload validado do JWT; vira o "actor" dos serviços
  tenantUuid: string;         // owner.activeTenant
  siteId: number;             // site ativo validado (§3.2)
  conversaId: string;         // uuid
  tela: TelaValidada | null;  // guardada, não usada no prompt da v1
  estado: 'AGUARDANDO_AGENTE' | 'EM_ANDAMENTO' | 'RESPONDENDO' | 'CONCLUIDO' | 'ERRO' | 'CANCELADO';
  chamadas: Map<string, ChamadaFerramenta>; // por callId, no máximo 6
  linksEmitidos: Set<string>; fontesEmitidas: Set<string>;
  deltaSeq: number; deltaChars: number;
  criadoEm: number; prazoEm: number;        // criadoEm + 90 s
};
```

- O agente só consegue referenciar `requestId`s presentes no registro com estado não terminal.
  `requestId` desconhecido, expirado ou terminal é recusado no ack e não executa nada.
- Campos de identidade enviados pelo agente (`tenant`, `usuario`, `site`, `userId` etc.) são
  ignorados. O `actor` de todo serviço é `owner`, que veio do JWT do PWA.
- Tudo que vai ao PWA sai por `server.to(ownerSocketId).emit(...)`, depois de conferir
  `client.connected` e `assertSocketCurrent(owner)`. Nunca por sala.
- Depois de um estado terminal, a entrada vira lápide por 10 s (eventos atrasados do agente são
  descartados em silêncio) e é removida.
- `clientRef` repetido pelo mesmo socket em até 60 s devolve o mesmo `requestId` em vez de criar
  outro pedido (o ack pode ter se perdido).

### 2.2 Prazos e limites

| Limite | Valor (env) | Ao estourar |
| --- | --- | --- |
| Ferramentas por pedido | 6 (`ASSISTANT_MAX_TOOL_CALLS`) | 7ª chamada recusada no ack com `LIMITE_FERRAMENTAS`; agente encerra com erro |
| Tempo por ferramenta | 15 s (`ASSISTANT_TOOL_TIMEOUT_MS`) | resultado `TEMPO_ESGOTADO` ao agente; o pedido continua |
| Tempo por pedido | 90 s (`ASSISTANT_REQUEST_TIMEOUT_MS`), desde o aceite | PWA recebe `TEMPO_ESGOTADO`; agente recebe `assistant:cancelar` |
| Ack do agente para `assistant:pergunta` | 5 s | `ASSISTENTE_INDISPONIVEL` |
| Pedidos simultâneos por usuário | 1 | `LIMITE` (`detalhe: "em_andamento"`) |
| Perguntas por usuário | 6/min e 60/h (`ASSISTANT_RATE_USER_PER_MIN`, `_PER_HOUR`) | `LIMITE` (`detalhe: "usuario"`) |
| Perguntas por tenant | 60/min (`ASSISTANT_RATE_TENANT_PER_MIN`) | `LIMITE` (`detalhe: "tenant"`) |
| Pedidos em andamento na instância | `max_concorrencia` do `hello` (padrão 4) | `LIMITE` (`detalhe: "capacidade"`) |
| Texto da pergunta | 1 a 1.000 caracteres | `PEDIDO_INVALIDO` |
| Resposta acumulada em deltas | 8.000 caracteres | pedido encerrado com `FALHA` |

A taxa é contada em memória, por janela deslizante, no aceite. Pergunta recusada não conta.

### 2.3 Histórico da conversa

- Chave `(userId, session_id, tenantUuid, siteId, conversaId)`, só em memória, TTL de 30 min
  renovado a cada turno (`ASSISTANT_CONVERSATION_TTL_MS`). No máximo 3 conversas por usuário
  (a mais antiga sai) e 2.000 na instância (LRU).
- **Zera** quando: muda o site (o `siteId` do pedido não bate com a chave, então nasce conversa
  nova); muda o tenant ou a sessão (o socket cai em `assertSocketCurrent` e o backend apaga as
  conversas daquele `session_id`); logout (idem); `assistant:conversa:nova`; TTL.
- Formato guardado = formato enviado ao agente, OpenAI chat, **sem** a mensagem `system`:
  `user`, `assistant` com `tool_calls` (`content: ""`), `tool` com `tool_call_id` e o resultado em
  JSON compacto (`separators=(",",":")`, sem escape de não ASCII), e `assistant` com a resposta
  final. É o mesmo formato do treino e do eval (`eval/run_eval.py:580-592`).
- O backend só grava o turno quando o pedido termina com `assistant:resposta` válida. Pedido com
  erro não entra no histórico.
- **Orçamento:** no máximo 3 turnos anteriores (`ASSISTANT_HISTORY_MAX_TURNS`) e 16.000
  caracteres serializados (`ASSISTANT_HISTORY_MAX_CHARS`). Se passar, o backend troca as
  mensagens de ferramenta dos turnos mais antigos por nada (fica só `user` + `assistant` final) e,
  se ainda passar, descarta turnos inteiros do mais antigo para o mais novo. Motivo: o prompt com
  as ferramentas já ocupa cerca de 8 mil tokens e o treino usou `max_seq_length` 12288
  (`training/config.yaml:24`).

## 3. Eventos

### 3.1 Resumo

| Sentido | Evento | Ack | Quando |
| --- | --- | --- | --- |
| backend → PWA | `assistant:ready` | não | conexão autenticada |
| backend → PWA | `assistant:status` | não | após `ready` e a cada mudança do agente |
| PWA → backend | `assistant:ask` | **sim**, corpo `AssistantAceito` ou `AssistantRecusa` | nova pergunta |
| PWA → backend | `assistant:cancelar` | sim | usuário fechou o painel ou cancelou |
| PWA → backend | `assistant:conversa:nova` | sim | botão "nova conversa" |
| backend → PWA | `assistant:resposta:delta` | não | streaming da resposta final |
| backend → PWA | `assistant:resposta` | não | resposta final (autoritativa) |
| backend → PWA | `assistant:erro` | não | erro depois do aceite |
| agente → backend | `assistant:agent:hello` | sim | logo após conectar |
| agente → backend | `assistant:agent:heartbeat` | não | a cada 10 s |
| backend → agente | `assistant:pergunta` | sim (5 s) | pedido aceito |
| backend → agente | `assistant:cancelar` | não | timeout, cancelamento ou dono caiu |
| agente → backend | `assistant:tool:call` | sim | o modelo pediu ferramenta |
| agente → backend | `assistant:tool:local` | sim | o agente executou uma ferramenta local (§3.9) |
| backend → agente | `assistant:tool:result` | não | ferramenta terminou |
| agente → backend | `assistant:resposta:delta` | não | streaming |
| agente → backend | `assistant:resposta` | sim | fim do pedido |
| agente → backend | `assistant:erro` | sim | falha do lado do agente |
| PWA ↔ backend | `assistant:voice:*` | §11.2 | voz, fase 1 (só com a voz disponível) |
| backend → agente | `assistant:voice:audio` | não | voz, fase 1 (recurso `voz`, §11.3) |
| agente → backend | `assistant:voice:transcript` / `assistant:voice:error` | não | voz, fase 1 (§11.3) |
| PWA → backend | `assistant:voice:speak` / `assistant:voice:speak:cancel` | sim / não | fala, voz fase 3 (§12.3) |
| backend → PWA | `assistant:voice:speech:start` / `:chunk` / `:end` / `:error` | não | fala (§12.3) |
| backend → agente | `assistant:voice:synthesize` / `assistant:voice:synthesize:cancel` | não | fala (recurso `fala`, §12.4) |
| agente → backend | `assistant:voice:speech:start` / `:chunk` / `:end` / `:error` | não | fala (§12.4) |

Payload inválido (tipo, tamanho, campo extra) é recusado: no ack quando há ack, senão
descartado com log de aviso sem conteúdo. Todos os objetos são `additionalProperties: false`.

### 3.2 PWA → backend

**`assistant:ask`**

```ts
type AssistantAsk = {
  clientRef: string;      // ^[A-Za-z0-9_-]{8,64}$ (crypto.randomUUID() serve)
  texto: string;          // 1..1000 após trim e NFC; caracteres de controle removidos
  conversaId?: string;    // uuid recebido em AssistantAceito; ausente = conversa nova
  siteId: number;         // activeSiteId de OperationalSiteContext (inteiro ≥ 1)
  tela: {
    pathname: string;     // ^/[A-Za-z0-9/_.:-]{0,199}$
    query: Partial<Record<'incident'|'camera'|'tipo'|'from'|'to', string>>;
    selecionados: Array<{ tipo: 'pessoa'|'veiculo'|'camera'|'local'|'dispositivo'|'ocorrencia'|'alarme'|'turno';
                          id: string }>;  // id ^[A-Za-z0-9-]{1,64}$, no máximo 3
    layout?: 'desktop' | 'celular';               // (rodada 4) shell montado
    menu?: Array<{ rota: string; grupo: string | null; grupo_tipo: 'grupo' | 'mais' | 'barra';
                   item: string }>;               // (rodada 4) menu visível no site ativo, até 60
  };
};
```

- **`siteId` vem no pedido**, porque o JWT não carrega site e as rotas HTTP também recebem o site
  por requisição. Ele sai de `activeSiteId` (`AccessOS-pwa/src/contexts/OperationalSiteContext.tsx:193-216`),
  **nunca da URL**. O backend valida: o site existe no tenant, `AuthService.getOperationalSiteScope`
  (`src/module/auth/auth.service.ts:2158`) o inclui quando `pwa_scope === 'SITE'`, e
  `TenantPermissionsService.hasDirectOperationalSiteScope` (`tenant-permissions.service.ts:306`)
  é verdadeiro. Se falhar, `SEM_PERMISSAO`.
- `tela`: o backend aplica a lista branca. Chave de query fora de `incident`, `camera`, `tipo`,
  `from` e `to` é descartada, assim como valor que não casa (`incident`/`camera`: `^\d{1,10}$`;
  `tipo`: `^[a-z_]{1,40}$`; `from`/`to`: ISO-8601 com até 40 caracteres). `pathname` inválido vira
  `null`, e itens a mais em `selecionados` são cortados. Erro em `tela` **não** recusa a pergunta.
  Os selecionados ficam marcados como não verificados: a v1 não resolve nem autoriza esses ids.
- (rodada 4) `tela.layout` e `tela.menu` servem só à ajuda (§3.9): dizem em que caminho do menu
  deste usuário fica cada tela. O backend saneia: `rota` precisa casar
  `^/(porteiro|admin)/[a-z0-9/_-]{1,80}$` e estar em `ASSISTANT_KNOWN_SCREENS`; `item` fica preso
  aos rótulos do código para aquela rota; `grupo` é um rótulo do código ou de template de site
  (`^[\p{L}\p{N} ·&()/,.-]{1,80}$`u), senão `null`. Rótulo que não casa vira o rótulo padrão;
  a entrada **nunca** é descartada (descartar faria a ajuda dizer que a tela não está no menu).
  O menu não libera dado nenhum: as ferramentas de dados mantêm as políticas do servidor.
- Ordem de checagem no aceite (a primeira que falha define a recusa): payload →
  `assertSocketCurrent` → tipo de conta e tenant → `ASSISTANT` ativo →
  site → agente pronto → pedido em andamento do usuário → taxa → capacidade.

Ack de sucesso:

```ts
type AssistantAceito = { ok: true; clientRef: string; requestId: string; conversaId: string; conversaNova: boolean };
```

Ack de recusa (nada foi enviado ao agente):

```ts
type AssistantRecusa = { ok: false; clientRef: string; codigo: CodigoPwa; detalhe?: string; mensagem: string };
```

Exemplo:

```json
{"clientRef":"f3b2c0de-6a1e-4c55-9d0e-2f7c1b8a9e10","texto":"quantas vezes a placa ABC1D23 passou hoje?",
 "siteId":12,"tela":{"pathname":"/porteiro/historico","query":{},"selecionados":[]}}
```
```json
{"ok":true,"clientRef":"f3b2c0de-6a1e-4c55-9d0e-2f7c1b8a9e10","requestId":"9f1c2a7be04d4c1f8a3e5b6d7c8e9f01",
 "conversaId":"2b7e1c9a-3f4d-4e5a-8b6c-7d8e9f0a1b2c","conversaNova":true}
```

**`assistant:cancelar`** `{requestId}` → ack `{ok: boolean}`. Só o socket dono cancela. O backend
encerra com estado `CANCELADO`, emite `assistant:cancelar` ao agente e não manda mais nada ao PWA.
Desconexão do socket dono tem o mesmo efeito.

**`assistant:conversa:nova`** `{conversaId}` → ack `{ok: true}`. Apaga a conversa se ela for do
mesmo usuário e sessão; caso contrário, não faz nada e responde `ok: true` do mesmo jeito.

### 3.3 Backend → PWA

```ts
type AssistantReady  = { socketId: string };
type AssistantStatus = { disponivel: boolean; motivo?: 'AGENTE_DESCONECTADO'|'MODELO_INDISPONIVEL'|'MODULO_DESABILITADO';
                         voz: boolean;     // (voz, fase 1) §11.1; sempre false com disponivel false
                         fala: boolean };  // (fala, voz fase 3) §12.1; sempre false com disponivel false
type AssistantDelta  = { requestId: string; seq: number; texto: string; descartar?: true };
type AssistantResposta = {
  requestId: string; conversaId: string;
  texto: string;                 // 1..4000, texto puro (o PWA nunca renderiza como HTML)
  fontes: string[];              // valores do enum $defs/fonte, sem repetição, na ordem em que apareceram
  link_tela: string | null;      // caminho do PWA começando com /porteiro/, ou null
  link_ajuda: string | null;     // (rodada 4) link da Wiki emitido pela ajuda (§3.9), ou null
};
type AssistantErro = { requestId: string; codigo: CodigoPwa; detalhe?: string; mensagem: string };
```

- `assistant:status` vai a todos os sockets do namespace na instância: não contém dado de tenant.
  `disponivel` é falso sem agente conectado, sem heartbeat há mais de 30 s ou com
  `modelo_ok: false` no último heartbeat.
- `seq` começa em 1 e é contínuo. `descartar: true` (com `texto: ""`) manda o PWA apagar o texto
  parcial; ocorre quando o agente descobre que o passo era chamada de ferramenta (§3.7, item 4).
- (rodada 4) `link_ajuda` vira o botão "Abrir na Wiki" (`target="_blank"`, `rel="noopener noreferrer"`),
  ao lado do botão de `link_tela`. O PWA só aceita `https://` de um host da lista
  `VITE_ASSISTANT_WIKI_HOSTS` (padrão: `wikia.acessos.cloud`, `wikia.accessos.com.br`) com caminho
  `[a-z0-9/_-]{0,120}` e âncora opcional `#[a-z0-9_-]{1,80}`; fora disso, o botão some.
- `assistant:resposta` substitui o texto acumulado dos deltas. Depois dela ou de `assistant:erro`,
  nada mais chega com aquele `requestId`.

Exemplo de resposta:

```json
{"requestId":"9f1c2a7be04d4c1f8a3e5b6d7c8e9f01","conversaId":"2b7e1c9a-3f4d-4e5a-8b6c-7d8e9f0a1b2c",
 "texto":"A placa ABC1D23 teve 4 passagens hoje (3 liberadas, 1 negada). Fonte: Logs de acesso, hoje de 00:00 a 16:10.",
 "fontes":["Logs de acesso"],"link_tela":"/porteiro/historico"}
```

### 3.4 Backend ↔ agente: sessão

**`assistant:agent:hello`** (agente → backend, com ack):

```ts
type AgentHello = {
  versao_agente: string;               // semver do agent/, até 32 caracteres
  contrato: { tools_sha256: string; results_sha256: string; prompt_sha256: string };
  modelo: string;                      // nome servido no vLLM, ex.: accessos-lora-v1
  max_concorrencia: number;            // 1..16
  recursos?: string[];                 // (rodada 4) até 8, ^[a-z_]{1,32}$: "ferramentas" (§3.10), "ajuda" (§3.9), "voz" (§11), "fala" (§12)
  ajuda?: { sha256: string; wikia_ref: string }; // (rodada 4) corpus da ajuda: ^[0-9a-f]{64}$ e ^[0-9a-f]{7,40}$
};
type AgentHelloAck =
  | { ok: true; limites: { max_ferramentas: 6; timeout_ferramenta_ms: 15000; timeout_pedido_ms: 90000 };
      recursos?: string[];                         // (rodada 4) os recursos do hello que o backend aceitou
      ajuda?: { base_url: string; dominio: string } } // (rodada 4) só com "ajuda" aceito
  | { ok: false; motivo: 'CONTRATO_DIVERGENTE' | 'PAYLOAD_INVALIDO' };
```

Sem `hello` aceito em 10 s, o backend desconecta. Depois de `ok: false`, o backend desconecta.

**Recursos (rodada 4).** Recurso desconhecido é ignorado e não recusa o `hello`. O ack devolve em
`recursos` só os que o backend entende, e cada lado só usa os campos novos de um recurso que
aparece **nos dois**: `ferramentas` habilita `assistant:pergunta.ferramentas` (§3.10); `ajuda`
habilita `assistant:pergunta.ajuda`, `assistant:tool:local` e `link_ajuda` na resposta (§3.9);
`voz` habilita `assistant:voice:audio`, `assistant:voice:transcript` e `assistant:voice:error` (§11.3);
`fala` habilita `assistant:voice:synthesize`, `assistant:voice:synthesize:cancel` e `assistant:voice:speech:*` (§12.4).
Sem o recurso, o backend não manda o campo (o validador estrito do agente recusaria um campo que
não conhece) e o agente não manda `link_ajuda`. `ajuda.base_url` vem de `ASSISTANT_WIKI_BASE_URL`
(só `https:`, sem caminho) e `ajuda.dominio` de `ASSISTANT_APPS_DOMINIO`; o agente usa as próprias
variáveis de mesmo nome só quando o ack não as traz.

**`assistant:agent:heartbeat`** (agente → backend, a cada 10 s):
`{em_andamento: number, modelo_ok: boolean}`. `modelo_ok` vem de `GET {VLLM_BASE_URL}/models`
feito pelo agente a cada 30 s. O ping/pong do próprio Socket.IO continua cuidando do transporte.

### 3.5 Backend → agente: pedido

**`assistant:pergunta`** (com ack em até 5 s):

```ts
type AssistantPergunta = {
  requestId: string;
  mensagens: ChatMessage[];   // histórico (§2.3) + {role:'user', content: texto}; sem 'system'
  agora: string;              // ISO-8601 com o deslocamento do fuso, sem frações: 2026-12-03T16:10:00-03:00
  timezone: string;           // IANA, ex.: America/Sao_Paulo
  site: { id: number; nome: string };
  usuario: { nome: string; papel: string };
  particao_cache: string | null; // HMAC opaco por tenant (§3.7); null sem ASSISTANT_CACHE_SALT_SECRET
  prazo_em: string;           // ISO-8601 UTC do fim do prazo de 90 s
  ferramentas?: string[];     // (rodada 4) só com o recurso "ferramentas": nomes que o usuário pode usar neste site (§3.10)
  ajuda?: {                   // (rodada 4) só com o recurso "ajuda" (§3.9)
    rota: string | null;      // pathname da tela, com ids trocados por ':id' (normalizeAuditPathname)
    layout: 'desktop' | 'celular' | null;
    menu: Array<{ rota: string; grupo: string | null; grupo_tipo: 'grupo' | 'mais' | 'barra'; item: string }> | null;
  };
};
type AssistantPerguntaAck = { aceito: true } | { aceito: false; motivo: 'OCUPADO' | 'PAYLOAD_INVALIDO' };
```

- `usuario.nome` = `owner.name`. `papel` = `"Operador"` na v1 (lacuna: mapear a persona do site,
  `site_contexts/site-contexts.service.ts:687-693`, para um rótulo). `site.nome` vem de `sites.name` do tenant.
- `timezone` = `ASSISTANT_DEFAULT_TIMEZONE`. **Lacuna:** a tabela `sites` não tem fuso
  (`prisma/tenant/schema.prisma:311`); todos os sites usam o padrão até isso existir.
- (rodada 4) `ferramentas` e `ajuda` são opcionais no validador do agente (`validar_pergunta`).
  `ferramentas` inválida (não é lista, mais de 32 nomes, nome fora de `shared/tools.json`) vale
  como ausente, ou seja, lista inteira; `ajuda` inválida também vale como ausente. Nenhum dos dois
  casos recusa o pedido com `PAYLOAD_INVALIDO`.
- Ack `aceito: false` ou sem ack: o pedido termina com `ASSISTENTE_INDISPONIVEL` (`OCUPADO` vira
  `LIMITE` com `detalhe: "capacidade"`).

**`assistant:tool:result`** (sem ack):

```ts
type AssistantToolResult = { requestId: string; callId: string; resultado: object }; // resultado conforme o schema, inclusive o formato `erro`
```

**`assistant:cancelar`** `{requestId, motivo: 'TEMPO_ESGOTADO'|'CANCELADO_PELO_USUARIO'|'DONO_DESCONECTADO'|'CONTEXTO_ALTERADO'|'MODULO_DESABILITADO'}`:
o agente aborta a chamada HTTP ao vLLM e esquece o pedido. Eventos posteriores do agente com esse
`requestId` são ignorados.

### 3.6 Agente → backend: execução

**`assistant:tool:call`** (com ack):

```ts
type AssistantToolCall = {
  requestId: string;
  callId: string;      // id do tool_call devolvido pelo vLLM, ^[A-Za-z0-9_.:-]{1,64}$, único no pedido
  nome: string;        // um dos nomes de shared/tools.json, exceto as ferramentas locais (§3.9)
  argumentos: string;  // exatamente function.arguments do modelo (string JSON), até 4.096 bytes
};
type AssistantToolCallAck =
  | { aceito: true }
  | { aceito: false; codigo: 'PEDIDO_DESCONHECIDO' | 'CALL_ID_REPETIDO' | 'LIMITE_FERRAMENTAS' | 'PAYLOAD_INVALIDO' };
```

- O agente **não** interpreta nem corrige os argumentos: manda a string crua. O backend faz o
  parse e valida contra o `parameters` da ferramenta em `tools.json` (ajv 8 em modo draft 2020-12,
  §4.1). JSON inválido, nome desconhecido ou schema violado viram
  `resultado = {ferramenta, erro:{codigo:"PARAMETRO_INVALIDO", ...}}`, entregue em
  `assistant:tool:result`, que o agente repassa ao modelo como mensagem `tool`.
- Chamadas paralelas do mesmo passo são permitidas. O backend executa cada uma assim que chega;
  o agente espera todos os `assistant:tool:result` do passo antes de chamar o vLLM de novo e os
  coloca no histórico na ordem dos `tool_calls` do modelo.
- (rodada 4) Ferramenta local (`consultar_ajuda`) em `assistant:tool:call` não é executada: o
  backend não tem política para ela e devolve `PARAMETRO_INVALIDO` ("Ferramenta local.") em
  `assistant:tool:result`. O caminho certo é `assistant:tool:local` (§3.9).
- (rodada 4) Ferramenta fora da lista `ferramentas` do pedido (§3.10) segue a cadeia normal:
  o backend confere tudo de novo e devolve `SEM_PERMISSAO` ou `MODULO_DESABILITADO` quando é o caso.
- Com `aceito: false` + `LIMITE_FERRAMENTAS`, o agente encerra com `assistant:erro`
  `{codigo:"LIMITE_FERRAMENTAS"}`.

**`assistant:resposta:delta`** `{requestId, seq, texto, descartar?}`: o backend confere o estado,
que `seq` seja o próximo e o limite de 8.000 caracteres, e repassa ao dono com o mesmo `seq`.

**`assistant:resposta`** (com ack `{ok: boolean}`):

```ts
type AgentResposta = { requestId: string; texto: string; fontes: string[]; link_tela: string | null;
                       link_ajuda?: string | null }; // (rodada 4) só com o recurso "ajuda", até 300 caracteres
```

O backend valida antes de entregar:
- `texto` com 1 a 4.000 caracteres, sem `<tool_call>` nem `<think>`;
- `fontes` ⊆ `fontesEmitidas` (as `fonte` de resultados **sem erro** deste pedido); o excedente é
  removido. (rodada 4) Em `historico_placa`, `fontesEmitidas` recebe a `fonte` do resultado e a de
  cada seção sem erro (`Logs de acesso`, `Analytics LPR`), para o agente poder citar as seções
  separadas; em `consultar_ajuda`, `Wiki do AccessOS`;
- `link_tela` ∈ `linksEmitidos` (os `link_tela` que o próprio backend pôs nos resultados deste
  pedido); se não estiver, vira `null`;
- (rodada 4) `link_ajuda` ∈ `linksAjudaEmitidos` (§3.9); se não estiver, vira `null`.

Depois disso, entrega `assistant:resposta` ao dono, grava o turno no histórico e fecha a
auditoria.

**`assistant:erro`** (com ack): `{requestId, codigo, mensagem_interna?}` com `codigo` em
`MODELO_INDISPONIVEL | LIMITE_FERRAMENTAS | LIMITE_PASSOS | CONTEXTO_LONGO | RESPOSTA_INVALIDA | FALHA_INTERNA`.
`mensagem_interna` (até 200 caracteres) só vai para o log; nunca para o PWA. Mapeamento em §5.3.

### 3.7 O que o agente faz com cada pergunta

1. Responde o ack de `assistant:pergunta` e monta o `system` a partir de `shared/system_prompt.md`:
   - `{{agora}}` = `"<dia da semana>, DD/MM/AAAA HH:MM (<agora>)"`, por exemplo
     `quinta-feira, 03/12/2026 16:10 (2026-12-03T16:10:00-03:00)`;
   - `{{timezone}}` = `"<timezone> (UTC±HH:MM)"`, com o deslocamento tirado de `agora`;
   - `{{site}}` = `site.nome`;
   - `{{usuario}}` = `"<nome> (<papel>)"`.
   É o formato do treino (`training/README.md`, "Convenções de data") e do eval
   (`eval/run_eval.py:138-149`).
2. Chama `POST {VLLM_BASE_URL}/chat/completions` com `model`, `messages = [system] + mensagens`,
   `tools` = as ferramentas de `shared/tools.json` nomeadas em `ferramentas` (§3.10), na ordem do
   arquivo, ou o arquivo inteiro sem a lista, `tool_choice: "auto"`, `temperature: 0`, `max_tokens: 1024`,
   `chat_template_kwargs: {"enable_thinking": false}`, `stream: true` e, quando
   `particao_cache` não é nulo e a versão do vLLM aceita, `cache_salt: particao_cache`
   (PLANO §3.3.6). `particao_cache` = `HMAC-SHA256(ASSISTANT_CACHE_SALT_SECRET, tenantUuid)` em
   hex, 32 caracteres: não identifica o tenant para o agente.
3. Se a resposta trouxer `tool_calls`, emite um `assistant:tool:call` por chamada, espera os
   resultados, acrescenta as mensagens `assistant` (com `tool_calls`, `content: ""`) e `tool` e
   volta ao passo 2. (rodada 4) Chamada de ferramenta local não vira `assistant:tool:call`: o
   agente a executa e a relata com `assistant:tool:local` (§3.9), mantendo a ordem do lote. No máximo 6 chamadas ao vLLM por pedido (`ASSISTANT_MAX_PASSOS`, mesmo
   padrão do eval, `run_eval.py:1019`); passou disso, `assistant:erro {codigo:"LIMITE_PASSOS"}`.
4. **Streaming:** o agente só repassa deltas de conteúdo depois que o passo mostra ser de texto,
   ou seja, já veio o primeiro caractere não branco de `content` sem nenhum delta de `tool_calls`.
   Se mesmo assim surgir uma chamada de ferramenta, envia `{descartar:true, texto:""}` e segue
   o ciclo. Os deltas são agrupados em pedaços de cerca de 40 caracteres ou 100 ms.
5. No fim, remove `<think>...</think>` residual e emite `assistant:resposta` com `fontes` (as
   `fonte` dos resultados sem erro, na ordem; em `historico_placa`, as `fonte` das seções sem
   erro) e `link_tela` (o último `link_tela` não nulo dos resultados sem erro de ferramentas de
   dados; o `link_tela` de `consultar_ajuda` só vale quando nenhuma ferramenta de dados do pedido
   deu um). (rodada 4) Com o recurso `ajuda`, também `link_ajuda` (§3.9).
6. HTTP 400 de contexto longo no vLLM vira `CONTEXTO_LONGO`; erro de conexão ou 5xx, depois de
   uma nova tentativa, vira `MODELO_INDISPONIVEL`.
7. O agente não loga pergunta, argumentos, resultados nem resposta: só os 8 primeiros caracteres
   do `requestId`, nomes de ferramenta, tempos e códigos.

### 3.8 Sequência completa

```
PWA                          backend                                    agente               vLLM
 │ assistant:ask ───────────► valida, cria requestId R, histórico
 │ ◄── ack {ok,requestId:R}   assistant:pergunta {R, mensagens,...} ───► ack {aceito}
 │                                                                      chat/completions ────►
 │                                                                      ◄── tool_calls: contar_passagens
 │                          ◄── assistant:tool:call {R, c1, "contar_passagens", "{\"placa\":\"ABC1D23\",...}"} (ack)
 │                          autoriza, executa, projeta, valida schema
 │                          assistant:tool:result {R, c1, resultado} ──►
 │                                                                      chat/completions ────►
 │ ◄── resposta:delta {R,1..n}◄── assistant:resposta:delta                ◄── texto (stream)
 │ ◄── assistant:resposta     ◄── assistant:resposta {R,texto,fontes,link_tela} (ack)
 │                          histórico += turno; auditoria
```

### 3.9 Ferramentas locais (`consultar_ajuda`) (rodada 4)

`consultar_ajuda` responde dúvidas de uso com a Wiki pública do AccessOS. O corpus
(`shared/ajuda/{corpus,telas,MANIFESTO}.json`, gerado de `AccessOS-infra/wikia` só com as seções
de operador) fica no agente, que executa a busca sem ir ao banco. Nenhum dado de tenant entra no
resultado além do `site` do pedido. Desenho completo em `docs/rodada4/design-ajuda.md` §7-§8.

**No agente.**
- `FERRAMENTAS_LOCAIS = {"consultar_ajuda"}`. O executor percorre o lote de `tool_calls` **na
  ordem** e o corta em trechos contínuos: um trecho remoto vai inteiro em `assistant:tool:call`;
  cada chamada local roda na hora e é relatada com `assistant:tool:local` (com ack) antes de o
  lote seguir. Assim o histórico do backend, que fica na ordem de chegada, repete a ordem do
  modelo.
- Os argumentos são validados contra `tools.json` como o backend faria; falha vira
  `PARAMETRO_INVALIDO` com o texto do backend. Corpus ausente ou com hash diferente do
  `MANIFESTO` vira `INDISPONIVEL`.
- Disponibilidade das telas vem de `assistant:pergunta.ajuda.menu` (casamento por prefixo de
  rota, como o menu do PWA): tela fora do menu do usuário sai com `disponivel: false` e sem passos.
  Sem `menu`, tudo sai disponível.
- Antes de devolver o resultado ao modelo, o agente passa o equivalente em Python de
  `neutralizarMarcadores` em todas as strings: o modelo lê o resultado local antes de o backend
  vê-lo.
- Chamadas locais contam no limite de 6 por pedido. Sem backend (eval, CLI), o próprio executor
  conta e devolve `LIMITE_FERRAMENTAS` na 7ª.
- O log tem só nome da ferramenta, tempo e quantidade de itens; nunca `pergunta`.

**Evento `assistant:tool:local`** (agente → backend, com ack):

```ts
type AssistantToolLocal = {
  requestId: string; callId: string;   // mesmas regras de assistant:tool:call
  nome: 'consultar_ajuda';             // um dos nomes de ASSISTANT_LOCAL_TOOLS
  argumentos: string;                  // function.arguments cru do modelo, até 4.096 bytes
  resultado: object;                   // até 16 KB, no formato de tool_results.schema.json
  links_ajuda: string[];               // até 4 links da Wiki que o agente pode mandar em link_ajuda (não vão ao modelo)
};
type AssistantToolLocalAck =
  | { aceito: true }
  | { aceito: false; codigo: 'PEDIDO_DESCONHECIDO' | 'CALL_ID_REPETIDO' | 'LIMITE_FERRAMENTAS' | 'PAYLOAD_INVALIDO' };
```

O backend (`coordinator.handleToolLocal`), nesta ordem:
1. pedido ativo e do socket deste agente; menos de 6 chamadas no pedido; `callId` inédito;
2. `assertOwnerCurrent` e módulo `ASSISTANT` ativo, como em §4.1;
3. `nome` em `ASSISTANT_LOCAL_TOOLS`, senão `PAYLOAD_INVALIDO`;
4. `argumentos` válidos contra `tools.json`;
5. `resultado` válido contra o schema e com `ferramenta: "consultar_ajuda"` (outra ferramenta →
   `PAYLOAD_INVALIDO`); resultado fora do schema é trocado por `INDISPONIVEL` antes de gravar;
6. `link_tela` mantido só se começa com `/porteiro/` **e** é uma `rota` de `tela.menu` do pedido
   (sem menu: casa o `LINK_PATTERN` do PWA, sem query); senão vira `null`;
7. cada `links_ajuda` precisa casar `^<base_url>/(?:[a-z0-9_-]+/)*[a-z0-9_-]*(#[a-z0-9_-]{1,80})?$`
   e entra em `linksAjudaEmitidos`; `<base_url>/` é sempre aceito;
8. grava pelo mesmo caminho de `completeToolCall` (histórico, `fontesEmitidas`, auditoria com
   `local: true` e `ajuda_sha256`), sem emitir nada ao agente. `pergunta` é mascarada na auditoria
   como os demais argumentos.

Ack `aceito: false` é tratado pelo agente como um `tool:call` recusado (mesmos códigos).

**Na resposta.** O agente escolhe `link_ajuda` entre os itens **disponíveis** das ajudas do
pedido: o primeiro cujo `titulo` aparece no texto final; senão o primeiro item. Linha do
Glossário → `<base_url>/referencia/glossario`; cartão de tela → a primeira seção mapeada (ou
`/operacao/pwa#menu`); todas as ajudas com `total` 0 → `<base_url>/`; nenhuma ajuda no pedido →
`null`. O backend só repassa um `link_ajuda` que esteja em `linksAjudaEmitidos`.

### 3.10 Lista de ferramentas por pedido (rodada 4)

Com o recurso `ferramentas`, o backend manda em cada `assistant:pergunta` a lista dos nomes que
**este usuário pode usar no site ativo**, e o agente passa ao vLLM só os schemas dessas
ferramentas.

- **Cálculo (backend).** `AssistantToolCatalogService.ferramentasDisponiveis(owner, tenant, siteId)`
  usa as mesmas checagens da execução (§4.1, passos 5-7) pela função `avaliar(ctx, politica)`,
  que devolve `null | 'SEM_PERMISSAO' | 'MODULO_DESABILITADO'` sem lançar exceção. Uma ferramenta
  entra quando a política dela passa. Nas compostas (`historico_placa`, `agenda`,
  `status_dispositivos`) basta **uma** seção passar; nas que têm modo ou tipo com política própria
  (`alarmes`, `eventos_camera`, `ocorrencias`, `resumo_turno`, `rastreamento`,
  `resolver_entidade`) basta **algum** modo ou tipo passar. `consultar_ajuda` e `resolver_entidade`
  entram sempre. Resultado em cache por 60 s por (usuário, site).
- **Ordem.** A lista sai na ordem de `shared/tools.json`, e o agente também monta `tools` nessa
  ordem, qualquer que seja a ordem recebida. Usuários com o mesmo perfil geram o mesmo prefixo, e o
  prefix cache do vLLM acerta entre eles.
- **Agente.** `validar_pergunta` aceita até 32 nomes, todos do contrato; lista ausente ou inválida
  vale como lista inteira. Esse caminho é seguro: só custa tokens.
- **Não é controle de acesso.** O backend continua conferindo cada `assistant:tool:call` (§4.1):
  se o modelo chamar uma ferramenta fora da lista (citada numa regra do prompt, por exemplo), a
  chamada passa pela cadeia normal e volta `SEM_PERMISSAO` ou `MODULO_DESABILITADO`, que a regra 9
  do prompt já ensina a explicar. A lista também não é segredo: só reduz o prompt e os
  confundidores do modelo. A regra 1 do prompt ensina a dizer que a consulta não está disponível
  quando a ferramenta do assunto não veio.
- **Treino e eval.** Cada exemplo de treino e cada pergunta do eval levam `ferramentas`, montada
  pela mesma regra a partir do perfil do usuário simulado (`docs/PLANO_RODADA4.md` §2.4 e §6.2).
  Medição do prefixo: `training/medir_prefixo.py`.

## 4. Ferramentas no backend

### 4.1 Cadeia comum (`assistant-tools.service.ts`)

Para cada `assistant:tool:call`, nesta ordem:

1. **Registro:** `requestId` válido e não terminal, `callId` inédito, menos de 6 chamadas
   (contando as locais, §3.9). Se falhar, recusa no ack.
2. **Sessão:** `assertSocketCurrent(owner)`. Se falhar, o pedido é abortado
   (`CONTEXTO_ALTERADO` ao PWA, `assistant:cancelar` ao agente) e o socket dono é desconectado.
3. **Módulo do assistente:** `TenantModulesService.assertTenantHasModules(tenant, ['ASSISTANT'])`
   (`tenant-modules.service.ts:761`). Se falhar, o pedido é abortado com `MODULO_DESABILITADO`.
4. **Argumentos:** `JSON.parse` + ajv 8 (`ajv/dist/2020` + `ajv-formats`, dependência nova de
   produção; o `ajv` 6 do `package.json` é de dev e não entende 2020-12). → `PARAMETRO_INVALIDO`.
5. **Site:** sem `site_id` nos argumentos, vale `registro.siteId`. Com `site_id` diferente, o
   site precisa existir no tenant (senão `ENTIDADE_NAO_ENCONTRADA`) e passar pelas mesmas checagens
   de §3.2 (senão `SEM_PERMISSAO`).
6. **Módulo de dados:** `assertTenantHasModules(tenant, modulos, siteId)`, **sempre com o site**,
   aplicando também a disponibilidade por site. → `MODULO_DESABILITADO`.
7. **Permissão:** a regra da tabela de §4.2, sempre com `siteId` e `requireSiteIdWhenScoped: true`,
   via `TenantPermissionsService.hasPermission`/`hasExplicitPermission`
   (`tenant-permissions.service.ts:192,290`), mais `hasDirectOperationalSiteScope` (`:306`) em
   **todas** as ferramentas. → `SEM_PERMISSAO`.
8. **Período:** sem `inicio` e `fim`, últimas 24 h (12 h em `resumo_turno` sem turno aberto) com
   `padrao_aplicado: true`; só `inicio` → até agora; `inicio > fim` → `PARAMETRO_INVALIDO`
   ("O início do período é posterior ao fim."); janela maior que 92 dias → `PERIODO_MUITO_LONGO`.
   Exceções de `shared/README.md` ("Convenções do retorno") e das descrições de `tools.json`
   (rodada 4: `agenda` de hoje até 30 dias à frente; `encomendas` abertas sem janela;
   `visitas_abertas` sem datas não filtra data; `rastreamento` por modo; `estacionamento`,
   `status_dispositivos`, `comunicados` e `plantas` são situação atual, com `periodo: null`).
   `limite` nunca passa de 50.
9. **Execução** do serviço com `actor = owner` e prazo de 15 s (`Promise.race`; a consulta ao
   banco pode seguir até terminar, mas o resultado é descartado).
10. **Projeção** para `$defs/resultado_<nome>`: corte de itens, `truncado`, `total` real, datas
    no fuso, máscaras, texto livre com até 500 caracteres e `link_tela` (§4.3).
11. **Validação de saída** com ajv contra `resultado_<nome>`. Se falhar, loga o caminho do erro
    (sem valores) e devolve `INDISPONIVEL`.
12. Guarda a chamada (nome, argumentos normalizados, contagens, tempo, código) no registro para
    o histórico e a auditoria, e emite `assistant:tool:result`.

**Rodada 4.** Entre os passos 4 e 6, `normalizarArgumentos(nome, argumentos, informados)` infere
o `modo` de `alarmes` (com `termo` ou `alarme_id`, `procedimento`) e de `estacionamento` (placa →
`veiculos`, unidade → `unidades`, senão `lotacao`) e registra a inferência em `avisos`. As
ferramentas compostas (`historico_placa`, `agenda`, `status_dispositivos`) avaliam cada seção com
a política dela (`SECOES_DE_POLITICA`): seção recusada volta como erro **da seção** (ou `null` em
`totais`/`contagem`, com aviso), e a chamada inteira só falha quando nenhuma seção passa. A
auditoria grava `secoes: {nome: 'OK' | codigo | 'NAO_CONSULTADA'}`.

Exceções dos serviços: `BadRequestException` → `PARAMETRO_INVALIDO`; `NotFoundException` →
`ENTIDADE_NAO_ENCONTRADA`; `ForbiddenException` → `SEM_PERMISSAO`; o resto → `INDISPONIVEL`.

**Paridade com as rotas HTTP.** `assistant-tool-policies.ts` declara, por ferramenta, módulos e
requisito de permissão. Um teste lê os metadados reais dos controllers com
`Reflect.getMetadata(TENANT_PERMISSION_METADATA_KEY, Controller.prototype.metodo)` e
`TENANT_MODULES_METADATA_KEY` (`src/decorators/tenant-permission.decorator.ts`,
`require-module.decorator.ts`) e falha se a política do assistente ficar mais fraca que a rota
reaproveitada.

### 4.2 Mapeamento

Caminhos relativos a `AccessOS-backend/src/module/`. "Escopo direto" =
`hasDirectOperationalSiteScope` (aplicado a todas, §4.1.7).

| Ferramenta | Serviço reaproveitado (rota de referência) | Módulo | Permissão | Observações de escopo |
| --- | --- | --- | --- | --- |
| `resolver_entidade` `tipo=pessoa` | `PersonService.search(siteId, tenant, termo)` `person/person.service.ts:792` (`GET person/search`, `person.controller.ts:143-167`) | — | `people:view` | mesma regra de `assertPersonSiteScope` (`person.controller.ts:648-666`) |
| `resolver_entidade` `tipo=veiculo` | `ParkingService.listTagPage(tenant, siteId, filtro)` `parking/parking.service.ts:727` (`GET parking/tags/list/page`, `parking.controller.ts:226`) | `PARKING` | `parking:view` explícita | regra de `requireVehiclePlateView` (§4.4) |
| `resolver_entidade` `tipo=unidade` | `CondominiumsService.getBySite(siteId, tenant)` `condominiums/condominiums.service.ts:66` | `CONDOMINIUMS` | `condominiums:view` (inferida pelo guard) | filtro por `termo` em memória |
| `resolver_entidade` `tipo=local` | `LocationsService.findLocationsBySiteId(siteId, tenant)` `locations/locations.service.ts:31` | — | `locations:view` (inferida) | filtro em memória |
| `resolver_entidade` `tipo=dispositivo` | `AcsDevicesService.findAll(tenant, siteId)` `acs_devices/acs-devices.service.ts:176` | — | `acs-devices:view` | filtro em memória |
| `resolver_entidade` `tipo=camera` | `CameraDevicesService.findAll(tenant)` `camera_devices/camera-devices.service.ts:179` + `CameraSiteScopeService.filterBySite` | `VIDEO_MONITORING` | `cameras:view` (inferida) | manter só `siteId` do pedido |
| `resolver_entidade` `tipo=site` | `SiteService.findAll(tenant, allowedSiteIds)` `sites/site.service.ts:67`, com `getOperationalSiteScope` como `site.controller.ts:131-147` | — | `sites:view` (inferida) | só sites do escopo do usuário |
| `buscar_passagens` | `AccessEventsService.list(tenant, query, actor)` `access_events/access-events.service.ts:65` (`GET access-events`, `access-events.controller.ts:40-56`) | — | `access-events:view` | `access_only: true` sempre; `site_id` = site resolvido |
| `contar_passagens` | mesmo `list` com `limit: 1` → `meta.total` e `meta.summary` (`:311-325`) | — | `access-events:view` | `agrupar_por` exige consulta nova (§4.4) |
| `ultima_passagem` (pessoa) | `PresenceService.getPersonPresence(tenant, personId, siteId)` `presence/presence.service.ts:26` (`GET presence/person/:id`) | — | `people:view` **explícita** (`PresenceScopeGuard`, `presence/presence-scope.guard.ts`) | fonte `Presença` |
| `ultima_passagem` (placa, ou pessoa com `apenas_concedidas`) | `AccessEventsService.list` com `limit: 1` (+ `granted: true`) | — | `access-events:view` | fonte `Logs de acesso` |
| `observacoes_lpr` | `CameraAnalyticsService.listEvents(tenant, query, actor)` `camera_analytics/camera-analytics.service.ts:2257` com `type=vehicle_attributes`, `include_intelligence=true` (`GET camera-analytics/events`, `camera-analytics.controller.ts:119-132`) | `VIDEO_MONITORING` | `cameras:view` | itens = `data` (Heimdall) + `intelligence` (observações), ordenados por horário |
| `veiculo_por_placa` | `ParkingService.findVehicleByPlate` `parking.service.ts:767`, `listVehicleAlerts` `:798`, `listLprBlacklist` `:901` (`parking.controller.ts:271-327,378`) | `PARKING` | `parking:view` explícita | regra de `requireVehiclePlateView` |
| `eventos_camera` `lista` | `CameraAnalyticsService.listEvents` (`type`, `camera_id`, `triage_status`, `from`, `to`, `limit`) | `VIDEO_MONITORING` | `cameras:view` | — |
| `eventos_camera` `resumo` | `CameraAnalyticsService.listEventsSummary` `camera-analytics.service.ts:2680` (`GET camera-analytics/events/summary`, `controller.ts:152-164`) | `VIDEO_MONITORING` | `cameras:view` | `days` = `dias`; `tz_offset_minutes` do fuso |
| `ocorrencias` `lista` | `IncidentsService.list(tenant, filtros)` `incidents/incidents.service.ts:535` (`GET incidents`, `incidents.controller.ts:319-406`) | `INCIDENTS` (com disponibilidade por site, `:67-69`) | `incidents:view` | `minhas=true` → `assigned_user_uuid = owner.id`, como o controller faz com `mine` |
| `ocorrencias` `metricas` | `IncidentsService.getMetrics(tenant, {site_id, window_days})` `:2483` (`incidents.controller.ts:256-278`) | `INCIDENTS` | `incidents:view` | — |
| `alarmes` `lista` | `AlarmCenterService.list(tenant, dto, owner.id)` `alarm_center/alarm-center.service.ts:191` (`GET alarm-center`, `alarm-center.controller.ts:80-105`) | `ALARM_CENTER` | `alarm-center:view` | `minha_fila` → `audience: 'MY_QUEUE'`; site sempre presente, então `assertTenantWidePermission` não se aplica |
| `alarmes` `metricas` | `AlarmCenterService.getMetrics` `:1932` (`alarm-center.controller.ts:259-275`) | `ALARM_CENTER` | `alarm-center:view` | — |
| `resumo_turno` | `ShiftAccessService.assertSiteAccess(tenant, actor, siteId, 'view')` `operator_shifts/shift-access.service.ts:69` + `OperatorShiftsService.getCurrent(..., {includePaused:true})` `operator-shifts.service.ts:72`; `ShiftBookService.list` `shift_book/shift-book.service.ts:133`; `ShiftPendingItemsService.list(..., status:'OPEN')` `shift-pending-items.service.ts:148` | `SHIFT_BOOK` | regras de turno do próprio serviço | `actor` = `{name, userId}`, como `getActor` (`shift-book.controller.ts:190-199`) |
| `visitas_abertas` | `VisitorsService.listOperatorInvites(tenant, {siteId, kind, status}, owner.id)` `visitors/visitors.service.ts:920` (`operator-visitor-invites.controller.ts:76-143`) | `VISITORS` (com disponibilidade por site) | `people:view` **explícita** (`VISITOR_PERMISSION`, `:50-54`) | `termo` filtrado em memória |
| `consultar_pessoas` | `PersonService.findSummariesPage(siteId, tenant, filtro)` (`GET person/list/page`, `person.controller.ts:107-141`, a mesma consulta da tela `/porteiro/pessoas`) com filtros novos opcionais em `PersonPageFilter` (§4.4 item 8) | — | `people:view` (como a rota) | `total` = total real de `list/page`; só pessoas com `site_id` = site do pedido e não excluídas, como a tela |

Ferramentas e modos da rodada 4 (`historico_placa`, `agenda`, `encomendas`, `estacionamento`,
`status_dispositivos`, `comunicados`, `plantas`, `rastreamento`, `alarmes` `procedimento`,
`resumo_turno` `equipe`, `visitas_abertas` estendida e `resolver_entidade` `beacon`): serviço,
política e projeção em `docs/rodada4/design-*.md` (seção "Backend" de cada uma, corrigida pela
"Revisão") e lista de métodos novos em `docs/PLANO_RODADA4.md` §4.2. Todas só leem: cada método
novo tem teste com o Prisma que falha em qualquer escrita
(`src/module/assistant/testing/prisma-somente-leitura.ts`). `consultar_ajuda` não tem política:
é local (§3.9).

Mapeamento de parâmetros e valores padrão: tabela "Mapeamento de parâmetros" de
[`shared/README.md`](../shared/README.md). O backend não aceita nada fora de `tools.json`.

### 4.3 Derivações e máscaras obrigatórias

- **Datas:** toda data sai como ISO-8601 com o deslocamento de `ASSISTANT_DEFAULT_TIMEZONE`.
  `periodo.fuso` = nome IANA.
- **`site`** do envelope = `{id, nome}` do site resolvido.
- **Passagens:** **nunca** usar `subject_identifier` de `AccessEventsService.list`, que pode
  conter o CPF (`access-events.service.ts:300`). `credencial.valor_mascarado` vem de
  `credential_value_masked`; código de TAG sai mascarado (`********1234`). `motivo_descricao`
  usa os rótulos de `AccessOS-pwa/src/utils/accessEventReason.ts`, portados para
  `src/module/assistant/access-reason-labels.ts` **(novo)** com teste de igualdade contra uma
  cópia dos casos de `accessEventReason.test.ts`.
- **`resolver_entidade`:** até 10 itens; `ambiguo = total > 1`, exceto quando exatamente um item
  casa com o termo inteiro, sem diferença de caixa e acento. `cpf_mascarado` só em pessoa e só com
  a máscara que `person/search` já devolve; `detalhe` = tipo de pessoa e unidade (pessoa), placa
  e titular (veículo), local pai (local), sentido (dispositivo).
- **`eventos_camera`:** `tipo_descricao` com os rótulos PT-BR da lista de analíticos do PWA
  (`src/components/video-monitoring/CameraAnalyticsEventsList.tsx`), portados com teste.
- **`observacoes_lpr`:** `origem` ← `INTELLIGENCE_LPR` para observações de `intelligence`,
  `HEIMDALL_LPR`/`HEIMDALL_RADAR` pelo `vehicle_kind`; parâmetro `origem` → `vehicle_kind`
  (`intelligence`, `heimdall_lpr`, `radar`); `cadastro` ← `vehicle_match`.
- **Cadastro da placa vista pela câmera** (rodada 4, `$defs/veiculo_cadastrado`): resumo
  `{placa, descricao, unidade, titular}` do cadastro de estacionamento, com a mesma normalização de
  `veiculo_por_placa` (lista de bloqueio fora) e só quando a placa tem **exatamente um** cadastro.
  Nunca leva TAG, CPF, e-mail, telefone nem foto; `titular` = `pessoa_ref`, `unidade` = `unidade_ref`.
  Só entra quando o usuário passa na política de `veiculo_por_placa` (`PARKING`, `parking:view`
  explícita e a regra de placa); sem ela, ou se a consulta do cadastro falhar, o campo fica de fora
  e a ferramenta responde normalmente. `observacoes_lpr` → `veiculos`: placas distintas dos itens
  com `cadastro = REGISTERED`, na ordem dos itens, no máximo 20, consultadas numa leitura só
  (`ParkingService.findVehiclesByPlates`, nunca uma consulta por placa); ausente quando nenhuma
  sobra. `historico_placa` → `veiculo`: o cadastro da placa pedida (uma placa, a mesma leitura),
  vale para as duas seções. O resumo diz de quem é o veículo, não quem dirigia nem se a cancela
  abriu: leitura de câmera nunca vira passagem (regra 11 do prompt: "visto pela câmera", nunca
  "passou").
- **Texto livre** (`titulo`, `descricao_resumo`, `texto`, nomes de câmera): cortado em 500
  caracteres, sem caracteres de controle. Não há outra sanitização: a regra 7 do prompt trata.
- **`consultar_pessoas`:** projeção por lista branca (`assistant-projections/pessoas.ts`,
  **novo**): `{id, nome, tipo_pessoa, unidade, situacao, site_id}` e nada mais. Nunca espalhar o
  resumo da pessoa: `email`, `cpf`, `phone_number`, `document_value`, `face_url`, `hasFace`,
  `visit` e `siteIds` não saem. `tipo_pessoa` = nomes dos tipos ativos (`person_type_name`);
  `unidade` = rótulo do vínculo `structureLink` (ex.: `Bloco A - 101`) ou `null`. `termo` usa um
  predicado **só de nome** (dobrando acento e caixa), nunca os ramos de e-mail, CPF ou matrícula da
  busca da tela, e é recusado com `PARAMETRO_INVALIDO` quando, depois do trim, tem menos de 2
  caracteres, não tem letra, tem `@` ou tem mais de 2 dígitos. `tipo_pessoa` é resolvido com leitura simples de `person_type_definitions` do
  tenant e site (igual sem acento e caixa; senão por prefixo, aceitando plural, preferindo os tipos
  cobertos por inteiro pelas palavras faladas: "funcionários" → só Funcionário, como "funcionário";
  "terceirizados" → Funcionário terceirizado); nunca chamar
  `PersonTypesService.findAll`/`getById`, que gravam os tipos padrão. Tipo inexistente →
  `ENTIDADE_NAO_ENCONTRADA` com "Tipos cadastrados: …" do site. `periodo = null`;
  `truncado = total > itens.length`.
- **`visitas_abertas`:** `ultimo_acesso` só quando o serviço já anexou `latest_access_event`.
  `listOperatorInvites` chama `processValidityForTenant`, que expira convites vencidos; a
  auditoria marca `efeito_colateral: "expira_convites_vencidos"` (`shared/README.md`).
- **`link_tela`** (rotas reais do `AccessOS-pwa/src/router.tsx`; montado em
  `src/module/assistant/assistant-tool-links.ts`, com as chaves de `CHAVES_DO_LINK`):
  `buscar_passagens`/`contar_passagens` → `/porteiro/historico` com os filtros da consulta;
  `ultima_passagem` → `/porteiro/historico` só com placa (de `from` = minuto da última passagem
  até `to` = agora, ou até 92 dias depois dela quando é mais antiga que isso, para a passagem
  aparecer na tela; sem passagem, só a placa), e `null` por pessoa; `observacoes_lpr`/`eventos_camera` → `/porteiro/video-monitoramento/eventos`;
  `alarmes` → `/porteiro/alarmes` (filtros só com `minha_fila`); `ocorrencias` →
  `/porteiro/incidentes` (com `incident=<id>` quando a lista tem exatamente um item);
  `resumo_turno` → `/porteiro/livro-de-turnos`; `visitas_abertas` → `/porteiro/visitantes`;
  `veiculo_por_placa` → `/porteiro/veiculos?q=<PLACA>` (nunca preencher o formulário de entrada
  manual de `/porteiro/estacionamento`); `consultar_pessoas` → `/porteiro/pessoas`;
  `resolver_entidade` e os modos `metricas` de `alarmes`/`ocorrencias` → sem filtro ou `null`.
  Isso corrige `/logs-acesso` e afins do treino (`training/dataset/generate.py`, `LINK_TELA`).
  (rodada 4) As telas das ferramentas novas estão na tabela de §4.3.1; `consultar_ajuda` só
  devolve a rota de uma tela do menu, sem query (§3.9).
  O modelo não repete o link; trocar o valor não exige retreino. O link leva os filtros que
  a ferramenta aplicou, pelo contrato abaixo.

#### 4.3.1 Filtros na query de `link_tela` (contrato por tela)

Fonte da verdade: a tabela do cabeçalho de `AccessOS-pwa/src/lib/assistant-deep-link.ts` (o
que cada tela lê) e `CHAVES_DO_LINK` em `AccessOS-backend/src/module/assistant/
assistant-tool-links.ts` (o que o backend pode emitir). As duas listas de chaves são iguais;
quando divergirem deste texto, valem elas.

Regras para todas as telas:

- Montar com `URLSearchParams` a partir **do mesmo DTO** usado na consulta, com conjunto fixo de
  chaves por tela, e omitir as vazias. Instantes sempre com `toISOString()` (UTC com `Z`), nunca
  `+hh:mm`: o `+` vira espaço ao decodificar.
- A query só pode ter os caracteres do `LINK_PATTERN` do PWA (`assistant-links.ts:7`):
  caminho + `?` + `[A-Za-z0-9_=&:.+%-]{1,200}`. Até 200 caracteres: se passar, **tirar
  parâmetros** (do menos para o mais importante) em vez de cortar o texto; o backend ainda limita
  o link inteiro a 512 (`assistant-payloads.ts`). Link fora do padrão some sem erro no PWA.
- **Nunca nome de pessoa, CPF, e-mail ou termo de busca de pessoa na URL** (o link vai para a
  auditoria e para o histórico do navegador; a tela de pessoas manda a busca em cabeçalho).
  Placa, IDs (pessoa, local, dispositivo, câmera, alarme) e instantes podem ir.
- Nenhuma chave é repetível; chave de valor único repetida é ignorada pela tela. Chave
  desconhecida ou valor inválido é ignorado um a um pela tela, sem rejeitar o link.
- `from`, `to`, `camera`, `tipo` e `incident` mantêm os nomes que o contexto de tela já aceita
  (`ASSISTANT_QUERY_ALLOWLIST`). `q`, `pessoa` e as demais chaves não entram nessa lista.
- Um link com filtros descreve a consulta inteira: os outros filtros da tela voltam ao padrão
  (em incidentes, só `incident` mantém os filtros atuais).
- (rodada 4) Exceções a "instantes com `toISOString()`": `/porteiro/eventos` e
  `/porteiro/areas-comuns` filtram por **data local** (`de`/`ate` = `YYYY-MM-DD` no fuso do site),
  emitidas só quando a janela cobre dias inteiros. Exceção a "rota sem query": em
  `/porteiro/rtls`, a aba (`aba=alertas`) é mantida mesmo sem filtro, porque a rota pura abre outra
  aba.
- (rodada 4) Resultado com seções: **nunca** apontar para a tela de uma seção que voltou com
  `erro` ou que não foi consultada (o usuário pode não ter a tela). Sem seção válida, `null`.
- Se a tela não consegue reproduzir o recorte da resposta, o backend emite a rota sem query, em
  vez de um link que mostraria outro total. Vale também para a janela: acima de 92 dias
  (histórico) ou 31 dias (eventos de câmera) o link sai sem nenhum filtro, porque sem `from`/`to`
  a tela volta ao período padrão (hoje) e placa, pessoa ou câmera mostrariam outra lista.

| Tela | Chaves que a tela lê | O que o backend emite |
| --- | --- | --- |
| `/porteiro/historico` | `from` + `to` (ISO `Z`, juntos, até 92 dias); `placa`; `pessoa` (id); `local` (id de local, nunca de câmera); `dispositivo` (id); `resultado` (`liberado`\|`negado`); `sujeito` (`PERSON`\|`VEHICLE`\|`UNKNOWN`); `acessos=1` | `linkHistorico` a partir de `consultaDePassagens` (`from`/`to`, `subject_search`, `person_id`, `location_id`, `device_id`, `granted`, `subject_type`, `access_only`). `motivo` e `unidade` não têm filtro na tela e ficam fora. Ex.: `/porteiro/historico?from=2026-11-30T15:05:00.000Z&to=2026-12-07T15:05:00.000Z&placa=ABC1D23&acessos=1`. (rodada 4) `historico_placa`: seção de acesso com `total > 0`, ou as duas seções com 0 e sem erro → o recorte da seção de acesso com `acessos=1` (modo `ultima`: `from` = minuto do último registro, `to` = agora; sem registro, só `placa` e `acessos=1`); acesso 0 e câmeras só com `HIKVISION_LPR`, sem leitura triada como falso positivo → o mesmo recorte **sem** `acessos` (com falso positivo, rota sem query). `observacoes_lpr`/`contar_observacoes_lpr` com `origem=HIKVISION_LPR` → `from`/`to`/`placa`/`local` sem `acessos`, ou rota sem query se a tela não reproduz |
| `/porteiro/video-monitoramento/eventos` | `from` + `to` (até 31 dias); `dias` (1\|7\|30, ignorado com `from`+`to`); `camera` (id de câmera); `tipo` (analítico, `facedetection`, `lpr`\|`radar`\|`intelligence`\|`heimdall_lpr`); `placa`; `vel_min`, `vel_max` (inteiros, `vel_min <= vel_max`); `falso_alarme=1` | `observacoes_lpr` (janela, `camera_id`, origem → `tipo`, `apenas_cadastrados` → `tipo=intelligence`, placa, velocidade) e `eventos_camera` (lista: janela, `camera_id`, `tipo`, `status_triagem=FALSE_ALARM`; resumo: `dias` e `camera`). (rodada 4) `historico_placa` com acesso 0 e câmeras só Intelligence/Heimdall, sem `local_id` e janela até 31 dias → `from`/`to`/`placa` (modo `ultima`: `from` = última leitura); com leitores Hikvision misturados ou com `local_id` → rota sem query. `observacoes_lpr` sem `origem` cujo resultado tem leitura Hikvision → rota sem query (esta tela não mostra os leitores) |
| `/porteiro/alarmes` | `alarme` (uuid); `visao` (`ativos`\|`historico`); `severidade` (só na aba Ativos) | a tela só mostra a fila do operador: filtros só quando a consulta foi `minha_fila=true` (status → `visao`, `alarme` com exatamente um item); senão, e nos modos `metricas` e `procedimento` (rodada 4), `/porteiro/alarmes` sem query |
| `/porteiro/incidentes` | `incident` (id); `status`; `minhas=1` | `ocorrencias` `lista` (`incident` quando o total é 1); modo `metricas` sem query |
| `/porteiro/livro-de-turnos` | `aba` (`livro`\|`pendencias`\|`turnos`); `periodo` (`today`\|`24h`\|`7d`); `tipo` (`MANUAL`\|`AUTO_EVENT`); `categoria` | `resumo_turno`: `aba=livro`, `periodo` quando a janela termina agora e equivale a hoje, 24 h ou 7 dias, e `categoria`; `tipo` nunca é emitido. (rodada 4) `resumo_turno` `modo='equipe'` → `?aba=turnos` (`linkTurnos()`); `/porteiro/turnos/equipe` nunca é emitido |
| `/porteiro/visitantes` | `aba` (`ativos`\|`pendentes`\|`terceirizados`\|`recorrentes`) | `visitas_abertas` (rodada 4, só quando a aba reproduz a resposta): `ACTIVE` sem `tipo`, datas nem `termo` → `ativos`; `PENDING` sem `tipo`, datas nem `termo` → `pendentes` (a aba lista as duas pendências, `PENDING_APPROVAL` e `PENDING`); `TODOS` + `SERVICE_PROVIDER` sem datas nem `termo` → `terceirizados`; o resto (datas, `termo`, `TODOS` de visitantes, `ACTIVE` + `SERVICE_PROVIDER`) → rota sem query. `recorrentes` nunca é emitido. Fase 2b opcional: aba `convites` com `status`, `tipo`, `from`, `to`, `data`, `convite` |
| `/porteiro/estacionamento` | `estadias` (`abertas`\|`encerradas`; nunca placa); (rodada 4) `zona` (id) | (rodada 4) `estacionamento`: `lotacao` → rota sem query; `veiculos` sem placa e sem zona, sem ocupante de unidade no resultado inteiro → `?estadias=abertas`; zona que casou exatamente uma zona → `?estadias=abertas&zona=<id>`; zona com duas ou mais, placa ou ocupantes de unidade → rota sem query |
| `/porteiro/dashboard` | (rodada 4) `vagas=1`; `unidade` (id, só junto de `vagas=1`; sozinha é ignorada) | `estacionamento` `unidades` → `?vagas=1`, mais `unidade=<id>` quando exatamente uma unidade casou. `vagas=1` é navegação (abre o painel de vagas), não filtro |
| `/porteiro/eventos` | (rodada 4) `de` + `ate` (data local `YYYY-MM-DD`, juntos, até 31 dias); `situacao` (`validos`\|`todos`); `evento` (id) | `agenda` quando `tipo=eventos` ou só a seção de eventos tem itens: `de`/`ate` se a janela cobre dias inteiros, `situacao`, `evento` com exatamente um evento; as duas seções com itens → rota da seção de maior total, sem query. Ex.: `/porteiro/eventos?de=2026-11-26&ate=2026-11-26&situacao=validos&evento=2` |
| `/porteiro/areas-comuns` | (rodada 4) `aba=reservas`; `de` + `ate` (data local); `area` (id); `situacao` (`validos`\|`pendentes`\|`todos`) | `agenda` quando `tipo=reservas`, só a seção de reservas tem itens ou as duas consultadas estão vazias: `aba=reservas`, datas, `situacao` e `area` quando `termo` casou exatamente uma área (`termo` só de título → sem query). Ex.: `/porteiro/areas-comuns?aba=reservas&de=2026-11-28&ate=2026-11-28&area=1&situacao=validos` |
| `/porteiro/entregas` | (rodada 4) `entrega` (id); `status` (`ARRIVED`\|`OPERATOR_DELIVERED`\|`RESIDENT_CONFIRMED`\|`CONTESTED`); `unidade` (id de apartamento); `from` + `to` (até 92 dias) | `encomendas`: exatamente 1 item → `?entrega=<id>`; `aguardando`/`contestada` sem `termo` → `status=ARRIVED`/`CONTESTED` (+ `unidade`, + `from`/`to` explícitos); `situacao` omitida com período explícito → `from`/`to` (+ `unidade`); `retirada`, situação omitida com a janela padrão mista ou `termo` com mais de 1 item → rota sem query. `unidade` só quando os rótulos casam um único apartamento do site e o usuário tem `condominiums:view`; senão a query inteira sai. Texto de `termo` nunca vai na URL |
| `/porteiro/dispositivos` | (rodada 4) `aba` (`leitoras`\|`cameras`) | `status_dispositivos`: `leitora` (com `acs-devices:view`) → `aba=leitoras`; `camera` com `acs-devices:view` → `aba=cameras`, sem ela → `/porteiro/video-monitoramento`; `tipo` omitido → `aba=leitoras` (lista com leitoras ou vazia) ou `aba=cameras` (só câmeras); `controladora` → `null` |
| `/porteiro/video-monitoramento` | (rodada 4) nenhuma | `status_dispositivos` de câmeras para quem não tem `acs-devices:view` |
| `/porteiro/comunicados` | (rodada 4) `comunicado` (id; a tela rola até o comunicado e o destaca, se listado) | `comunicados`: exatamente 1 vigente depois do filtro → `?comunicado=<id>`; senão rota sem query |
| `/porteiro/planta` | (rodada 4) `viewport` (id) | `plantas`: `?viewport=<id>` quando todos os itens têm a mesma vista não nula; senão rota sem query (inclusive com total 0) |
| `/porteiro/rastreamento` | (rodada 4) `modo` (`ao_vivo`\|`trajetoria`\|`calor`); `planta` (id); `beacon` (id); `pessoa` (id); `from` + `to` (até 31 dias) | `rastreamento` `posicao` → `?modo=ao_vivo&planta=<id>&beacon=<id>` (sem `planta` se o gateway não está na planta); `trajeto` → `?modo=trajetoria&beacon=<id>&from&to`, ou só `?modo=trajetoria` com mais de um beacon na janela ou beacon com mais de um vínculo nela; `ocupacao` → `?modo=ao_vivo&planta=<id>` quando o `local_id` está em exatamente uma planta, senão rota sem query. `ultima_passagem` de pessoa com `origem=RTLS` e política de `rastreamento` aprovada → `?modo=ao_vivo&pessoa=<id>`. `focus` (dos alarmes) nunca é emitido |
| `/porteiro/rtls` | (rodada 4) `aba=alertas`; `status` (`OPEN`\|`ACKNOWLEDGED`\|`CLOSED`); `from` + `to` (até 31 dias) | `rastreamento` `alertas`: `OPEN` sem período → `?aba=alertas&status=OPEN`; `OPEN` com período → `?aba=alertas` (a tela ignora datas nos abertos); `ACKNOWLEDGED`/`CLOSED` → `?aba=alertas&status=…&from&to`. `emergencia` → `null` (o PWA não tem tela de chamada de emergência) |
| `/porteiro/veiculos` | `q` (só placa normalizada) | `veiculo_por_placa` |
| `/porteiro/pessoas` | `status` (`ACTIVE`\|`INACTIVE`) e nada mais | `consultar_pessoas`: `status` = `situacao` quando não há `termo`, `tipo_pessoa` nem `unidade_id`; com termo, tipo ou unidade, `/porteiro/pessoas` sem query (a tela ainda não filtra por eles pela URL, §4.4 item 8). `termo` **nunca** vai para o link. Ex.: `/porteiro/pessoas?status=ACTIVE` |

(rodada 4) Cada rota nova ganha rótulo em `LINK_LABELS` do PWA
(`AccessOS-pwa/src/features/assistant/assistant-links.ts`): Eventos, Áreas comuns, Entregas,
Vagas (dashboard), Dispositivos, Vídeo monitoramento, Comunicados, Planta baixa, Mapa ao vivo e
Dispositivos RTLS. Sem rótulo, o botão diz "Abrir tela".

### 4.4 Lacunas (trabalho novo no backend)

1. **`contar_passagens.agrupar_por`:** não existe agregação por dia/local/dispositivo/motivo.
   Criar `AccessEventsService.countGrouped(tenant, query, agruparPor, timezone)` sobre
   `accessEventReadScopeSql` (`access-events.service.ts:101`), com o mesmo escopo de `list`.
   Sem `agrupar_por`, basta `meta.summary`.
2. **`veiculo_por_placa` com `AMBIGUOUS`:** `findVehicleByPlate` devolve só `vehicle_id` (nulo
   quando é ambíguo). Criar `ParkingService.findVehiclesByPlate` que devolva as tags (até 10),
   com a mesma normalização e excluindo a lista de bloqueio. `lista_bloqueio` sai de
   `listLprBlacklist(tenant, siteId)` filtrado pela placa.
3. **`requireVehiclePlateView`** é privado em `parking.controller.ts:329-353`. Extrair para
   `parking/parking-plate-access.ts` **(novo)** e usar no controller e no assistente.
4. **`assertPersonSiteScope`** (`person.controller.ts:648`) e `PresenceScopeGuard` também têm
   a regra dentro do controller/guard. O assistente replica a regra na política. O teste de
   paridade cobre só os metadados, então essas duas regras ganham testes próprios.
5. **Fuso por site** não existe (§3.5). **Busca textual** de `visitas_abertas` e dos cadastros de
   `resolver_entidade` (local, unidade, dispositivo, câmera, site) é feita em memória sobre listas
   do site. Aceitável na v1; ruim em sites muito grandes.
6. **`ocorrencias.minhas`:** `tools.json` fala em "participante", mas o controller resolve `mine`
   como `assigned_user_uuid` (`incidents.controller.ts:390-393`). O assistente segue o
   controller, para ficar igual à fila "Meus" do PWA.
7. **Filtros na tela:** todas as telas de §4.3.1 leem a URL (parsers comuns em
   `AccessOS-pwa/src/lib/assistant-deep-link.ts`, reaplicados a cada navegação pelo hook
   `useAssistantDeepLink`). Diferenças
   que ficam: a tela filtra por minuto no fuso local (início arredondado para baixo, fim para
   cima); o histórico só iguala o total do assistente com `acessos=1`; em eventos de câmera,
   `dias` é por dia de calendário local (para janela móvel, `from` + `to`).
8. **`consultar_pessoas`:** `PersonPageFilter` (`person/person-page.sql.ts`) ganha três filtros
   opcionais que o controller não usa (a tela não muda): `nameOnly` (só o nome, com
   `foldPortuguese` de `person-search.sql.ts`), `personTypeIds` (EXISTS em
   `person_type_assignments` ativas, ou o legado `persons.person_type_id`) e `apartmentId`
   (EXISTS em `person_module_links` com `module_key='structureLink'`,
   `target_type='condominium_apartment'`). Por isso o link de pessoas leva só `status`: para a
   tela reproduzir o total do assistente com tipo ou unidade, `person/list/page` precisa primeiro
   aceitar `personTypeIds`/`apartmentId` como query, e o parser de pessoas do PWA (hoje só
   `status`) e `CHAVES_DO_LINK` do backend ganham `tipo` (id) e `unidade` (id) juntos.

## 5. Erros

### 5.1 Dentro do `resultado` (backend → agente)

Formato `$defs/erro`: `{"ferramenta": "<nome>", "erro": {"codigo": "...", "mensagem": "..."}}`.
As mensagens usam **os mesmos textos do treino** (`training/dataset/generate.py:1923-1943`),
com `{modulo}` vindo das tabelas `MODULO_DE`/`MODULO_NOME` do mesmo arquivo:

| Código | Quando | Mensagem |
| --- | --- | --- |
| `SEM_PERMISSAO` | passo 7 de §4.1, site fora do escopo, `ForbiddenException` | "Você não tem permissão para consultar {MODULO_DE} neste site." |
| `MODULO_DESABILITADO` | passo 6 | "O módulo {MODULO_NOME} não está habilitado neste site." |
| `PARAMETRO_INVALIDO` | passo 4 ou 8, `BadRequestException` | frase curta e específica, ex.: "O início do período é posterior ao fim." |
| `ENTIDADE_NAO_ENCONTRADA` | `NotFoundException`, site de `site_id` inexistente | "Não encontrei o cadastro informado neste site." |
| `PERIODO_MUITO_LONGO` | janela > 92 dias | "O período máximo de consulta é de 92 dias. Reduza o intervalo." |
| `TEMPO_ESGOTADO` | > 15 s | "A consulta demorou demais e foi interrompida." |
| `INDISPONIVEL` | qualquer outra falha, inclusive saída fora do schema | "O serviço de {MODULO_NOME} está indisponível no momento." |

A mensagem nunca traz detalhes internos (SQL, stack, ids de outros tenants).

### 5.2 Para o PWA (`AssistantRecusa` e `assistant:erro`)

| `codigo` | `detalhe` | Situação | Texto sugerido no PWA |
| --- | --- | --- | --- |
| `ASSISTENTE_INDISPONIVEL` | — | sem agente, agente sem `hello` ou sem heartbeat, ack da pergunta ausente, agente substituído, `MODELO_INDISPONIVEL` | "O assistente está indisponível no momento." |
| `MODULO_DESABILITADO` | — | `ASSISTANT` inativo no aceite ou durante o pedido | "O assistente não está habilitado para esta organização." |
| `SEM_PERMISSAO` | `conta` \| `site` \| `tenant_bloqueado` | conta interna ou de parceiro, site fora do escopo, tenant suspenso | "Você não pode usar o assistente neste site." |
| `LIMITE` | `usuario` \| `tenant` \| `em_andamento` \| `capacidade` \| `ferramentas` \| `conversa` | §2.2; `ferramentas` = `LIMITE_FERRAMENTAS`/`LIMITE_PASSOS`; `conversa` = `CONTEXTO_LONGO` (o backend zera a conversa) | "Muitas perguntas seguidas. Tente em instantes." / "Comece uma nova conversa." |
| `TEMPO_ESGOTADO` | — | 90 s | "A resposta demorou demais. Tente de novo." |
| `PEDIDO_INVALIDO` | campo | payload fora do contrato | "Não foi possível enviar a pergunta." |
| `CONTEXTO_ALTERADO` | — | sessão, tenant ou permissão mudou durante o pedido (o socket é desconectado) | sem texto: o PWA zera o painel |
| `FALHA` | — | `RESPOSTA_INVALIDA`, `FALHA_INTERNA`, excesso de deltas | "Não consegui responder agora." |

`mensagem` vai sempre preenchida com o texto sugerido, para o PWA não precisar de tabela própria.

### 5.3 Códigos do agente → PWA

`MODELO_INDISPONIVEL` → `ASSISTENTE_INDISPONIVEL`; `LIMITE_FERRAMENTAS` e `LIMITE_PASSOS` →
`LIMITE/ferramentas`; `CONTEXTO_LONGO` → `LIMITE/conversa`; `RESPOSTA_INVALIDA` e
`FALHA_INTERNA` → `FALHA`.

## 6. Liga e desliga por tenant (módulo `ASSISTANT`)

### 6.1 Backend

`src/module/tenant_modules/tenant-modules.constants.ts`, em `TENANT_MODULE_DEFINITIONS`:

```ts
{
  key: 'ASSISTANT',
  label: 'Assistente IA',
  description:
    'Assistente em linguagem natural no PWA que responde perguntas de operadores consultando acessos, veículos, câmeras, ocorrências, alarmes, visitantes e o livro do posto, sempre somente leitura e com as permissões do usuário.',
  category: 'operation',
  functional: true,
  icon: 'Bot',
},
```

- Sem entrada em `MODULE_MANIFEST_OVERRIDES`: escopo de tenant (`site_scoped: false`), sem
  dependências e `product_key: 'PLATFORM_SERVICES'`. Cada ferramenta checa o módulo do dado que
  consulta (§4.2). `Bot` não é usado por nenhum outro módulo, o que respeita o teste de ícone único
  (`tenant-modules.constants.spec.ts`).
- `tenant-modules-catalog-v2.ts`: acrescentar `legacyItem('ASSISTANT')` ao grupo `OPERATIONS`.
  O teste "publishes every V1 entitlement exactly once" (`tenant-modules-catalog-v2.spec.ts:15-22`)
  exige isso.
- O ligar e desligar usa o fluxo existente: `PUT /tenants/admin/:uuid/modules/:moduleKey`
  (`src/module/tenants/tenant.controller.ts:133`), que emite `tenant-modules:updated`
  (`tenant-modules.service.ts:178`).
- Os gateways checam o módulo com `assertTenantHasModules(tenant, ['ASSISTANT'])` na conexão
  de `/assistant-user`, em cada `assistant:ask` e antes de cada ferramenta (§4.1.3).
- Regenerar o catálogo do painel:
  `npx ts-node --transpile-only scripts/export-tenant-module-catalog.ts > ../AccessOS-frontend/src/lib/generated/tenant-module-catalog.json`.

### 6.2 Painel de gestão (AccessOS-frontend)

A lista do painel vem do backend. Os tipos e mapas locais precisam da chave nova:
- `src/lib/admin-access.ts:89-117`: `| "ASSISTANT"` em `TenantModuleKey`;
- `src/lib/generated/tenant-module-catalog.json`: regenerado (§6.1);
- `src/app/admin/_components/admin-tenant-details-page.client.tsx`: `Bot` em
  `MODULE_ICON_COMPONENTS` e `ASSISTANT: { brief: "Perguntas em linguagem natural no PWA, só leitura." }`
  em `MODULE_VIEW_METADATA` (um `Record` exaustivo);
- `src/app/organization/sites/[id]/capabilities/load-capabilities-data.ts`: entrada `ASSISTANT` em
  `MODULE_PRESENTATION` (`icon: "Bot"`, `intent: "services"`, `permissionModule: null`, `href`
  para a própria página de capacidades) e em `MODULE_ORDER`; `Bot` no mapa de ícones de
  `site-capabilities.client.tsx`.

### 6.3 PWA

- `src/config/tenantModules.ts`: `ASSISTANT: "ASSISTANT"`.
- O botão flutuante aparece só se
  `hasTenantModule(effectiveModules, TENANT_MODULES.ASSISTANT)` (`OperationalSiteContext`) **e**
  `mode === 'central'` (`contexts/OfflineControllerContext.tsx:34`, padrão de
  `config/moduleAvailability.ts:61-67`) **e** fora do modo de prévia. A montagem fica em
  `layouts/PorteiroLayout.tsx:86`, ao lado de `<FloatingReaderIntercom />`, o que já deixa de fora
  `/videowall` e `/porteiro/terminal-visitantes`.
- `tenant-modules:updated` já atualiza os módulos (`AuthContext.tsx:673`). Quando `ASSISTANT` some
  ou o modo deixa de ser `central`, o painel fecha e o socket é desconectado.
- `src/features/assistant/assistant-socket.ts` **(novo)**: singleton com chave
  `[userId, tenantId]` no molde de `lib/backend-websocket.ts:78-161`; namespace
  `/assistant-user`; `auth` = `buildSocketAuth()` (`:49-52`); `transports: ['websocket']`;
  `withCredentials: true`; `autoConnect: false`. Conecta na primeira abertura do painel.
  É descartado em `SV_HARD_LOGOUT_EVENT` e `CENTRAL_TENANT_CONTEXT_STALE_EVENT`.
- Envio: `socket.timeout(10_000).emitWithAck('assistant:ask', ...)`, depois de `assistant:ready`.
  Deltas, resposta e erro são filtrados pelo `requestId` do ack. Tempo-limite local de 95 s.
- Troca de `scopeKey` (site), tenant ou sessão zera o painel e o `conversaId`. Nada vai para
  `localStorage`.
- `useAssistantScreenContext()` **(novo)** monta `tela`: `pathname` de `useLocation()`, query
  filtrada pela constante `ASSISTANT_QUERY_ALLOWLIST = ['incident','camera','tipo','from','to']`
  (num arquivo só) e `selecionados` só por URL nesta rodada (`/porteiro/pessoas/:id/editar` →
  pessoa, `/porteiro/veiculos/:id/editar` → veículo, `?incident=` → ocorrência,
  `/porteiro/turnos/:shiftUuid/relatorio` → turno, `?camera=` → câmera).
- Resposta renderizada como texto puro (quebras de linha e listas simples, sem HTML). `link_tela`
  vira navegação interna só se começar com `/porteiro/`.

## 7. Auditoria

Um registro por pedido, gravado ao chegar a um estado terminal, por
`OperationalAuditService.record` (`src/module/operational_audit/operational-audit.service.ts:22`):

```ts
{
  action: 'ASSISTANT_QUERY', targetType: 'ASSISTANT_REQUEST', targetIdentifier: auditId,
  tenantUuid, actorUserUuid: owner.id, siteId, surface: 'PWA_ASSISTANT',
  payload: {
    pergunta: string,              // texto como chegou, com CPF e sequências de 11+ dígitos mascaradas
    conversa: { id: conversaId, turno: number, nova: boolean },
    tela: { pathname: string | null },   // segmentos numéricos e uuids trocados por ':id'
    ferramentas: Array<{ nome: string, argumentos: object | null, codigo: 'OK' | CodigoErro,
                         total: number | null, itens: number | null, truncado: boolean | null,
                         latencia_ms: number, efeito_colateral?: string,
                         local?: true,                     // (rodada 4) ferramenta executada no agente (§3.9)
                         secoes?: Record<string, 'OK' | CodigoErro | 'NAO_CONSULTADA'> }>, // (rodada 4) compostas
    ferramentas_oferecidas: number | null,   // (rodada 4) tamanho da lista de §3.10; null = lista inteira
    entrada?: 'voz',               // (voz, §11.5) pergunta ditada; nunca a transcrição
    voz?: { duracao_ms: number, bytes: number, mime: string } | null, // (voz, §11.5) só com entrada
    resposta: { chars: number, fontes: string[], link_tela: string | null,
                link_ajuda?: string | null } | null,
    estado: 'CONCLUIDO' | 'ERRO' | 'TEMPO_ESGOTADO' | 'CANCELADO',
    codigo_erro: string | null,
    latencias: { total_ms: number, primeiro_delta_ms: number | null },
    agente: { versao: string, modelo: string, prompt_sha256: string, ajuda_sha256?: string },
  },
}
```

- **Não** se gravam resultados de ferramenta, texto da resposta, deltas, histórico nem o
  `requestId`: o `auditId` é outro identificador. `argumentos` são os já validados, sem campos
  extras e com até 2 KB.
- A gravação é assíncrona e não bloqueia a resposta. Se falhar, o backend loga o erro sem conteúdo
  e incrementa um contador de falhas.
- Logs de aplicação (`Logger`) do módulo trazem só `auditId`, nomes de ferramenta, códigos e
  tempos. O `LogInterceptor` não se aplica a gateways e não deve ser acrescentado (PLANO §5.2).
- (fala, §12.8) Cada fala no servidor gera um registro irmão `ASSISTANT_SPEECH`, com o mesmo
  `auditId` e só metadados (caracteres, bytes, duração, códigos).
- Retenção e exportação seguem a auditoria operacional existente. A política específica do
  assistente (PLANO §4.5) é pré-requisito para ligar `ASSISTANT_VOICE` em qualquer tenant (§11.1).

## 8. Configuração

Nenhum segredo nem host vai para os repositórios. Os valores ficam no `.env` local de cada
serviço (os `.env.example` recebem as chaves sem valor).

**Backend (`AccessOS-backend/.env`):**

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `ASSISTANT_AGENT_TOKEN` | — (obrigatória para ligar) | token do agente, ≥ 32 bytes aleatórios (`openssl rand -base64 32`) |
| `ASSISTANT_AGENT_TOKEN_PREVIOUS` | vazio | token anterior aceito durante a rotação |
| `ASSISTANT_CACHE_SALT_SECRET` | vazio | segredo do HMAC de `particao_cache`; vazio = `null` |
| `ASSISTANT_DEFAULT_TIMEZONE` | `America/Sao_Paulo` | fuso de todos os sites (§4.4.5) |
| `ASSISTANT_MAX_TOOL_CALLS` | `6` | §2.2 |
| `ASSISTANT_TOOL_TIMEOUT_MS` | `15000` | §2.2 |
| `ASSISTANT_REQUEST_TIMEOUT_MS` | `90000` | §2.2 |
| `ASSISTANT_RATE_USER_PER_MIN` / `_PER_HOUR` | `6` / `60` | §2.2 |
| `ASSISTANT_RATE_TENANT_PER_MIN` | `60` | §2.2 |
| `ASSISTANT_CONVERSATION_TTL_MS` | `1800000` | §2.3 |
| `ASSISTANT_HISTORY_MAX_TURNS` / `_MAX_CHARS` | `3` / `16000` | §2.3 (rodada 4: `_MAX_CHARS` cai para `10000`, para o histórico caber no comprimento treinado; `PLANO_RODADA4.md` §6) |
| `ASSISTANT_WIKI_BASE_URL` | `https://wikia.acessos.cloud` | (rodada 4) base dos links da ajuda, só `https:` e sem caminho (§3.4, §3.9) |
| `ASSISTANT_APPS_DOMINIO` | `acessos.cloud` | (rodada 4) domínio que substitui `{dominio}` nos trechos da Wiki |

**Agente (`AccessOS-Assistant/agent/.env`, fora do git):**

| Variável | Exemplo | Descrição |
| --- | --- | --- |
| `ASSISTANT_BACKEND_URL` | `wss://<host do backend>` | base do Socket.IO; o agente acrescenta `/assistant` |
| `ASSISTANT_AGENT_TOKEN` | — | o mesmo valor do backend |
| `ASSISTANT_TLS_CA_FILE` | vazio | CA extra, se o backend usar certificado interno |
| `VLLM_BASE_URL` | `http://127.0.0.1:8000/v1` | vLLM local, nunca exposto |
| `VLLM_MODEL` | `accessos-lora-v1` | `LORA_NAME` de `deploy/.env.example:133` |
| `ASSISTANT_SHARED_DIR` | `../shared` | de onde carregar `tools.json`, schema e prompt |
| `ASSISTANT_MAX_CONCORRENCIA` | `4` | enviado no `hello` |
| `ASSISTANT_WIKI_BASE_URL` / `ASSISTANT_APPS_DOMINIO` | `https://wikia.acessos.cloud` / `acessos.cloud` | (rodada 4) usados só quando o ack do `hello` não traz `ajuda` |
| `ASSISTANT_MAX_PASSOS` / `ASSISTANT_MAX_TOKENS` / `ASSISTANT_TEMPERATURA` | `6` / `1024` / `0` | §3.7 |
| `STT_HABILITADO` | `0` | (voz) `1` = declara `voz` no `hello` quando o STT responde (§11.1) |
| `STT_SOCKET` | `ASSISTANT_DATA_DIR/run/voz/stt.sock` | (voz) unix socket do STT (§11.4) |
| `STT_TIMEOUT_S` / `STT_MAX_SIMULTANEAS` / `STT_FILA` / `STT_SAUDE_S` | `20` / `1` / `2` / `15` | (voz) §11.3 |
| `STT_MODELO` / `STT_DEVICE` / `STT_COMPUTE_TYPE` / `STT_THREADS` | `large-v3-turbo` / `cpu` / `int8` / `4` | (voz) servidor de STT, §11.4 |

Cliente Socket.IO do agente: `python-socketio[asyncio_client]` 5.x,
`AsyncClient(reconnection=True, reconnection_delay=1, reconnection_delay_max=30)`,
`connect(url, namespaces=['/assistant'], auth={'token': ...}, transports=['websocket'])`,
acks com `await sio.call(evento, dados, namespace='/assistant', timeout=5)`. Depois de cada
reconexão, o agente envia `hello` de novo.

(fala) Variáveis da fala no backend e no agente: §12.9.

**PWA e painel:** nenhuma variável nova. O PWA usa `VITE_WS_URL`/`VITE_API_URL`, como os outros
sockets.

## 9. Teste local

### 9.1 Backend com agente falso (jest)

No molde de `src/module/websocket/websocket.gateway.http.spec.ts`: aplicação Nest numa porta
aleatória, `socket.io-client` (já está em `package.json`) como agente em `/assistant` e como
PWA em `/assistant-user`, `AuthService.checkToken` e `TenantPermissionsService` simulados.
Arquivo `src/module/assistant/assistant.gateway.http.spec.ts` **(novo)**. Casos mínimos:

1. Sem agente: `assistant:ask` → recusa `ASSISTENTE_INDISPONIVEL`; `assistant:status` com `disponivel:false`.
2. Caminho feliz: ask → agente recebe `assistant:pergunta` sem tenant ou usuário além de
   `usuario.nome`/`papel` → `tool:call contar_passagens` → `tool:result` válido no schema → deltas
   → `resposta`. O PWA recebe ack, deltas em ordem e a resposta, e a auditoria é chamada uma vez.
3. `requestId` forjado ou de outro pedido → ack `PEDIDO_DESCONHECIDO`; nenhum serviço chamado.
4. Agente manda `tenantUuid`/`userId`/`site_id` de outro tenant em `tool:call` → ignorados; site de
   outro escopo em `argumentos` → `SEM_PERMISSAO`.
5. Dono desconecta no meio → agente recebe `assistant:cancelar` com `DONO_DESCONECTADO`.
6. `assertCurrent` passa a lançar antes da 2ª ferramenta → `CONTEXTO_ALTERADO`, socket desconectado.
7. 7ª chamada → `LIMITE_FERRAMENTAS`. Ferramenta que passa de 15 s (timers falsos) →
   `TEMPO_ESGOTADO` no resultado. Pedido que passa de 90 s → `assistant:erro TEMPO_ESGOTADO`.
8. `ASSISTANT` desligado → `MODULO_DESABILITADO` no aceite e no meio do pedido.
9. Token errado → desconexão sem derrubar o agente atual. Segundo agente válido → substitui o
   primeiro, cujos pedidos terminam com `ASSISTENTE_INDISPONIVEL`. Hash de contrato divergente
   → `CONTRATO_DIVERGENTE`.
10. Taxa e pedido simultâneo → `LIMITE` com o `detalhe` certo.
11. `link_tela` e `fontes` não emitidos pelo backend são removidos da resposta.

Testes de unidade à parte: hashes do contrato; projeção de cada ferramenta validada com ajv contra
o schema (fixtures do banco de teste, incluindo um evento com CPF para provar que ele não sai);
paridade de políticas (§4.1); orçamento do histórico; máscara da auditoria.

### 9.2 Agente contra um backend de desenvolvimento

1. Backend: `ASSISTANT_AGENT_TOKEN=$(openssl rand -base64 32)` no `.env`; `npm run start:dev`
   (porta `PORT`, 3333 no `.env.example`).
2. Ligar o módulo no tenant de desenvolvimento: painel `/admin` → tenant → módulos →
   "Assistente IA", ou `PUT /tenants/admin/<tenant>/modules/ASSISTANT {"enabled":true,"expected_updated_at":null}`
   com sessão de administrador interno.
3. vLLM: o servidor real por túnel (`ssh -L 8000:127.0.0.1:8000 <servidor GPU>`) ou um vLLM
   falso em `agent/tests/fake_vllm.py` **(novo)**, que devolve `tool_calls` e texto roteirizados
   no formato OpenAI com `stream`.
4. Agente: `ASSISTANT_BACKEND_URL=ws://localhost:3333 ASSISTANT_AGENT_TOKEN=... VLLM_BASE_URL=http://127.0.0.1:8000/v1 python -m agent`.
   O log precisa mostrar o `hello` aceito, e `assistant:status` passa a `disponivel:true`.
5. Pergunta: pelo PWA em modo central (`npm run dev`), ou por
   `agent/tools/perguntar_dev.py` **(novo)**, que conecta em `/assistant-user` com o token de um
   usuário de teste (o mesmo que o PWA guarda em `sv_pwa_access_token`), espera
   `assistant:ready` e emite `assistant:ask`.
6. Sem backend: `agent/tests/fake_backend.py` **(novo)**, servidor `python-socketio` que
   implementa `/assistant` deste documento e responde às ferramentas com
   `eval/mock_backend` (mesmos formatos validados por `eval/mock_backend/esquema.py`). É o teste
   de unidade do agente.

## 10. Fora desta rodada

Flag de voz por site (a resposta falada entrou como voz fase 3, §12), bloco `<contexto_sessao>` e
pós-filtro (PLANO §3), resolução e autorização dos `selecionados`, `AssistantSelectionContext`,
registro compartilhado entre instâncias, fuso por site, mapeamento persona → papel e APK.
Quando o contrato do modelo mudar (PLANO §5.1), os hashes de §1.1 mudam juntos no backend e no
agente.

## 11. Voz (fase 1)

Só **transcrição**: o usuário segura o botão de microfone no PWA, o áudio vai ao backend e dele ao
agente, o agente transcreve com STT local (faster-whisper no CPU) e devolve o texto. O PWA mostra a
transcrição **editável** no campo da pergunta, e ela só é enviada quando o usuário toca em
**Enviar**, pelo `assistant:ask` de sempre (§3.2). A resposta continua em texto.
A resposta falada (TTS) entrou depois, como voz fase 3, em §12.

Nada muda em `shared/` (`tools.json`, `tool_results.schema.json`, `system_prompt.md`) nem nos
hashes do contrato (§1.1), e `assistant:pergunta` (§3.5) mantém o conjunto exato de campos.

### 11.1 Negociação e disponibilidade

- **Recurso `voz`** no array `recursos` do `hello` (§3.4). O agente só o declara com
  `STT_HABILITADO=1` **e** o health do serviço de STT respondendo antes do `hello` (o agente
  confere de novo antes de cada `hello`, inclusive nas reconexões). O backend só devolve `voz` no
  ack quando entende o recurso. Os eventos `assistant:voice:*` entre backend e agente só circulam
  com `voz` nos dois lados; sem isso, o agente descarta `assistant:voice:audio` (log de aviso sem
  conteúdo) e o backend não o envia.
- **STT caído depois do `hello`:** o agente confere o health a cada `STT_SAUDE_S` (15 s) e, com o
  serviço fora, responde `STT_INDISPONIVEL` a todo áudio até ele voltar. O recurso só sai do
  `hello` na próxima conexão (o `hello` não é refeito na mesma conexão).
- **Módulo do tenant `ASSISTANT_VOICE`** **(novo)**, desligado por padrão, depende de `ASSISTANT`
  (`MODULE_MANIFEST_OVERRIDES` com `dependencies: ['ASSISTANT']`). A voz está disponível ao
  usuário quando `ASSISTANT_VOICE` está ativo para o tenant **e** há agente conectado com `voz`
  aceito. Flag por site fica para depois.
- **PWA:** o mesmo `assistant:status` (§3.3) ganha um booleano, sem canal novo:
  `type AssistantStatus = { disponivel: boolean; voz: boolean; motivo?: ... }`. Como `voz`
  depende do tenant do socket, o backend o calcula por socket (o payload continua sem dado de
  tenant, só o booleano) e reemite quando muda o agente ou o estado do modelo. O módulo do tenant
  é lido na conexão e de novo a cada `assistant:voice:start`: se `ASSISTANT_VOICE` mudou com o
  socket aberto, o socket só recebe o `assistant:status` novo no próximo `start` (o que foi
  recusado com `VOZ_DESABILITADA` já vem seguido do status com `voz:false`) ou na reconexão; o
  `/assistant-user` não escuta `tenant-modules:updated`. `voz` é sempre `false` quando
  `disponivel` é `false` (inclusive no status de `MODULO_DESABILITADO`).

### 11.2 PWA ↔ backend (`/assistant-user`, o mesmo socket do assistente)

| Sentido | Evento | Ack |
| --- | --- | --- |
| PWA → backend | `assistant:voice:start` | sim |
| PWA → backend | `assistant:voice:chunk` | não |
| PWA → backend | `assistant:voice:end` | sim |
| PWA → backend | `assistant:voice:cancel` | não |
| backend → PWA | `assistant:voice:transcript` | não |
| backend → PWA | `assistant:voice:error` | não |

```ts
// PWA → backend
type VoiceStart  = { clientRef: string; mime: string };          // clientRef: uuid do cliente
type VoiceStartAck =
  | { ok: true; requestId: string; maxBytes: 1048576; maxDurationMs: 35000; maxChunkBytes: 65536 }
  | { ok: false; codigo: 'VOZ_DESABILITADA' | 'AGENTE_INDISPONIVEL' | 'GRAVACAO_EM_ANDAMENTO'
                       | 'LIMITE_TAXA' | 'MIME_INVALIDO' | 'SEM_PERMISSAO'
                       | 'PEDIDO_INVALIDO' };   // payload malformado (clientRef, campo extra)
type VoiceChunk  = { requestId: string; seq: number; data: ArrayBuffer };   // seq inteiro a partir de 0
type VoiceEnd    = { requestId: string; duracaoMs: number };              // inteiro
type VoiceEndAck = { ok: true }
  | { ok: false; codigo: 'AUDIO_LONGO' | 'AUDIO_VAZIO' | 'AGENTE_INDISPONIVEL'
                       | 'AUDIO_INVALIDO'      // payload do end malformado (a gravação é descartada)
                       | 'CANCELADO' };        // gravação desconhecida, de outro socket ou já encerrada
type VoiceCancel = { requestId: string };
// backend → PWA
type VoiceTranscript = { requestId: string; texto: string };              // trim, até 2000 caracteres
type VoiceError = { requestId: string;
  codigo: 'STT_INDISPONIVEL' | 'STT_TIMEOUT' | 'AUDIO_INVALIDO' | 'AUDIO_GRANDE' | 'AUDIO_LONGO'
        | 'AUDIO_VAZIO' | 'TRANSCRICAO_VAZIA' | 'AGENTE_INDISPONIVEL' | 'CANCELADO' };
```

- **`mime`**, lista branca, comparada sem espaços nem maiúsculas e sem parâmetros além de
  `codecs`: `audio/webm;codecs=opus`, `audio/ogg;codecs=opus`, `audio/mp4`, `audio/webm`,
  `audio/ogg`. Fora dela, `MIME_INVALIDO` no ack do `start`.
- **`start`:** o ack de sucesso traz o `requestId` de voz (espaço próprio: `v-` + 32 hex,
  `^v-[0-9a-f]{32}$`; nunca se confunde com o `requestId` de pergunta). `clientRef` segue
  `^[A-Za-z0-9_-]{8,64}$` (o PWA manda um UUID v4); o mesmo `clientRef` no mesmo socket antes do
  primeiro pedaço devolve o mesmo ack (ack perdido). `PEDIDO_INVALIDO` é extensão do backend para
  payload malformado; o PWA trata código desconhecido como falha genérica. Os pedaços só começam
  **depois** desse ack (o gate de admissão de pacotes do socket, `socket-packet-admission.ts`,
  continua valendo).
- **`chunk`:** o backend confere `seq` estritamente crescente e sem buraco, pedaço com até 64 KB e
  total até 1 MB. Violação descarta tudo e emite `assistant:voice:error` com `AUDIO_INVALIDO`
  (seq) ou `AUDIO_GRANDE` (tamanho).
- **`end`:** `duracaoMs > 35000` → `AUDIO_LONGO`; total de 0 bytes → `AUDIO_VAZIO`. Essas recusas
  (e `AGENTE_INDISPONIVEL`, `AUDIO_INVALIDO`, `CANCELADO`) voltam **só no ack** do `end`, sem
  `assistant:voice:error` à parte. O backend junta os pedaços **só em memória** e envia **um**
  `assistant:voice:audio` ao agente (§11.3).
- **`cancel`:** descarta os buffers; se o áudio já foi ao agente, a transcrição que voltar é
  ignorada. O cancelamento pelo usuário não emite nada; `assistant:voice:error` com `CANCELADO`
  só sai quando a gravação fica 45 s aberta sem `end`.
- **Limites:** uma gravação ativa por socket e por usuário em todas as abas, gravando ou esperando
  a transcrição (`GRAVACAO_EM_ANDAMENTO`); até 8 ativas por tenant e 32 gravando no backend
  inteiro (`LIMITE_TAXA`); pedaços com teto próprio de 60 pacotes/10 s por socket; gravação aberta sem `end`
  por 45 s é descartada; sem transcrição do agente em 25 s, `STT_TIMEOUT`. Desconexão do socket
  do usuário descarta tudo, e a transcrição **nunca** vai para outro socket. Taxa de voz separada
  da de texto, no padrão de `assistant-rate-limiter.ts`: 12 gravações/min por usuário e 120/min
  por tenant (`LIMITE_TAXA`).
- **Envio da pergunta transcrita:** é o `assistant:ask` normal, com um campo opcional a mais,
  `entrada?: { tipo: 'voz'; voiceRequestId: string }`. O backend usa `entrada` **só** para a
  auditoria (§11.5) e **não** o repassa ao agente.

### 11.3 Backend ↔ agente (`/assistant`)

```ts
// backend → agente (sem ack)
type VoiceAudio = { requestId: string; mime: string; data: Buffer };       // binário, 1 B a 1 MiB
// agente → backend (sem ack), uma das duas por requestId
type AgentVoiceTranscript = { requestId: string; texto: string };          // trim, 1..2000 caracteres
type AgentVoiceError = { requestId: string;
  codigo: 'STT_INDISPONIVEL' | 'STT_TIMEOUT' | 'AUDIO_INVALIDO' | 'TRANSCRICAO_VAZIA' };
```

- **Agente:** `assistant:voice:audio` com campos diferentes de `{requestId, mime, data}`, `mime`
  fora da lista, `data` não binário, vazio ou maior que 1 MiB → `assistant:voice:error`
  `AUDIO_INVALIDO`. `requestId` fora de `^[A-Za-z0-9_-]{1,80}$` ou repetido em andamento: descarta
  sem responder. Até `STT_MAX_SIMULTANEAS` (1..2) transcrições ao mesmo tempo e `STT_FILA`
  esperando; fila cheia ou STT fora → `STT_INDISPONIVEL` na hora. Prazo do agente
  (`STT_TIMEOUT_S`, 20 s, fila + transcrição) → `STT_TIMEOUT`. Texto em branco depois do trim →
  `TRANSCRICAO_VAZIA`. Queda da conexão com o backend descarta as transcrições em andamento.
- **Backend:** só aceita `transcript`/`error` de `requestId` de voz que ele abriu e que ainda está
  pendente para **aquele** agente (o socket atual); qualquer outro é descartado e logado só com
  metadados (prefixo do id, evento, tamanho), nunca com o texto. Os códigos do agente chegam ao PWA
  como estão.

### 11.4 STT no agente

- Processo separado: `python -m accessos_agente.voz.servidor` (venv-voz, `agent/requirements-voz.txt`),
  com faster-whisper: `STT_MODELO` (padrão `large-v3-turbo`), `STT_DEVICE` (padrão `cpu`),
  `compute_type` `int8` no CPU (`STT_COMPUTE_TYPE`), `STT_THREADS`, `language="pt"`,
  `vad_filter=True`, `beam_size=1`, sem `initial_prompt` (nunca dado de tenant).
- Só unix socket (nenhuma porta TCP), `STT_SOCKET`, padrão `ASSISTANT_DATA_DIR/run/voz/stt.sock`,
  permissão 0600 (0660 com `STT_SOCKET_GRUPO`, o grupo do agente) num diretório 0700/0750 do
  próprio usuário. O socket só aparece depois que o modelo carregou e aqueceu.
- Protocolo do socket (`accessos_agente/voz/protocolo.py`), uma conexão por pedido: `u32`
  big-endian com o tamanho do cabeçalho JSON, o cabeçalho e, na transcrição, o corpo.
  `{"v":1,"op":"saude"}` → `{"ok":true,"pronto":true,"modelo",...}`;
  `{"v":1,"op":"transcrever","mime","bytes":N}` + N octetos → `{"ok":true,"texto"}` ou
  `{"ok":false,"codigo"}`. O cliente não faz half-close: fecha a conexão só quando desiste
  (prazo do agente, queda do backend, cancelamento). Pedido cuja conexão fechou enquanto esperava
  a vez na fila do STT é descartado sem transcrever e libera a vaga na hora (o health conta em
  `abandonados`); o que já está no motor termina, e a resposta é descartada.
- Decodificação com PyAV a partir de `BytesIO` (nada em disco), demuxer escolhido pelo MIME, só
  opus/vorbis/aac, para PCM 16 kHz mono float32, até 35 s decodificados. Falha de decodificação
  ou áudio longo demais → `AUDIO_INVALIDO`. O corpo e o PCM são zerados no fim.
- O agente fala com o STT por cliente asyncio (`accessos_agente/voz/cliente.py`), sem bloquear o
  laço.
- Deploy: `deploy/nativo/subir_voz.sh` e `parar_voz.sh` (venv próprio em `/srv/dados`, PID, vigia
  com o papel `voz`, CPU por padrão; com `STT_DEVICE=cuda`, só em `STT_GPU_UUID`, nunca na GPU 0).

### 11.5 Privacidade (LGPD)

- O áudio **nunca** é persistido: nada de banco, MinIO, arquivo, `ChatService` ou
  `LogInterceptor`. Os buffers ficam só em memória e são descartados (e, onde a linguagem deixa,
  zerados) no fim. O log de pacotes de socket continua suprimido para os eventos `assistant:voice:*`.
- A transcrição bruta **não** vai para auditoria nem para log, no backend, no agente e no STT. Os
  logs do agente e do STT trazem só o prefixo do `requestId`, bytes, MIME, tempos e códigos.
- Auditoria (§7): o registro `ASSISTANT_QUERY` da pergunta que o usuário **enviar** depois ganha
  só metadados de voz, `entrada: 'voz'` e `voz: { duracao_ms: number, bytes: number, mime: string }`,
  casando o `voiceRequestId` de `assistant:ask.entrada` com os metadados que o backend guardou em
  memória por 5 minutos, de uso único (só do mesmo usuário e sessão; sem casamento, o registro
  fica com `entrada: 'voz'` e `voz: null`). `entrada` malformado recusa a pergunta com
  `PEDIDO_INVALIDO` (detalhe `entrada`). Transcrições canceladas ou não enviadas não geram registro.
- UI: aviso fixo curto perto do botão: "A voz é transcrita no servidor da empresa e não é gravada."

## 12. Fala (voz fase 3)

**Resposta falada** com TTS neural pt-BR no servidor. Depois que `assistant:resposta` chega para
uma pergunta **ditada** (§11.2, `entrada.tipo === 'voz'`), o PWA pede a fala dessa resposta; o
backend manda ao agente o **texto final já validado** (nunca um texto vindo do cliente); o agente
o reescreve com `falavel()` (`agent/accessos_agente/voz/falavel.py`), sintetiza no servidor de fala
local e devolve PCM em pedaços, que o backend repassa só ao socket dono. Sem fala no servidor, o
PWA usa a voz do aparelho (`speechSynthesis`) com as mesmas regras de texto falável
(`src/features/assistant/assistant-speech-text.ts`). Desenho e justificativas:
[PLANO_VOZ_FASE3.md](PLANO_VOZ_FASE3.md) §3, §4 e §9.

Esta seção **congela** o contrato da fala. Invariantes:

- Nada muda em `shared/` (`tools.json`, `tool_results.schema.json`, `system_prompt.md`), então os
  **hashes do contrato (§1.1) não mudam**. `assistant:ask` (§3.2), `assistant:pergunta` (§3.5) e
  `assistant:resposta` (§3.3, §3.6) mantêm o conjunto exato de campos. O LoRA e o prompt não mudam.
- Todos os eventos novos ficam no espaço `assistant:voice:*` (o log de pacotes continua suprimido
  para eles, §11.5) e só circulam com o recurso `fala` aceito nos dois lados (§12.1).
- Áudio e texto só em memória. Nenhum log, em nenhum processo, leva texto da resposta, texto
  falável, transcrição ou áudio (§12.8).
- Cliente antigo continua funcionando em toda combinação (§12.10).

### 12.1 Negociação e disponibilidade

- **Recurso `fala`** no array `recursos` do `hello` (§3.4; com ele são 4 dos 8 possíveis). No
  agente, `RECURSOS = ("ferramentas", "ajuda", "voz", "fala")`. O agente só declara `fala` com
  `FALA_HABILITADO=1` **e** o `saude` (§12.7) do servidor principal **ou** do reserva respondendo
  `ok: true` com `aquecido: true` antes do `hello`; confere de novo antes de cada `hello`, inclusive
  nas reconexões. No backend, `ASSISTANT_RECURSOS = ['ferramentas', 'ajuda', 'voz', 'fala']` e
  `agentHasFala()`; o ack devolve `fala` só quando o backend o entende. `fala` não depende de `voz`
  no `hello` (são recursos independentes), mas na prática só há o que falar quando a pergunta foi
  ditada (§12.2).
- **Sem `fala` nos dois lados**, o backend nunca envia `assistant:voice:synthesize`, e o agente
  descarta um que chegue (log de aviso sem conteúdo, sem resposta).
- **TTS caído depois do `hello`:** como em `voz` (§11.1), o recurso só sai na próxima conexão. O
  agente confere o `saude` dos dois servidores a cada `FALA_SAUDE_S` (15 s) e, com os dois fora,
  responde `speech:error TTS_INDISPONIVEL` a toda síntese. TTS que sobe depois do agente só entra
  no próximo `hello` (`subir_agente.sh --recriar`); a ordem de subida é servidor de fala, depois
  agente.
- **Módulo do tenant:** reutiliza `ASSISTANT_VOICE` (§11.1; desligado por padrão, depende de
  `ASSISTANT`). Não há chave de catálogo nova, nem mudança no painel ou no catálogo.
- **Chave geral do backend `ASSISTANT_FALA_ENABLED`:** **ligada quando ausente ou vazia**. Só os
  valores `false` ou `0` (sem diferença de maiúsculas, espaços nas pontas ignorados) desligam;
  qualquer outro valor liga. (Diferente do PLANO §3.1 e §6.3, onde o padrão era `false`: o compose
  da infra não repassa variáveis `ASSISTANT_*` ao backend, então o padrão precisa ser ligado. A
  fala continua presa ao módulo `ASSISTANT_VOICE` por tenant e ao recurso `fala` do agente.)
- **Lista de tenants `ASSISTANT_FALA_TENANTS`:** uuids separados por vírgula, comparados sem
  espaços e em minúsculas com `owner.activeTenant`. Vazia ou ausente = todos os tenants.
- **`assistant:status`** (§3.3) ganha um booleano por socket, sem canal novo:

  ```ts
  type AssistantStatus = { disponivel: boolean; motivo?: ...; voz: boolean;
                           fala: boolean };   // (fala, §12) sempre false com disponivel false
  // fala = disponivel && agentHasFala() && socketTemModuloVoz(socket)
  //        && falaEnabled && tenantPermitido(owner.activeTenant)
  ```

  O backend sempre envia `fala` (inclusive `fala: false` no status de `MODULO_DESABILITADO`).
  `broadcastStatusIfChanged` passa a comparar `{status, voz, fala}`. O módulo do socket é o mesmo
  sinalizador da voz (`assistantVoz`), lido na conexão e de novo a cada `speak`: se mudou, o socket
  recebe o `assistant:status` novo logo depois da recusa, como em `assistant:voice:start` (§11.1).
  No PWA o campo é opcional (`fala?: boolean`; ausente = `false`).

### 12.2 Identificadores e cache de respostas faláveis

- **`falaId`** = `'f-' + crypto.randomBytes(16).toString('hex')`, regex **`^f-[0-9a-f]{32}$`**,
  gerado só pelo backend. É um espaço próprio, que não se confunde com o `requestId` de pergunta
  (`^[0-9a-f]{32}$`, que vira lápide em `assistant:resposta`, §2.1) nem com o de voz
  (`^v-[0-9a-f]{32}$`, §11.2).
- **Cache de respostas faláveis** (`respostasFalaveis`, só em memória, no backend). Quando
  `handleResposta` entrega uma `assistant:resposta` válida de um pedido com `entrada.tipo === 'voz'`,
  o backend guarda `requestId → { userId, tenantUuid, siteId, auditId, texto, expiraEm }`, onde
  `texto` é o `texto` final validado (1..4.000 caracteres, §3.6), o mesmo entregue ao PWA.
  - **TTL de 60 s** a partir da entrega da resposta.
  - **Uma entrada por usuário:** uma resposta falável nova do mesmo usuário tira a anterior. A
    entrada também sai quando o usuário tem um `assistant:ask` aceito ou faz
    `assistant:conversa:nova`, e quando o contexto do dono muda (§2.3).
  - **Teto global de 64 entradas** (2 × o teto global de gravações, `voiceMaxActive`); acima
    dele sai a mais antiga.
  - **Só o dono:** o `speak` só acha a entrada quando o `userId` e o tenant do socket são os
    mesmos da entrada. Vale qualquer socket desse usuário (uma reconexão troca o `socket.id`).
  - **Falada uma vez:** o `speak` aceito remove a entrada antes de enviar
    `assistant:voice:synthesize`. Um segundo `speak` com o mesmo `requestId` recebe
    `FALA_NAO_ENCONTRADA`, mesmo que a primeira fala tenha falhado. `speak` recusado (taxa,
    ocupado) não consome a entrada.
  - Pergunta digitada não entra no cache: o `speak` dela recebe `FALA_NAO_ENCONTRADA` e o PWA usa a
    voz do aparelho.
  - O texto já está na memória da conversa (§2.3), então o cache não cria exposição nova. Nunca vai
    para log nem auditoria.

### 12.3 PWA ↔ backend (`/assistant-user`)

| Sentido | Evento | Ack |
| --- | --- | --- |
| PWA → backend | `assistant:voice:speak` | sim |
| PWA → backend | `assistant:voice:speak:cancel` | não |
| backend → PWA | `assistant:voice:speech:start` | não |
| backend → PWA | `assistant:voice:speech:chunk` | não |
| backend → PWA | `assistant:voice:speech:end` | não |
| backend → PWA | `assistant:voice:speech:error` | não |

```ts
// PWA → backend
type SpeakPayload = { requestId: string };            // ^[0-9a-f]{32}$: o requestId da pergunta (AssistantAceito)
type SpeakAck =
  | { ok: true; falaId: string; maxDurationMs: 35000 }
  | { ok: false; codigo: 'FALA_INDISPONIVEL' | 'FALA_NAO_ENCONTRADA' | 'FALA_LIMITE'
                       | 'FALA_OCUPADA' | 'SEM_PERMISSAO' | 'PEDIDO_INVALIDO' };
type SpeakCancel = { falaId: string };                // ^f-[0-9a-f]{32}$
// backend → PWA
type SpeechStart = { falaId: string; codec: 'pcm_s16le'; taxaHz: 16000 | 22050 | 24000 | 44100 | 48000; canais: 1 };
type SpeechChunk = { falaId: string; seq: number; data: ArrayBuffer;   // seq inteiro a partir de 0
                     fimSegmento?: true };                             // reservado (§12.5)
type SpeechEnd   = { falaId: string; duracaoMs: number };              // inteiro, round(amostras * 1000 / taxaHz)
type SpeechError = { falaId: string;
  codigo: 'TTS_INDISPONIVEL' | 'TTS_TIMEOUT' | 'TTS_OCUPADO' | 'TEXTO_VAZIO'
        | 'FALA_INVALIDA' | 'AGENTE_DESCONECTADO' | 'FALA_CANCELADA' };
```

- **Parsers do backend estritos**, no padrão de `assistant-voice.payloads.ts`: objeto simples, campo
  extra recusado, tipos exatos. `speak` malformado → ack `PEDIDO_INVALIDO`. `speak:cancel`
  malformado é descartado com log de aviso sem conteúdo.
- **Ordem de checagem do `speak`** (a primeira que falha define o código):
  1. payload (`PEDIDO_INVALIDO`);
  2. `assertSocketCurrent`, pelo gate de pacotes (falha desconecta, como em todo evento, §1.2);
  3. tipo de conta, tenant e tenant bloqueado (`SEM_PERMISSAO`);
  4. disponibilidade: `ASSISTANT` e `ASSISTANT_VOICE` ativos no tenant (lidos de novo agora),
     `ASSISTANT_FALA_ENABLED`, `ASSISTANT_FALA_TENANTS`, assistente `disponivel` e agente atual
     com `fala` aceito (`FALA_INDISPONIVEL`);
  5. cache de §12.2 com o mesmo usuário e tenant (`FALA_NAO_ENCONTRADA`);
  6. taxa (`FALA_LIMITE`, §12.6);
  7. a fala ativa anterior do **mesmo usuário**, em qualquer socket, é cancelada (§12.6, fonte 2);
  8. concorrência por tenant e na instância (`FALA_OCUPADA`, §12.6);
  9. aceite: aloca o `falaId`, guarda o estado
     `{ownerSocketId, owner, agentSocketId, tenantUuid, siteId, auditId, chars, bytes, seqEsperado, taxaHz, timers}`,
     remove a entrada do cache, emite `assistant:voice:synthesize` ao agente e responde o ack
     **na hora**, sem esperar o agente.
- **Ack:** o PWA usa `min(maxDurationMs, 35000)`. Código desconhecido no ack vale como falha
  genérica. Sem ack em **3 s**, o PWA desiste e usa a voz do aparelho para aquela resposta.
- **`speak:cancel`:** só o socket dono cancela; `falaId` desconhecido, encerrado ou de outro
  socket é ignorado em silêncio. O backend descarta o estado, envia
  `assistant:voice:synthesize:cancel` ao agente e **não manda mais nada** ao PWA sobre aquele
  `falaId`. O PWA também ignora eventos que já estavam a caminho com um `falaId` que ele cancelou.
- **Fim da fala:** cada `falaId` aceito termina com exatamente um `speech:end` **ou** um
  `speech:error` ao dono, exceto quando o próprio dono cancelou ou desconectou. Depois disso,
  nada mais chega com aquele `falaId`.
- **Regras do PWA** (normativas, para o comportamento ficar igual em todos os clientes):
  - Só envia `speak` quando `status.fala` é `true`, a resposta veio de pergunta ditada (`porVoz`),
    o interruptor "Responder em voz" está ligado e a página está visível. Sem isso, usa a voz do
    aparelho, como hoje.
  - Espera `speech:start` por até **5 s** depois do ack; sem ele, envia `speak:cancel` e usa a voz
    do aparelho.
  - Confere o `start` (`codec === 'pcm_s16le'`, `taxaHz` na lista, `canais === 1`). Se não passar,
    envia `speak:cancel` e usa a voz do aparelho. Do mesmo jeito: `seq` fora de ordem ou pedaço
    com tamanho ímpar, fora de 2..32.768 bytes ou que não é binário encerra a fala com
    `speak:cancel` (o backend já garante isso; é defesa).
  - **Voz do aparelho só antes do primeiro áudio tocado.** `speech:error` (qualquer código menos
    `FALA_CANCELADA`), prazo esgotado ou `AudioContext` fora de `running` **antes** do primeiro
    áudio levam à voz do aparelho para aquela resposta. **Depois** que o áudio começou, a fala
    para em silêncio, sem repetir do começo e sem aviso de erro. `FALA_CANCELADA` sempre para em
    silêncio.
  - Evento `speech:*` com `falaId` que o PWA não conhece ou já abandonou (por exemplo, ack perdido
    depois do prazo de 3 s) é ignorado; se for `start` ou `chunk`, o PWA envia uma vez
    `speak:cancel` com esse `falaId`, para o servidor parar de sintetizar. Isso é seguro porque o
    backend só entrega eventos de fala ao socket dono.
  - Parsers do PWA toleram campos a mais (como o resto do PWA); `fimSegmento` é ignorado na v1.
  - Gatilhos que param a fala e enviam `speak:cancel` quando há fala do servidor ativa: pergunta
    nova, `pressVoice`, fechar o painel, `resetConversation`, troca de rota,
    `visibilitychange` para `hidden`, `pagehide`, desmontagem e o botão "Parar de falar".

### 12.4 Backend ↔ agente (`/assistant`)

```ts
// backend → agente (sem ack)
type Synthesize       = { falaId: string; texto: string };   // texto: o final validado de assistant:resposta, 1..4000 caracteres
type SynthesizeCancel = { falaId: string };
// agente → backend (sem ack)
type AgentSpeechStart = { falaId: string; codec: 'pcm_s16le'; taxaHz: 16000 | 22050 | 24000 | 44100 | 48000; canais: 1 };
type AgentSpeechChunk = { falaId: string; seq: number; data: Buffer;   // binário, tamanho par, 2..32768 bytes
                          fimSegmento?: true };                        // reservado (§12.5)
type AgentSpeechEnd   = { falaId: string; amostras: number };          // inteiro ≥ 1, amostras * 2 === bytes somados
type AgentSpeechError = { falaId: string;
  codigo: 'TTS_INDISPONIVEL' | 'TTS_TIMEOUT' | 'TTS_OCUPADO' | 'TEXTO_VAZIO' | 'FALA_INVALIDA' };
```

- **`synthesize` no agente (`validar_sintetizar`):** exatamente `{falaId, texto}`, `falaId` na regex
  e `texto` string com 1..4.000 caracteres. `falaId` inválido, ou já em andamento: descarta sem
  responder (log de aviso sem conteúdo). Outro campo inválido com `falaId` válido:
  `speech:error FALA_INVALIDA`. Sem o recurso `fala` negociado: descarta sem responder.
- **`synthesize:cancel` no agente:** cancela a tarefa daquele `falaId`, fecha a conexão com o
  servidor de fala (o que interrompe a geração, §12.7) e **não emite mais nada** com esse
  `falaId`. `falaId` desconhecido é ignorado.
- **Códigos do agente:**

  | `codigo` | Quando |
  | --- | --- |
  | `TEXTO_VAZIO` | `falavel(texto)` devolveu lista vazia, ou o servidor não gerou nenhuma amostra |
  | `TTS_OCUPADO` | fila do agente cheia (`FALA_SIMULTANEAS` + `FALA_FILA`), ou principal sem vaga em `FALA_ESPERA_S` e reserva ocupado ou ausente |
  | `TTS_INDISPONIVEL` | os dois servidores fora do ar ou falhando antes do primeiro byte; ou falha depois que o áudio começou a sair |
  | `TTS_TIMEOUT` | a fala passou de `FALA_TIMEOUT_S` (40 s) no agente |
  | `FALA_INVALIDA` | `synthesize` fora do contrato com `falaId` válido |

- **Backend:** só aceita `speech:*` do socket do agente que recebeu aquele `synthesize`
  (`agentSocketId` guardado), enquanto ele é o agente atual com `fala` aceito, e só para fala
  ainda ativa. Fora disso, o evento é descartado e logado só com metadados (prefixo do id, evento,
  tamanho), no padrão de `pendenteDoAgente` (§11.3). Payload malformado com `falaId` de uma fala
  ativa desse agente encerra a fala com `FALA_INVALIDA` (§12.5). Os códigos de
  `AgentSpeechError` chegam ao PWA como estão.

### 12.5 Fluxo de áudio: formato, transporte, ordem e limites

- **Formato:** PCM linear com sinal de 16 bits little-endian (`pcm_s16le`), mono (`canais: 1`).
  `taxaHz` ∈ {16000, 22050, 24000, 44100, 48000} (o motor principal e o reserva usam 24000). Não há
  cabeçalho WAV nem codec; o PWA converte Int16 → Float32 e o navegador reamostra.
- **Transporte binário:** `data` é binário nativo do Socket.IO (anexo binário), nunca base64 nem
  array de números. O agente emite `bytes` (python-socketio), o backend recebe `Buffer` e o repassa
  como está, e o navegador recebe `ArrayBuffer`. O backend aceita `Buffer`, `ArrayBuffer` ou view
  (`binaryByteLength`) e recusa todo o resto: o JSON de um Buffer (`{"type":"Buffer","data":[...]}`)
  é objeto, não binário.
- **Ordem em cada `falaId`** (o agente emite, o backend confere):
  1. **zero ou um `start`**, sempre antes de qualquer `chunk`;
  2. `chunk` com `seq` = 0, 1, 2… inteiros seguidos, sem buraco nem repetição;
  3. **exatamente um** `end` (só depois de pelo menos um `chunk`) **ou** um `error`, que pode vir
     a qualquer momento, inclusive antes do `start`.
- **Validação no backend:** `start` com campos exatos, `codec === 'pcm_s16le'`, `taxaHz` inteiro
  da lista e `canais === 1`, uma vez só. `chunk` antes do `start`, `seq` diferente do esperado,
  `data` não binário, tamanho ímpar ou fora de 2..32.768 bytes, ou campo extra (além de
  `fimSegmento: true`) é violação. O total acumulado precisa ficar em
  **≤ 35 s × taxaHz × 2 bytes** (16000 → 1.120.000; 22050 → 1.543.500; 24000 → 1.680.000;
  44100 → 3.087.000; 48000 → 3.360.000). `end` exige `amostras` inteiro ≥ 1 com
  `amostras * 2 === bytes` somados; `end` sem `chunk` é violação. Toda violação encerra a fala:
  `speech:error FALA_INVALIDA` ao PWA e `synthesize:cancel` ao agente.
- **Repasse:** passagem direta, sem juntar pedaços nem gravar em disco. Só ao socket dono, por
  `socket.emit` (nunca sala), depois de conferir `client.connected`, no padrão de `emitirAoDono`.
  O PWA recebe o **mesmo `seq`** do agente. `speech:end` ao PWA leva
  `duracaoMs = Math.round(amostras * 1000 / taxaHz)` no lugar de `amostras`. As emissões de uma fala
  saem **na ordem em que chegaram**: se a revalidação da sessão do dono (`assertOwnerCurrent`) for
  assíncrona, ela é encadeada por fala (uma promessa em série), nunca em paralelo. Falha na
  revalidação desconecta o socket dono (§1.2) e cancela a fala no agente.
- **Tamanho dos pedaços (agente):** o primeiro `chunk` sai assim que houver **≥ 0,2 s** de áudio
  (`taxaHz × 0,4` bytes; 9.600 a 24 kHz) ou quando a síntese termina antes disso. Os seguintes têm
  32.768 bytes, e o último pode ser menor (par, ≥ 2). O `start` é emitido **imediatamente antes do
  primeiro `chunk`**, nunca antes de existir áudio: até ali, a troca do servidor principal pelo
  reserva (§12.7) é invisível para o backend e o PWA.
- **Duração máxima: 35 s.** O agente corta a síntese nesse ponto (fecha a conexão com o servidor
  de fala) e termina com `end` normalmente; o texto inteiro continua na tela. O `falavel()` já
  limita a fala a `FALA_MAX_CHARS` (450 caracteres, cerca de 30 s).
- **`fimSegmento?: true`** está reservado para a contingência do iOS (PLANO §4.2: um WAV por frase
  num `<audio>`). Marca o último pedaço de um segmento do `falavel()`. O backend aceita o campo só
  com o valor `true` e o repassa; na v1 o agente não o envia e o PWA o ignora.

### 12.6 Prazos, cancelamento, taxa e concorrência

**Prazos no backend** (contados por fala; ao estourar: `speech:error TTS_TIMEOUT` ao PWA e
`synthesize:cancel` ao agente):

| Prazo | Valor |
| --- | --- |
| do `synthesize` ao `start` | ≤ 8 s |
| entre eventos seguidos da fala (`start` → `chunk` 0, `chunk` → `chunk`, último `chunk` → `end`) | ≤ 6 s |
| do `synthesize` ao `end` | ≤ 45 s |

No agente, `FALA_TIMEOUT_S` = 40 s (menor que os 45 s do backend). No PWA: 3 s para o ack e 5 s
para o `start` (§12.3).

**Fontes de cancelamento no backend.** Cada uma remove o estado da fala e para o repasse na hora.

| # | Fonte | Ao PWA dono | Ao agente |
| --- | --- | --- | --- |
| 1 | `speak:cancel` do socket dono | nada | `synthesize:cancel` |
| 2 | `speak` novo do mesmo usuário (qualquer socket) que passou da taxa (§12.3, passo 7) | `FALA_CANCELADA` | `synthesize:cancel` |
| 3 | `assistant:ask` aceito do mesmo usuário | `FALA_CANCELADA` | `synthesize:cancel` |
| 4 | `assistant:conversa:nova` do mesmo usuário | `FALA_CANCELADA` | `synthesize:cancel` |
| 5 | socket dono desconectou (inclusive por contexto alterado, §1.2) | nada | `synthesize:cancel` |
| 6 | agente trocou ou caiu | `AGENTE_DESCONECTADO` | nada (o agente antigo é desconectado, §1.1) |
| 7 | prazo estourado | `TTS_TIMEOUT` | `synthesize:cancel` |
| 8 | violação do fluxo (§12.5) | `FALA_INVALIDA` | `synthesize:cancel` |
| 9 | `speech:error` do agente | o código do agente | nada |
| 10 | módulo encerrando (`onModuleDestroy`) | nada | nada |

**No agente:** `synthesize:cancel` e a queda da conexão com o backend cancelam as falas (a queda,
todas; as tarefas ficam em `self._falas[falaId]` e são canceladas como em `_cancelar_voz`) e
fecham as conexões com o servidor de fala. Fala cancelada não emite nada.

**Taxa e concorrência** (contadas no aceite; `speak` recusado não conta):

| Limite | Valor (env) | Ao estourar |
| --- | --- | --- |
| Falas por usuário | 20/min (`ASSISTANT_FALA_RATE_USER_PER_MIN`) | `FALA_LIMITE` |
| Falas por tenant | 120/min (`ASSISTANT_FALA_RATE_TENANT_PER_MIN`) | `FALA_LIMITE` |
| Falas ativas por usuário | 1 (a nova cancela a anterior, fonte 2) | — |
| Falas ativas por tenant | 8 | `FALA_OCUPADA` |
| Falas ativas na instância | 32 | `FALA_OCUPADA` |
| Respostas faláveis guardadas | 1 por usuário, 64 na instância (§12.2) | sai a mais antiga |
| Pacotes no `/assistant-user` | `speak` e `speak:cancel` entram no teto geral de 20 por 10 s (`ASSISTANT_USER_PACKET_BUDGET`), não no teto de pedaços da voz | socket desconectado (§1.2) |

A janela é deslizante, no padrão de `AssistantVoiceRateLimiter` (uma classe irmã, com limites
próprios). No agente: até `FALA_SIMULTANEAS` (1) sínteses no servidor principal e `FALA_FILA` (2)
esperando; acima disso, `TTS_OCUPADO` na hora.

### 12.7 Agente e servidor de fala (unix socket)

**Escolha do servidor, por fala** (`_ao_sintetizar`):

1. `segmentos = falavel(texto, FALA_MAX_CHARS)`; lista vazia → `TEXTO_VAZIO`.
2. Espera a vaga do principal (`FALA_SOCKET`) por até `FALA_ESPERA_S` (1,5 s). Sem vaga, vai
   direto ao reserva (`FALA_SOCKET_RESERVA`).
3. Do servidor escolhido, o agente espera o cabeçalho e o primeiro quadro `pcm` por até **3 s**.
   Falha, recusa (`TTS_OCUPADO`, `TTS_INDISPONIVEL`) ou prazo **antes de qualquer `chunk`
   emitido** → tenta o reserva uma vez. Com os dois falhando: `TTS_OCUPADO` se algum recusou por
   ocupação, senão `TTS_INDISPONIVEL`. (1,5 s + 3 s + 3 s cabe nos 8 s do backend até o `start`.)
4. Falha **depois** do primeiro `chunk` emitido: `speech:error TTS_INDISPONIVEL`, sem nova
   tentativa (não pode haver fala repetida).
5. `fim` do servidor: o agente confere `amostras` contra os bytes recebidos (diferença conta como
   falha), envia o resto como `chunk` e emite `end` com as amostras que **enviou** (menos que as do
   servidor quando houve corte em 35 s).

**Servidor `python -m accessos_agente.voz.servidor_fala`** (copiado de `voz/servidor.py`):

- Só unix socket, nenhuma porta TCP. `FALA_SOCKET`, padrão `ASSISTANT_DATA_DIR/run/voz/fala.sock`,
  e `FALA_SOCKET_RESERVA`, padrão `ASSISTANT_DATA_DIR/run/voz/fala-reserva.sock`. Permissão 0600
  (0660 com `FALA_SOCKET_GRUPO`, o grupo do agente) num diretório 0700/0750 do próprio usuário. O
  socket só aparece depois que o modelo carregou e aqueceu (a frase fixa de aquecimento também
  captura os grafos CUDA).
- **Enquadramento**, o mesmo de `voz/protocolo.py` (§11.4), uma conexão por pedido: `u32`
  big-endian com o tamanho do cabeçalho JSON (UTF-8), o cabeçalho e, só nos quadros `pcm`, o corpo
  binário. Todo cabeçalho, nos dois sentidos, tem 1..4.096 bytes; fora disso, ou JSON que não é
  objeto, é erro de quadro e a conexão fecha.
- **`saude`:** `{"v":1,"op":"saude"}` → `{"ok":true,"aquecido":true,"motor":"<nome>","taxa_hz":24000,"device":"cuda"|"cpu",...}`.
  Os campos `ok`, `aquecido`, `motor` (`^[a-z0-9_]{1,32}$`, só para log e `status.sh`), `taxa_hz`
  (da lista de §12.5) e `device` são obrigatórios; os demais (`versao`, `simultaneas`,
  `em_andamento`, `atendidos`, `abandonados`) são informativos e o agente os ignora. O agente
  considera o servidor no ar com `ok` e `aquecido` verdadeiros e `taxa_hz` na lista.
- **`sintetizar`:** pedido com exatamente
  `{"v":1,"op":"sintetizar","segmentos":[...],"idioma":"pt-BR"}`, `segmentos` com 1..16 strings de
  1..400 caracteres não brancos, `idioma` só `"pt-BR"`. Resposta, em ordem:

  ```
  {"ok":true,"codec":"pcm_s16le","taxa_hz":24000}       cabeçalho, uma vez
  {"pcm":N} + N octetos                                 repetido; N par, 2..32768
  {"fim":true,"amostras":M}                             M = soma dos N / 2
  ```

  No lugar de qualquer um desses quadros pode vir `{"ok":false,"codigo":...}`, e o servidor fecha.
  Códigos do servidor: `PEDIDO_INVALIDO` (o agente trata como `TTS_INDISPONIVEL`), `TTS_OCUPADO`
  (já há `simultaneas` sínteses; o servidor não tem fila, a fila é do agente),
  `TTS_INDISPONIVEL` (falha do motor) e `TEXTO_VAZIO` (nenhuma amostra gerada). Quadro com campos
  diferentes desses é erro de quadro.
- **Cancelamento:** o cliente não faz half-close; ele fecha a conexão só quando desiste (cancelamento,
  prazo, corte em 35 s, queda do backend). A geração roda numa thread com `threading.Event`, e a
  cada pedaço do motor o servidor confere se a outra ponta fechou (EOF ou `writer.is_closing()`)
  e aborta **no meio da frase**, liberando a GPU em cerca de um pedaço.
- `ler_quadro_pcm` entra em `protocolo.py` com a mesma disciplina de `ler_corpo`: `bytearray`
  zerado depois do uso. O agente emite cada `chunk` como `bytes` e zera o buffer de trabalho.

### 12.8 Privacidade, auditoria e logs

- **Nada é persistido:** o áudio sintetizado existe só em memória (servidor de fala, agente,
  repasse do backend, navegador). Nada de banco, MinIO, arquivo, `ChatService` ou
  `LogInterceptor`. O texto só passa pelo unix socket e pelos websockets.
- **Logs** (backend, agente e servidor de fala): só o prefixo do `falaId` (`f-` + 8 hex), o do
  `requestId` quando já é usado (8 caracteres), tamanhos em bytes, contagem de caracteres e de
  segmentos, taxa, ms, nome do motor e códigos. **Nunca** texto da resposta, texto falável,
  segmentos, transcrição ou áudio. No servidor de fala, exceções de biblioteca são logadas só como
  `type(e).__name__` (sem `log.exception`), os loggers `transformers`, `huggingface_hub` e o do
  pacote do motor ficam em `ERROR`, e `TQDM_DISABLE=1`. O teste canário de PLANO §7.2 cobre os
  quatro logs e a auditoria.
- **Auditoria:** a fala gera um registro **separado**, porque o `ASSISTANT_QUERY` da pergunta (§7)
  já foi gravado no estado terminal dela. Um por `speak` aceito, gravado quando a fala termina,
  pelo mesmo `OperationalAuditService.record`, assíncrono e sem bloquear o repasse:

  ```ts
  {
    action: 'ASSISTANT_SPEECH', targetType: 'ASSISTANT_REQUEST',
    targetIdentifier: auditId,          // o mesmo auditId do ASSISTANT_QUERY da pergunta (junta os dois)
    tenantUuid, actorUserUuid: owner.id, siteId, surface: 'PWA_ASSISTANT',
    payload: {
      fala: { chars: number,            // caracteres do texto enviado ao agente (não o texto)
              bytes: number, duracao_ms: number, taxa_hz: number | null,
              primeiro_audio_ms: number | null,   // do aceite ao primeiro chunk repassado
              estado: 'CONCLUIDA' | 'ERRO' | 'CANCELADA',
              codigo: string | null },
    },
  }
  ```

  Sem `requestId`, sem `falaId`, sem texto e sem áudio. (No PLANO §3.3 estes metadados iam
  dentro do registro da pergunta; como esse registro já está gravado quando a fala começa, eles
  ficam num registro irmão ligado pelo `auditId`.)
- **UI:** a fala no servidor só acontece com o interruptor "Responder em voz" ligado pelo operador
  (o mesmo da voz do aparelho, chave `aos_assistant_tts:<userId>`). Documentos, telefones e
  e-mails nunca são falados (`falavel()`, regra 5).

### 12.9 Configuração

**Backend** (as duas primeiras não são repassadas pelo compose da infra hoje; os padrões valem):

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `ASSISTANT_FALA_ENABLED` | ligada (ausente ou vazia) | `false` ou `0` desliga a fala no servidor para todos (§12.1) |
| `ASSISTANT_FALA_TENANTS` | vazia = todos | uuids de tenant separados por vírgula |
| `ASSISTANT_FALA_RATE_USER_PER_MIN` / `_TENANT_PER_MIN` | `20` / `120` | §12.6 |

**Agente** (`agent/.env`):

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `FALA_HABILITADO` | `0` | `1` = declara `fala` no `hello` quando um dos servidores responde ao `saude` (§12.1) |
| `FALA_SOCKET` / `FALA_SOCKET_RESERVA` | `ASSISTANT_DATA_DIR/run/voz/fala.sock` / `.../fala-reserva.sock` | servidor principal e reserva (§12.7) |
| `FALA_TIMEOUT_S` / `FALA_SIMULTANEAS` / `FALA_FILA` / `FALA_ESPERA_S` / `FALA_SAUDE_S` | `40` / `1` / `2` / `1.5` / `15` | §12.6 e §12.7 |
| `FALA_MAX_CHARS` | `450` | teto do texto falável (`falavel()`) |
| `FALA_LEXICO` | `fala_lexico.json` do pacote | léxico de pronúncia, ajustável sem deploy de código |

O servidor de fala (motor, GPU por UUID, CPUs, fração de VRAM, voz de referência) é configurado em
`deploy/nativo/subir_fala.sh` (PLANO §1.2 e §6.3) e não faz parte do protocolo.

**Desligar, do mais rápido ao mais lento:** o módulo `ASSISTANT_VOICE` do tenant no painel;
`FALA_HABILITADO=0` no agente e `--recriar` (o `hello` sai sem `fala`, e `status.fala` fica `false`
para todos); `ASSISTANT_FALA_ENABLED=false` no backend (exige repassar a variável ao container);
`parar_fala.sh`. Em todos os casos o PWA volta para a voz do aparelho.

### 12.10 Compatibilidade

| Combinação | Resultado |
| --- | --- |
| PWA antigo + backend novo | `parseAssistantStatus` ignora `fala` e o PWA nunca manda `speak`: voz do aparelho com as regras antigas, como hoje. |
| PWA novo + backend antigo | Sem `fala` no status (`fala` ausente = `false`): voz do aparelho com as regras novas. Um `speak` perdido fica sem ack, o PWA desiste em 3 s e usa a voz do aparelho. |
| Backend novo + agente antigo | O `hello` não traz `fala`, então `status.fala = false` e nenhum `synthesize` é enviado. |
| Agente novo + backend antigo | O backend antigo descarta `fala` do ack (recurso desconhecido, §3.4), e o agente nunca recebe `synthesize`. |
| Servidor de fala caído depois do `hello` | `speech:error TTS_INDISPONIVEL` e voz do aparelho para aquela resposta; `status.sh` mostra. |
| Pergunta digitada | Não entra no cache (§12.2): `FALA_NAO_ENCONTRADA` e voz do aparelho. |

As regras de §3.4 continuam valendo: recurso desconhecido não recusa o `hello`, e nenhum lado
manda campo ou evento de um recurso que não está nos dois. Nenhum evento existente ganhou campo
obrigatório; o único campo novo em evento existente é `assistant:status.fala`, que os parsers
antigos ignoram.

### 12.11 Sequência

```
PWA                              backend                                        agente             servidor_fala
 │ assistant:ask {entrada voz} ─► … assistant:resposta (§3.8); cache[R] = texto
 │ ◄── assistant:resposta R
 │ assistant:voice:speak {R} ───► checagens, cache[R] removido, falaId F
 │ ◄── ack {ok, F, 35000}         assistant:voice:synthesize {F, texto} ───────► falavel(texto)
 │                                                                               sintetizar ─────────► cabeçalho, pcm…
 │ ◄── speech:start {F,…}     ◄── assistant:voice:speech:start {F, pcm_s16le, 24000, 1}
 │ ◄── speech:chunk {F,0,…}   ◄── assistant:voice:speech:chunk {F, 0, ≥0,2 s}
 │ ◄── speech:chunk {F,n,…}   ◄── assistant:voice:speech:chunk {F, n, 32 KiB}   ◄── pcm… fim
 │ ◄── speech:end {F, ms}     ◄── assistant:voice:speech:end {F, amostras}
 │                                auditoria ASSISTANT_SPEECH (só metadados)
 │ speak:cancel {F} (a qualquer momento) ─► synthesize:cancel {F} ─────────────► fecha a conexão ─► aborta a geração
```
