# Voice phase 3: server-side pt-BR neural TTS and spoken text without sources

Status: design proposal, dated 2026-12-11. Nothing has been implemented yet.
Inputs used: the TTS research JSON, the voice code map, a re-read of `transporte.py`, `voz/protocolo.py` and `assistant-speech.ts` in `/tmp/claude-0/r5-ds` and `/tmp/claude-0/r4-pwa`, and project memory (deploy conventions and the GPU rules).

---

## 0. Decisions at a glance

| Topic | Decision |
|---|---|
| Primary engine | **Qwen3-TTS-12Hz-0.6B-Base** served by **faster-qwen3-tts** (streaming with CUDA graphs) on **GPU 1**, capped at about 30% of its VRAM. Host threads are pinned to **NUMA1** CPUs. |
| Fallback engine (always running) | **Kyutai Pocket TTS**, `portuguese_24l` or `portuguese`, **CPU only on NUMA1** (4 cores). It is also the portable engine for 20 GB customer GPUs (RTX 4000 Ada). |
| Floor and last resort | The device's `speechSynthesis`, using the **new spoken-text rules**. Piper `pt_BR` (cadu or faber) only as a CPU baseline in the listening test. |
| Voice | One fixed **brand voice** cloned from 10–15 s of a consenting Brazilian speaker with a written contract. The same reference clip goes to Qwen and Pocket, so falling back does not change the voice much. |
| Spoken text | A deterministic `falavel()` in the agent (`agent/accessos_agente/voz/falavel.py`, canonical), plus a TypeScript port in the PWA for the device fallback. Both are checked against one set of golden test cases. **No change to the system prompt, the contract or the LoRA.** |
| Trigger | The **PWA asks** (`assistant:voice:speak {requestId}`) right after `assistant:resposta` arrives for a `porVoz` reply. The backend sends the **already validated final text** to the agent. |
| Wire format | **Raw PCM s16le, mono, 24 kHz** in 32 KiB chunks with `seq`. It is gapless, needs no codec, and has no iOS codec problems. Opus can come later. |
| Negotiation | `recursos += "fala"` (4 of 8 slots). `AssistantStatus.fala: boolean`. |
| Module | **Reuse `ASSISTANT_VOICE`** (already off by default), plus a backend kill switch `ASSISTANT_FALA_ENABLED` and a tenant allowlist. |
| Delivery | **3a** (PWA only, fast): spoken-text rules for the device voice, which fixes "tirar as fontes" right away. **3b** (GPU server): install, samples, listening test. **3c**: protocol, agent, backend and PWA player. |

---

## 1. Model choice and placement

### 1.1 Why these two engines

The hard filters are: commercial license for both code and weights, real Brazilian Portuguese (not European), streaming, and no Docker. Only Qwen3-TTS, Pocket TTS, Chatterbox pt-br, Magpie, Kokoro, Piper and Supertonic pass. Within those:

- **Qwen3-TTS 0.6B Base** is the most natural of the commercial options. It supports voice cloning, which gives a brand voice instead of an English speaker reading Portuguese. faster-qwen3-tts gives real streaming (measured TTFA 156 ms on a 4090, 413 ms on a 4060, 901 ms on a T4). It is Apache-2.0 and MIT. Weaknesses: flat prosody, accent drift if the language is not pinned, and it needs a GPU.
- **Pocket TTS** is CPU-only at about 1 GB RAM and streams natively. A Brazilian developer rated it above Kokoro for pt-BR. It is MIT, with CC-BY-4.0 weights (attribution required). It is the right **degrade path** when GPU 1 is reclaimed or busy, and the right **portable engine** for on-prem customers whose single 20 GB GPU is taken by vLLM.
- Chatterbox pt-br is the GPU alternate if Qwen's accent fails the listening test. It is end of life, has no official streaming, and has a history of skipped words, so it is not the primary.
- Kokoro and Piper are fast but sound robotic. Piper's runtime is GPL-3. Piper stays only as a test baseline and an emergency floor.
- OmniVoice had the best pt-BR field report but is **excluded**: its weights are CC-BY-NC. The same applies to XTTS, F5, Voxtral and Fish S2-Pro.

**The final pick is gated by the listening test in §7.** The design is engine-agnostic: the agent talks to a `servidor_fala` over a unix socket, and swapping the engine only changes `FALA_MOTOR`.

### 1.2 Where each engine runs

| Process | Device | CPUs (pinned) | Memory | Why |
|---|---|---|---|---|
| `fala-qwen` (primary) | GPU 1 via `CUDA_VISIBLE_DEVICES=<GPU1-UUID>`, `set_per_process_memory_fraction(0.30)` (about 7 GB cap; expected use 3–6 GB) | NUMA1 `20-23`, `--membind 1` | `memoria_prefixo 8g` | GPU 0 is never touched. GPU 2 is full and GPUs 3+4 are training. GPU 1 is idle. Host threads go on NUMA1, not NUMA0, so they don't compete with FindFace or STT. CPU↔GPU traffic for TTS is small (text in, PCM out, CUDA graphs), so crossing NUMA nodes costs almost nothing. |
| `fala-pocket` (fallback, always warm) | CPU, `CUDA_VISIBLE_DEVICES=""` | NUMA1 `16-19`, `OMP/MKL/torch threads=4` | `memoria_prefixo 3g` | No GPU dependency. It takes overflow when Qwen is busy and everything when GPU 1 is gone. |
| STT (existing) | CPU | NUMA0 `8-11` per production (repo default is `16-31,48-63`) | unchanged | **Before choosing the TTS CPU sets, check which CPUs STT actually uses** (`taskset -cp $(pgrep -f voz.servidor)` and the production `.env`). If production really uses the repo default, move `fala-*` to free cores from `numactl -H`. |

> **Needs your approval:** memory says GPU 1 is the "reserve". This design uses about 6 GB of it permanently, and it is the same NUMA node as GPU 0. The guard in §6.3 refuses GPU 0 by UUID. If you'd rather keep GPU 1 fully free, the design still works with `fala-pocket` as primary; only voice quality is at stake.

### 1.3 Expected latency

These are **estimates**; no source had L4 measurements. The §7.3 benchmark is a go/no-go gate.

| Step | Qwen on GPU 1 | Pocket on 4 NUMA1 cores |
|---|---|---|
| PWA → backend `speak` → agent `synthesize` | 100–250 ms (one Hostinger round trip) | same |
| `falavel()` | < 5 ms | < 5 ms |
| Engine time to first 0.2 s of audio | 0.3–0.5 s | 0.2–0.6 s |
| agent → backend → PWA first chunk | about 100 ms | same |
| PWA prebuffer | 250 ms | 250 ms |
| **Time to first sound after the answer appears** | **about 0.8–1.2 s** | **about 0.7–1.3 s** |
| Real-time factor | about 2x | about 1.5–2.5x (24-layer model: measure, possibly about 1x) |

The gate is: engine TTFA p95 ≤ 1.0 s and RTF ≥ 1.3 while vLLM is serving. If `portuguese_24l` runs at about 1x on CPU, use the 6-layer `portuguese` for the fallback.

### 1.4 Install under `/srv/dados` with uv (on the GPU server, no sudo)

```bash
# On the GPU server (Remote Control session). Variables come from deploy/nativo/ambiente.sh.
source /srv/dados/agente-v4-voz3/deploy/nativo/ambiente.sh      # N_VENVS, etc.
FALA_DIR=/srv/dados/fala                                         # models/, referencia/, amostras/
mkdir -p "$FALA_DIR"/{modelos,referencia,amostras} && chmod 700 "$FALA_DIR"/referencia

# --- Qwen (GPU) ---
uv venv --python 3.11 "$N_VENVS/venv-fala-qwen"
# Use the same CUDA wheel index as the existing vLLM venv (check: $N_VENVS/venv-vllm/bin/python -c 'import torch;print(torch.version.cuda)')
VIRTUAL_ENV="$N_VENVS/venv-fala-qwen" uv pip install --index-url https://download.pytorch.org/whl/cu124 "torch==2.5.1"
VIRTUAL_ENV="$N_VENVS/venv-fala-qwen" uv pip install "faster-qwen3-tts==0.5.4" numpy soundfile
#   (do NOT also install qwen-tts in this venv; faster-qwen3-tts pulls qwen-tts-hf + transformers 5)

# --- Pocket (CPU) ---
uv venv --python 3.11 "$N_VENVS/venv-fala-pocket"
VIRTUAL_ENV="$N_VENVS/venv-fala-pocket" uv pip install "pocket-tts==4.0.1" numpy \
    --extra-index-url https://download.pytorch.org/whl/cpu

# --- Piper (CPU, test baseline only; GPL-3, separate process) ---
uv venv --python 3.11 "$N_VENVS/venv-fala-piper"
VIRTUAL_ENV="$N_VENVS/venv-fala-piper" uv pip install "piper-tts==1.9.0"
```

Pin everything in lock files: `deploy/nativo/requisitos/fala-qwen.in`, `fala-pocket.in` and `fala-piper.in`, built with `gerar_locks.sh`, the same way as `voz.in`.

**Weights** are downloaded on the server (it has internet; this cloud sandbox cannot reach Hugging Face). Pin a revision, write a sha256 manifest, and run offline afterwards.

```bash
export HF_HOME=/srv/dados/cache/hf HF_HUB_DISABLE_TELEMETRY=1
Q="$N_VENVS/venv-fala-qwen/bin/hf"
$Q download Qwen/Qwen3-TTS-12Hz-0.6B-Base --revision <commit-sha> \
   --local-dir "$FALA_DIR/modelos/qwen3-tts-0.6b-base"
#   + any speech-tokenizer/codec repo the model card references (download it the same way)
# Optional for the test only: Qwen/Qwen3-TTS-12Hz-1.7B-Base

# Pocket is GATED: accept the terms with the company HF account; read the token from a 0600 file only for this command
HF_TOKEN="$(cat ~/.config/accessos/hf_token)" "$N_VENVS/venv-fala-pocket/bin/hf" download kyutai/pocket-tts \
   --revision <sha> --local-dir "$FALA_DIR/modelos/pocket-tts"

# Piper baseline voices (CC0 datasets)
"$N_VENVS/venv-fala-piper/bin/hf" download rhasspy/piper-voices \
   --include "pt/pt_BR/cadu/medium/*" "pt/pt_BR/faber/medium/*" --local-dir "$FALA_DIR/modelos/piper"

( cd "$FALA_DIR/modelos" && find . -type f -print0 | sort -z | xargs -0 sha256sum > MANIFESTO.sha256 )
```

At runtime set `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1` and `TQDM_DISABLE=1`. Extend `baixar_modelo.sh` with `fala-qwen | fala-pocket | fala-piper` targets so the steps can be repeated.

---

## 2. Spoken text (`falavel`)

### 2.1 Where it runs

- **Canonical:** `agent/accessos_agente/voz/falavel.py`. It uses only the standard library, including its own pt-BR number-to-words code (about 80 lines, which avoids the LGPL num2words dependency in the agent venv). It runs in the agent process before text goes to the TTS server, so the TTS server only ever sees clean text.
- **Port:** `src/features/assistant/assistant-speech.ts`. Extend `assistantSpeechText` with the same rules so the **device fallback also drops sources**. This is phase 3a and ships first.
- **Parity:** `agent/testes/dados/fala_casos.json` holds at least 80 cases of `{entrada, esperado}`, all with **fictitious data**. The same file is copied to `src/features/assistant/__fixtures__/fala_casos.json`. `pytest` and `vitest` both assert every case. The file does not go in `shared/`, so the contract does not change.
- **Why not the LLM:** the system prompt and LoRA are trained to write `Fonte:` (rule 2). Changing the prompt puts it out of line with the LoRA and requires retraining. A second LLM call to "rewrite for speech" adds 0.5–1.5 s and can garble plates and numbers. Deterministic post-processing is the right tool now (see §2.5 for later).

### 2.2 Removal rules (applied in order)

1. Drop code blocks, images, tables (replaced by "Os detalhes estão na tela."), headings `#`, `>`, horizontal rules, emoji, and `**`/`__`/`~~`/backticks. Markdown links keep their label. **URLs** are dropped.
2. **Sources:**
   - drop every line matching `^\s*(Fontes?|Período)\s*:`;
   - drop inline sentences matching `(?:^|(?<=[.!?]\s))Fontes?:\s[^\n]*$`;
   - drop trailing `— período: …`.
   Before matching, also strip the bullet or numbering from the line (`- Fonte: …`).
3. **Wiki and screen pointers:**
   - drop sentences that contain `(link|botão) da Wiki` together with `abaixo`;
   - drop `veja na tela` / `abrir (a )?tela` / `Abrir tela`;
   - rewrite `O passo a passo está no artigo "X" da Wiki.` as `O passo a passo está no artigo X, da Wiki.`
   - `Menu > Item > Sub` becomes `Menu, depois Item, depois Sub`.
4. **Redundant dates:** `hoje (03/12)` becomes `hoje`, and `ontem (02/12)` becomes `ontem`.
5. **Personal data that is never spoken:**
   - masked or full CPF/CNPJ/RG patterns (`***.123.456-**`, `\d{3}\.\d{3}\.\d{3}-\d{2}`, `\*{4,}\d+`);
   - emails;
   - phone numbers (`\(?\d{2}\)?\s?9?\d{4}-?\d{4}`).
   Each such token is removed. If removing it leaves the sentence with no content, the whole sentence becomes `O documento está na tela.` (at most once).
6. **Kept on purpose:** the rule-7 safety warning ("texto suspeito…"), names, units and places, because the operator asked for them and the same answer is on the screen.

### 2.3 Lists and length

- **Lists:**
  - n ≤ 3 items: read them all, joined with `; ` and `e` before the last.
  - n > 3: `Encontrei N <tipo>.` (if the lead-in sentence didn't already give the count), then the first **3**, then `e mais N−3. A lista completa está na tela.`
  - `- ... mais N dias` becomes `e mais N dias`.
  - An item longer than 90 characters after expansion is cut at its first comma or dash.
  - Typical item reshaping: `14:32 — Fulano, Portaria Social (liberado)` becomes `às catorze e trinta e dois, Fulano, na Portaria Social, liberado`. Em dash and en dash become a comma; a parenthetical status becomes `, status`.
- **Disambiguation lists** (up to 5 options) are read with all 5 names, because the user has to answer by voice.
- **Cap:** **450 characters of spoken text after expansion**, about 28–30 s. Cut at a sentence boundary and append `O restante está na tela.` The PWA's 600-character limit drops to the same 450.
- **Empty result** (for example, the answer was only a source line): `TEXTO_VAZIO`, and nothing is spoken.
- **Closing line:** if rules 1, 3, 5 or the list cap dropped something visible, add **one** `Os detalhes estão na tela.` at the end, unless a similar sentence is already there.

### 2.4 Normalization (pt-BR)

| Input | Spoken | Rule |
|---|---|---|
| `1.250` | mil duzentos e cinquenta | `\d{1,3}(\.\d{3})+` is a thousands separator |
| `3,5` / `12,5%` | três vírgula cinco / doze vírgula cinco por cento | decimal comma |
| `R$ 1.250,50` | mil duzentos e cinquenta reais e cinquenta centavos | money |
| `2 entregas`, `1 ocorrência`, `200 pessoas` | duas entregas, uma ocorrência, duzentas pessoas | **gender agreement**: the next word is checked against a feminine-noun list (entregas, ocorrências, pessoas, visitas, vagas, horas, câmeras, placas, passagens, reservas, portas, unidades, leituras, tentativas, vezes, encomendas, áreas…); otherwise masculine |
| `14:32` / `14h30` | catorze e trinta e dois / catorze e trinta | |
| `14:00` / `01:00` / `21:00` | catorze horas / uma hora / vinte e uma horas | hours are feminine |
| `00:00` / `12:00` | meia-noite / meio-dia | |
| `de 08:00 a 18:00` | das oito às dezoito | contraction |
| `11/12` / `01/12` / `11/12/2026` | onze de dezembro / primeiro de dezembro / … de dois mil e vinte e seis | |
| `ABC1D23` / `ABC-1234` (after `placa` or matching the plate regex `\b[A-Z]{3}-?\d[A-Z0-9]\d{2}\b`) | **á, bê, cê, um, dê, dois, três** | spelled out: letter names (á bê cê dê é éfe gê agá i jota cá éle ême êne ó pê quê érre ésse tê u vê dáblio xis ípsilon zê) and digits one by one, commas for pacing |
| `#123` | número cento e vinte e três | |
| `1º` / `2ª` | primeiro / segunda | |
| `bloco B`, `torre A`, `portão C` | bloco bê… | single capital after a place noun |
| `apto 101` / `unidade 1203` | apartamento cento e um / unidade doze zero três | 4 digits are read as two pairs (validate with users) |
| `km/h`, `min`, `kg`, `nº`, `apto`, `bl.` | quilômetros por hora, minutos, quilos, número, apartamento, bloco | abbreviation map |
| `LPR`, `RTLS`, `QR`, `AccessOS`, `Wiki` | **from `fala_lexico.json`** | a per-engine pronunciation map, tuned after listening (e.g. "leitura de placas", "érre tê éle ésse", "Áccess ó ésse", "uíqui") |

**Sentence splitting for synthesis:** the first segment is at most 120 characters (split at a comma if needed) so the first sound comes early. Later segments are at most 220 characters. The TTS server receives a list of segments.

### 2.4.1 Implementation notes (`falavel.py`, round 1)

Implemented as specified above, with these refinements. The golden file is the spec for the TypeScript port: `agent/testes/dados/fala_casos.json` (116 cases since round 2, fictitious data; `esperado` is the joined spoken string, empty means `TEXTO_VAZIO`).

- **Closing line:** when the only thing dropped was the Wiki button or link (rule 3), the closing is `O link da Wiki está na tela.` (spoken with the lexicon). Tables and code blocks are dropped in place, and the single closing `Os detalhes estão na tela.` goes at the end, so the answer does not start with it.
- **Personal data:** a sentence left empty by a phone or e-mail becomes `O contato está na tela.`; documents become `O documento está na tela.`; each at most once. The label is removed together with the value only in an apposition (`, CPF X,` or `(CPF X)`), after a colon (`CPF: X`), or when label and value are the whole sentence; `O cartão ****4821 foi bloqueado` keeps "O cartão". A list item that was only a document is dropped.
- **Lists:**
  - disambiguation lists (a question before or right after the list) are joined with `ou`;
  - numbered steps and items that are full sentences are read as separate sentences, not joined;
  - the over-90-character cut keeps as many leading fields as fit (at least the time and the first field), counting a spelled plate as 7 characters;
  - `e mais N` uses the total from a trailing `Mostrando X de N` / `São N no total` line, which is then dropped, and the gender of the noun in the lead-in;
  - `Encontrei N itens:` is added only when the list is the first thing in the answer.
- **Cap:** when a long list sentence does not fit, it is cut between items (`; `) instead of being dropped whole.
- **Segments:** a cut never falls inside a spelled plate.
- **Gender:** only a following *common* noun (lowercase) makes the number feminine, so `Catraca 1 Garagem` stays "um". `desde/até/após 13:05` gets the article (`desde as treze e cinco`, `desde a uma hora`), `a partir de 22:00` becomes `a partir das vinte e duas horas`.
- **Screen pointers:** the imperative `abra a tela Visitantes` is an instruction (prompt rule 6) and is kept; only `veja na tela`, `abrir (a) tela` and the `Abrir tela` label are dropped.
- **Lexicon:** `FALA_LEXICO` (or the `lexico=` argument) points to another copy of `fala_lexico.json` per engine; `siglas` are exact and case-sensitive, `abreviacoes` keep the original capital, `unidades` agree in number and gender with the number before them.
- **Invisible characters:** `\ufeff` is dropped at the start, like `\u200b` and `\u2060`. JavaScript treats it as whitespace and Python does not, so dropping it on both sides keeps the PWA port identical.
- **PWA port (phase 3a):** `src/features/assistant/assistant-speech-text.ts` on the PWA release branch. It uses no regex lookbehind, because Safari before iOS 16.4 rejects the whole module. Instead it checks the previous character the way Python's engine does. Python's Unicode `\w`, `\b`, `\d` and whitespace are reproduced explicitly. The PWA test asserts every case in its copy of this file (`__fixtures__/fala_casos.json`) and checks that its lexicon equals `fala_lexico.json`. When a rule changes, change both sides and both copies.

### 2.4.2 Implementation notes, round 2 (adversarial review)

Same rules on both sides (`falavel.py` and the PWA port), with new golden cases for each one:

- **URLs:** a URL that was the complement keeps the sentence: `O manual está em <URL>.` becomes `O manual está no link na tela.`, `Acesse <URL> para ver.` becomes `Acesse o link na tela para ver.`, `pelo/pela/via <URL>` becomes `pelo link na tela`. A stub is still dropped whole: fewer than 3 words left, a trailing `:`, or a sentence that ends in a dangling word (`O endereço é <URL>.`).
- **Personal data:** more formats are never spoken:
  - `(11) 9 8765-4321`, `011 98765-4321`;
  - numbers without an area code: `98765-4321`, `3333-4444`, `0800 123 4567`;
  - `123456789-09`, `12345678/0001-90`, `MG-12.345.678`, `12345678-X`;
  - after a phone label (`telefone`, `celular`, `contato`, `ligue para`, `ligou do`…), any 8 or 9 digits. Only the number is removed, so `O telefone 3312-3398 foi salvo.` keeps "O telefone".

  A preposition left dangling mid-sentence goes too: `ligou do <telefone> às 10:15` becomes `ligou às dez e quinze`. A phone never starts right after "digit + separator" and never ends right before one, so `5542 7783 6026 7455` stays a card number and is not read as `+55 42…`.

  A final safety net treats any run of 8 or more digits in groups (space, dot, hyphen or slash between them) as a document: a full card number, `12345678-9`, a CEP or a long protocol. It skips thousands (`12.345.678 acessos`), year ranges, dates and ISO dates. `2101-2104` and `2025-2026` are ranges, not phones (the first two digits are the same on both sides).
- **Numbers:**
  - `2 milhões de pessoas` is `dois milhões` (only `mil` sits between a number and the noun it agrees with);
  - `2.000.000 pessoas` is `dois milhões de pessoas`;
  - `2.0` and `1.2.3` use `ponto`;
  - `2025-2026` and `101-104` use `a`;
  - `3/5 câmeras` is `três de cinco câmeras` and `24/7` is `vinte e quatro por sete`;
  - `3x` is `três vezes`.
- **Dates and times:**
  - `1/12` and `1/2/2026` are dates (without a year the month must have 2 digits, so `24/7` and `1/3` are not dates), and so is `2026-12-11`;
  - `14h30min` is `catorze e trinta`;
  - `das 10:00-12:00` is `das dez ao meio-dia`, not `das das`;
  - a list item that starts with a time and no dash (`- 21:00 entrega: ...`) gets `às` like `21:00 — ...`.
- **Gender:** the feminine-noun list grew (filha, senha, conta, rua, empresa, criança, ocupada, reservada, contestada and others). It is still a closed list on purpose: guessing from the ending would turn `Moto XRE 300 vermelha` into `trezentas`.
- **Input:** whitespace runs collapse to one space and digits from other scripts become ASCII before any rule. Before this, an 8,000-character run of spaces took 4 to 6 s in Python (quadratic `\s*` patterns); now every adversarial 8,000-character input tested finishes in under 70 ms on both sides. In the port, patterns that start with a digit run test the previous character before trying each position, for the same reason.

### 2.5 Later improvement (optional)

The round-5 dataset (`claude/r5-dataset`) could add a "versão falada" target generated deterministically by `falavel()` and then smoothed by hand-written templates. The model would learn a short conversational variant for `entrada:voz` questions. This changes the prompt and output, so it means a new LoRA and a new `prompt_sha256`. Only consider it after phase 3 has real usage feedback.

---

## 3. Protocol

### 3.1 Negotiation and status

- Agent: `RECURSOS = ("ferramentas","ajuda","voz","fala")`. The hello includes `"fala"` only if the **primary or fallback** TTS health check passed **before the hello**. It works exactly like `voz`: availability is decided at hello time, and a TTS that comes up later starts being used at the next hello (`subir_agente.sh --recriar`). A TTS that dies after the hello returns `speech:error`, and the PWA falls back.
- Backend: `ASSISTANT_RECURSOS += 'fala'`, plus `agentHasFala()`.
- `AssistantStatus` becomes `{disponivel, motivo?, voz, fala}`, where `fala = disponivel && agentHasFala() && socketTemModuloVoz(socket) && config.falaEnabled && tenantAllowed`. `broadcastStatusIfChanged` keys on `{status, voz, fala}`.
- Module: **reuse `ASSISTANT_VOICE`.** It is already the panel toggle "Voz no Assistente IA" and off by default. A separate catalog key would mean panel, frontend and catalog migrations for no gain now. The kill switch `ASSISTANT_FALA_ENABLED` (default `false`) and `ASSISTANT_FALA_TENANTS` (comma list, empty means all) live in the infra `.env`.
- The **contract hashes do not change**, because `shared/` is untouched.

### 3.2 Events

The new id is `falaId = /^f-[0-9a-f]{32}$/`. It cannot reuse `requestId`, which becomes a tombstone at `assistant:resposta`.

| Direction | Event | Payload | Ack |
|---|---|---|---|
| PWA → BE | `assistant:voice:speak` | `{requestId}` | `{ok:true, falaId, maxDurationMs:35000}` or `{ok:false, codigo}` |
| PWA → BE | `assistant:voice:speak:cancel` | `{falaId}` | none |
| BE → agent | `assistant:voice:synthesize` | `{falaId, texto}`: the **validated final `texto`** (≤ 4000) from `handleResposta`, never client-supplied | none |
| BE → agent | `assistant:voice:synthesize:cancel` | `{falaId}` | none |
| agent → BE | `assistant:voice:speech:start` | `{falaId, codec:'pcm_s16le', taxaHz: 16000\|22050\|24000\|44100\|48000, canais:1}` | none |
| agent → BE | `assistant:voice:speech:chunk` | `{falaId, seq (0,1,2…), data: bytes}`, with an even length of 2..32768 bytes | none |
| agent → BE | `assistant:voice:speech:end` | `{falaId, amostras}` | none |
| agent → BE | `assistant:voice:speech:error` | `{falaId, codigo}` | none |
| BE → PWA | `assistant:voice:speech:start` / `:chunk` / `:end` / `:error` | same shapes; chunk `data` arrives as `ArrayBuffer`; `:end` carries `{falaId, duracaoMs}` | none |

**Error codes:**
- `FALA_INDISPONIVEL`: kill switch, module off, or no agent with `fala`.
- `FALA_NAO_ENCONTRADA`: no cached answer for that `requestId` and user.
- `FALA_LIMITE`: rate limit.
- `FALA_OCUPADA`: concurrency limit.
- `TTS_INDISPONIVEL`, `TTS_TIMEOUT`, `TTS_OCUPADO`, `TEXTO_VAZIO`.
- `FALA_INVALIDA`: the agent broke the stream rules.
- `AGENTE_DESCONECTADO`.

Parsers are strict, following the `assistant-voice.payloads.ts` pattern. Every unknown field is refused.

### 3.3 Backend state (`AssistantFalaService`, sibling of `AssistantVoiceService`)

- **Answer cache.** `handleResposta` writes `respostasFalaveis: requestId → {userId, tenantId, texto, expiraEm}` for requests where `entrada.tipo === 'voz'`. TTL is 60 s, with one entry per user (a new one evicts the old) and a global maximum of `voiceMaxActive * 2`. The text already lives in conversation memory (`appendTurno`), so this adds no new exposure. It is RAM only and never logged.
- **On `speak`:**
  1. module, status and kill switch checks;
  2. cache hit, with the same `userId` and `tenantId` as the socket (any socket of that user lease, because reconnects change `socket.id`);
  3. rate limit (copy of `AssistantVoiceRateLimiter`: user 20/min, tenant 120/min);
  4. concurrency (1 per user, where a new `speak` cancels the previous one; 8 per tenant; 32 global);
  5. allocate `falaId` and store `{ownerSocketId, agentSocketId, userId, tenantId, bytes, seqEsperado, taxaHz, timers}`;
  6. remove the cache entry, so each answer is spoken once;
  7. `agent.emit('assistant:voice:synthesize', {falaId, texto})`;
  8. return the ack **immediately**.
- **Relay.**
  - Accept agent events only from the `agentSocketId` stored for that `falaId`, as `pendenteDoAgente` does.
  - Check `start` once, then contiguous `seq` and even lengths ≤ 32 KiB.
  - Running total ≤ `35 s × taxaHz × 2` bytes (1,680,000 at 24 kHz).
  - Forward **only to the owner socket**, through `emitirAoDono` and `assertOwnerCurrent`, as pass-through: no buffering, no disk.
  - `end` must satisfy `amostras*2 === bytes`.
  - Any violation sends `FALA_INVALIDA` to the PWA and a `synthesize:cancel` to the agent.
- **Timers:** `start` within 8 s, gap between chunks ≤ 6 s, total ≤ 45 s. Expiry sends `TTS_TIMEOUT` and a cancel to the agent.
- **Cancellation sources:**
  - `speak:cancel` from the PWA;
  - a new `assistant:ask` or `speak` from the same user;
  - `conversa:nova`;
  - owner socket disconnect;
  - agent change or disconnect (`AGENTE_DESCONECTADO` to the PWA);
  - timeouts.
  Every one of these removes the state and sends `synthesize:cancel` where it applies.
- **Packet limits on `/assistant-user`:** `speak` and `speak:cancel` count against the existing 20 per 10 s budget, which is plenty.
- **Audit:** metadata only, in the existing record for that requestId: `fala:{chars, duracao_ms, bytes, codigo?}`. No text, no audio.
- **Logs:** a falaId prefix (`f-1a2b…`), byte counts, ms and codes, and nothing else.

### 3.4 Agent side (`transporte.py`)

- `_registrar`: add `assistant:voice:synthesize` → `_ao_sintetizar` and `assistant:voice:synthesize:cancel` → `_cancelar_fala`.
- `validar_sintetizar`: exactly `{falaId, texto}`, with `falaId` matching the regex and `texto` a string of 1..4000.
- `_ao_sintetizar` (task tracked in `self._falas[falaId]`, cancelled on disconnect like `_cancelar_voz`):
  1. If `"fala"` is not in `self.recursos`, drop the request with a warning.
  2. `segmentos = falavel(texto)`. If there are none, `speech:error TEXTO_VAZIO`.
  3. Acquire the engine: primary semaphore (`FALA_SIMULTANEAS=1`), waiting at most `FALA_ESPERA_S=1.5` s. Otherwise try the **fallback** socket. Otherwise `TTS_OCUPADO`.
  4. `ClienteFala.sintetizar(segmentos)` is an async iterator of PCM. Emit `speech:start`, then chunks: the **first chunk as soon as ≥ 0.2 s** (9,600 bytes at 24 kHz) is ready, then 32 KiB chunks. Finish with `speech:end`.
  5. If the primary fails **before** any byte was sent, retry once on the fallback. After bytes were sent, send `speech:error`.
- `Config`:
  - `FALA_HABILITADO`, `FALA_SOCKET` (`run/voz/fala.sock`), `FALA_SOCKET_RESERVA` (`run/voz/fala-reserva.sock`);
  - `FALA_TIMEOUT_S=40`, `FALA_SIMULTANEAS=1`, `FALA_FILA=2`, `FALA_SAUDE_S=15`, `FALA_MAX_CHARS=450`;
  - `FALA_LEXICO` (path to `fala_lexico.json`).

### 3.5 TTS server (`voz/servidor_fala.py`, copied from `servidor.py`)

- Unix socket only, mode 0600/0660, no TCP. Ops: `saude` (returns `{ok, motor, taxa_hz, aquecido, device}`) and `sintetizar`.
- **Framing v1 extension:**
  - request header: `{"v":1,"op":"sintetizar","segmentos":[...],"idioma":"pt-BR"}`, at most 4096 bytes, which fits 450 characters;
  - response: header `{"ok":true,"codec":"pcm_s16le","taxa_hz":24000}`, then repeated `{"pcm":N}` + N bytes (N ≤ 32768), then `{"fim":true,"amostras":M}`. On failure, `{"ok":false,"codigo":…}` at any point.
  - Add `ler_quadro_pcm` to `protocolo.py`, following the existing zeroing discipline.
- **Engines** live in `voz/motores/` and share one interface:
  - `qwen.py`: `generate_voice_clone_streaming(..., language="Portuguese", ref_audio, ref_text, chunk_size=8)`, with the reference loaded once at startup;
  - `pocket.py`: streaming generator, voice state built once from the same reference;
  - `piper.py`: per segment.

  Generation runs in a thread with a `threading.Event`. Each chunk checks whether the peer closed (EOF or `writer.is_closing()`) and aborts **mid-utterance**, so cancellation frees the GPU within about one chunk.
- **Startup:** load the model, synthesize a fixed warm-up phrase (this also captures the CUDA graphs), then serve. `saude` reports `aquecido:true` only after the warm-up.
- **Logging:** the server **never logs text or audio**.
  - Library exceptions are logged as `type(e).__name__` only. Tracebacks can contain arguments, so use `log.error("falha %s", type(e).__name__)` and no `log.exception`.
  - Set `transformers`, `huggingface_hub` and `faster_qwen3_tts` loggers to `ERROR`, and `TQDM_DISABLE=1`.
  - stderr goes to the role's rotated log and is covered by the canary test in §7.2.

---

## 4. PWA playback

### 4.1 New pieces

- **`assistant-voice-protocol.ts`:** event names, `parseSpeechStart/Chunk/End/Error`, and the limits (35 s, 32 KiB, allowed sample rates).
- **`assistant-pcm-player.ts`** (`AssistantPcmPlayer`):
  - **one** `AudioContext`, reused for the life of the panel.
  - `unlock()` is called **inside the push-to-talk gesture** in `pressVoice`, next to the existing `primeSpeech()`. It creates or resumes the context and plays one silent 1-frame buffer.
  - `begin(taxaHz)`.
  - `push(ArrayBuffer)`: Int16 → Float32, `ctx.createBuffer(1, n, taxaHz)` (the browser resamples), scheduled at `next = max(next, ctx.currentTime + 0.03)`. Playback starts once **≥ 250 ms** is buffered or `end` arrives. On underrun the clock moves forward instead of piling up.
  - `stop()` stops and disconnects every source.
  - `speaking` is true from the first scheduled buffer until the last `onended`.
  - No MSE (iOS lacks it before 17.1), no `blob:` URL, no codec, so no `decodeAudioData` and no CSP `media-src` concerns.
- **`useAssistantSpeech`** keeps its public shape `{supported, enabled, setEnabled, speaking, speak, stop, prime}`. `speak(reply)` chooses the path:
  1. `status.fala && enabled && !document.hidden`: emit `speak {requestId}` with a 3 s ack timeout. On ok, wait for `speech:start` for up to 5 s.
  2. **Fall back to the device voice** (existing `AssistantSpeechController` with the new 3a rules) if `status.fala` is false, the ack fails or times out, `start` does not arrive in 5 s, `speech:error` arrives **before any audio played**, or the AudioContext isn't `running`.
  3. `speech:error` **after** audio started: stop quietly, with no replay (no duplicate speech) and no error toast.
- **Stop triggers:** the existing ones (new question, `pressVoice`, closing the panel, `resetConversation`, path change, `visibilitychange` to hidden, `pagehide`, unmount, the "Parar de falar" button) now also emit `speak:cancel {falaId}` when a server fala is active.
- **UI:** the "Responder em voz" switch stays, with the same localStorage key `aos_assistant_tts:<userId>`. "Parar de falar" covers both paths. There is no voice picker (one brand voice). A small "ouvir de novo" button can come later.

### 4.2 iOS (Safari, iOS 14.5 or later, since MediaRecorder is already required)

- **Unlock:** the AudioContext is created or resumed inside the `pressVoice` gesture. The auto-sent answer plays later in the same session without a new gesture.
- **Earpiece routing after the mic.** While a mic track is live, iOS uses play-and-record and can route output to the quiet earpiece.
  - Make sure `useAssistantVoice` **stops every MediaStreamTrack as soon as recording ends**; verify this in code.
  - Before playback set `navigator.audioSession.type = 'playback'` (Safari 16.4+, feature-detected), and reset it to `'auto'` after `end` or `stop` and before the next recording.
  - This also lets audio play with the silent switch on, which suits a talking assistant the user explicitly enabled.
- **Contingency** if device tests show Web Audio stays on the earpiece after recording on some iOS versions: on iOS only, play each sentence as a WAV `Blob` on **one reused `<audio>` element unlocked in the gesture**. That needs a sentence-boundary marker in the stream, so leave room for `speech:chunk.fimSegmento?:true` in v1 of the parser (optional field, ignored when absent). The PCM is wrapped in a 44-byte WAV header client-side.

### 4.3 Android

- **Chrome:** the context is resumed in the gesture; no other issues known.
- **Capacitor:** the APK does **not** include the assistant today (`analytics` variant). If the operator shell ships in a WebView:
  - add `RECORD_AUDIO` and `MODIFY_AUDIO_SETTINGS` to the manifest;
  - server TTS fixes the missing `speechSynthesis` in Android System WebView;
  - playback needs no gesture (`setMediaPlaybackRequiresUserGesture(false)` in Capacitor 8.6.2).
  - This is out of scope for phase 3; it is noted so the design doesn't block it.

---

## 5. Engine reference voice and LGPD

- **Brand voice:** 10–15 s, mono WAV at 24–48 kHz, read in a quiet room from this script (it covers numbers and nasal sounds):

  > "Olá! Eu sou a assistente do AccessOS. Hoje, às catorze e trinta, registramos doze acessos na portaria social, duas entregas no bloco B e nenhuma ocorrência. Quer que eu mostre os detalhes na tela?"

  The `ref_text` must match the recording exactly.
- **Consent:** a written contract or term with the speaker covering synthetic use, commercial use, duration, revocation, and that the voice may not be used for impersonation. Voice is personal data under LGPD (art. 5, I/II) and protected by Civil Code art. 20.
- **Storage:** the clip is stored at `/srv/dados/fala/referencia/marca.{wav,txt}` with mode 0600. **It never goes in git** (add it to `.gitignore` and the gitleaks allowlist checks).
- **For the listening test only:** a consenting team member, or a CC-BY Brazilian CML-TTS speaker with attribution. A dataset's copyright license **does not** settle that reader's personality rights, so **never ship a dataset speaker as the product voice**. Never use Pocket's `rafael` preset (license undocumented) or the Chatterbox demo prompts.
- **User data:** user audio is still never persisted. Synthesized audio exists only in RAM (agent, backend relay, browser) and is never written to disk or logged. Text goes over the unix socket and the websocket only.
- **Speaking aloud:** answers are heard in the booth. That is the operator's explicit choice via the switch. Rule 2.2.5 keeps documents, phones and emails out of speech in any case.

---

## 6. Rollout

### 6.1 Phases

| Phase | What | Where | Risk |
|---|---|---|---|
| **3a** (first, small) | PWA: `assistantSpeechText` drops sources, Wiki and screen pointers and documents; lists are capped; numbers, times, dates and plates are expanded; the cap goes to 450; golden fixtures are added. Device voice only. | cloud (code) + GitOps (PWA) | very low: same events, PWA only |
| **3b** | Install the three venvs, download weights, place the reference voice, **generate samples** (§7.1), benchmark (§7.3), listening test, choose the engine. | **GPU server (Remote Control)** | none to production |
| **3c** | Agent `falavel.py`, `servidor_fala.py` + engines, `ClienteFala`, `transporte` hooks; `subir_fala.sh`/`parar_fala.sh`/`status.sh`; backend `AssistantFalaService` + gateway + status + audit; PWA player + fallback. | cloud (code/tests) → GPU server → GitOps | medium; everything sits behind the kill switch |

### 6.2 Branches

- **Backend:** `release/hostinger-assistant-r4-voz2-<AAAAMMDD>`, cut from `release/hostinger-assistant-r4-20261211` (7ec06f9e). The voice and gateway files are identical to `origin/main`, so the changes can later be cherry-picked to `main` cleanly.
- **PWA:** `release/hostinger-assistant-r4-voz3-<AAAAMMDD>`, cut from `release/hostinger-assistant-r4-voz2-20261211` (0ab9891). Phase 3a is the first commit there.
- **Agent:** `claude/voz-fase3`, cut from `claude/project-thread-7l4itl`. It is deployed as a **new worktree `/srv/dados/agente-v4-voz3`**, so `/srv/dados/agente-v4-voz` stays intact for rollback. `falavel.py` and `servidor_fala.py` are later forward-ported to `claude/r5-dataset`.
- **Hostinger:** follows the documented GitOps process. Build release images with `workflow_dispatch` on the self-hosted runners **only after** local validation (the standing rule against Actions runs before validation). Then a pin PR in AccessOS-infra (`environments/hostinger-production/.env`), with release permits as needed. Check the current pins first, because other threads move them. Never run `docker compose` by hand.

### 6.3 Deploy order on the GPU server (Remote Control)

1. **Guard check:** record the UUIDs from `nvidia-smi -L`. `subir_fala.sh` refuses when:
   - `FALA_GPU_UUID` is empty;
   - it equals GPU 0 or `GPU_PROIBIDA_UUID`;
   - it is not on the allowlist (`FALA_GPUS_PERMITIDAS=<GPU1-UUID>`);
   - free memory is under 8 GiB.

   It sets `CUDA_DEVICE_ORDER=PCI_BUS_ID` and `CUDA_VISIBLE_DEVICES=<uuid>` (never an index), runs `gpu_guard_antes`, and registers role `fala` in `vigia_gpu.sh`.
2. `subir_fala.sh reserva` (Pocket, CPU 16–19), then `subir_fala.sh` (Qwen, GPU 1, CPU 20–23). Wait for `saude aquecido:true`. Check socket modes and that no TCP port is open.
3. Start the agent from `agente-v4-voz3` with `FALA_HABILITADO=1`. The old agent keeps serving until the switch (`subir_agente.sh --recriar`). The new hello declares `fala`.
4. Backend release with `ASSISTANT_FALA_ENABLED=false`, then **flip it to `true` with `ASSISTANT_FALA_TENANTS=<Alphaville tenant>`**.
5. PWA release.

### 6.4 Compatibility (every combination is safe)

| Combination | Result |
|---|---|
| Old PWA + new backend | The PWA parser ignores `status.fala` and never sends `speak`. Device voice with the old rules, exactly as today. |
| New PWA + old backend | No `fala` in status, so the device voice is used with the **new rules**. A stray `speak` gets no ack, times out after 3 s, and falls back. |
| New backend + old agent | No `fala` recurso, so `status.fala=false`. |
| New agent + old backend | `fala` is ignored by the old backend (unknown recurso, dropped from the ack), so the agent never streams. |
| TTS down after hello | `speech:error TTS_INDISPONIVEL`, then the device voice for that answer. `status.sh` shows it. |

### 6.5 Rollback, fastest first

1. Set `ASSISTANT_FALA_ENABLED=false` (infra env pin). Every PWA moves to the device voice; nothing else changes.
2. Per tenant: the panel's `ASSISTANT_VOICE` toggle.
3. Agent: `FALA_HABILITADO=0` and `--recriar`, or go back to the `/srv/dados/agente-v4-voz` directory.
4. `parar_fala.sh` frees GPU 1 completely.
5. Pin the previous backend and PWA images (the GitOps last-good path also rolls back automatically if the smoke test fails).

### 6.6 Who does what

- **Cloud session:**
  - all code and tests (agent, backend, PWA);
  - the sample-generation and benchmark scripts;
  - branches, local bundles, and later PRs and infra pin PRs.
  - It cannot reach Hugging Face, acessos.cloud or the GPU.
- **GPU server, which needs Remote Control:**
  - venvs, weight downloads (with the HF token for Pocket);
  - placing the reference voice;
  - running the samples and the benchmark;
  - starting `fala-*`, switching the agent, `status.sh`, checking GPU 0 untouched;
  - API and smoke checks against acessos.cloud (the cloud session can't reach it).

---

## 7. Test plan

### 7.1 Sample generation for the listening test (do this first)

`deploy/nativo/amostras_fala.py` runs once per engine, each in its own venv, then builds a **blind** page. The phrases are **fictitious**.

The script is in the repo (`deploy/nativo/amostras_fala.py`, stdlib plus the engine's own packages). It replaces the round-0 draft that used to be here. It differs from that draft in five ways:

- It uses subcommands instead of flags.
- It creates a **synthetic** reference voice, so no real person's voice is needed.
- Kokoro-82M is added.
- The page and answer key are written in separate places.
- GPU use is refused unless the conditions below hold.

Every phrase goes through `falavel` first. There are 12 fictitious answers (`01`–`12`) and two raw controls, `c1` and `c2`, which skip `falavel` and show what it changes.

**Install (no sudo, one uv venv per engine).** Run `deploy/nativo/instalar_fala.sh [qwen|qwen-design|kokoro|kokoro-gpu|pocket|piper|tudo|--verificar]`. It sources `ambiente.sh` and creates `$N_VENVS/venv-fala-<engine>`:

- GPU engines get CUDA torch, from the same CUDA index as `venv-vllm`.
- Kokoro (`venv-fala-kokoro`, the CPU reserve) and Pocket get **CPU** torch, from `download.pytorch.org/whl/cpu`. `venv-fala-kokoro-gpu` (engine `kokoro_gpu`, the principal) gets **CUDA** torch from the same index as the qwen venv and runs under the same UUID guard as qwen. The Kokoro G2P chain is pinned (misaki 0.9.4, phonemizer-fork 3.3.2, espeakng-loader 0.2.4), because any change there changes the pt-BR pronunciation.
- Piper has no torch.

Each venv is checked: the wrong torch wheel aborts, a `pip freeze` is saved to `$N_LOGS`, and `checar` runs. Package pins follow §1.4 and can be overridden with `FALA_PIN_*`. **They have not been verified against the indexes yet.** Weights are not downloaded by this script (see §1.4).

**Run** each command with the venv's own `python -I`:

```bash
P=deploy/nativo/amostras_fala.py; S=<data disk>/fala-amostras   # outside the repo
python $P frases                                    # ids + spoken text (fixed fictitious phrases only)
python $P checar                                    # installed versions + API signatures; GPUs hidden
# 1) synthetic reference (venv-fala-qwen-design, GPU 1): Qwen3-TTS VoiceDesign 1.7B from a text description
CUDA_VISIBLE_DEVICES=<GPU1-UUID> python $P referencia --voz feminina  --modelo $N_MODELS/qwen3-tts-1.7b-voicedesign --saida $S/ref
CUDA_VISIBLE_DEVICES=<GPU1-UUID> python $P referencia --voz masculina --modelo $N_MODELS/qwen3-tts-1.7b-voicedesign --saida $S/ref
# 2) one engine per run
CUDA_VISIBLE_DEVICES=<GPU1-UUID> taskset -c 20-23 python $P gerar --motor qwen --modelo $N_MODELS/qwen3-tts-0.6b-base \
    --ref $S/ref/sintetica-feminina.wav --ref-texto $S/ref/sintetica-feminina.txt --rotulo qwen-0.6b-feminina --saida $S
taskset -c 16-19 python $P gerar --motor pocket --idiomas portuguese,portuguese_24l --ref $S/ref/sintetica-feminina.wav --threads 4 --saida $S
taskset -c 16-19 python $P gerar --motor kokoro --vozes pf_dora,pm_alex,pm_santa --threads 4 --saida $S
taskset -c 16-17 python $P gerar --motor piper --modelo $N_MODELS/piper/pt_BR-faber-medium.onnx --modelo $N_MODELS/piper/pt_BR-cadu-medium.onnx --saida $S
# 3) blind page
python $P pagina --saida $S          # $S/cego/index.html + $S/cego/<LETTER>/*.wav ; answer key in $S/chave.json
```

Repeat the `qwen` run with the masculine reference (label `qwen-0.6b-masculina`). Optionally, set `FALA_LEXICO` to an engine-specific copy of `fala_lexico.json`.

**GPU rules** (enforced before `torch` is imported):

- For a GPU engine (`qwen`, `referencia`, or `kokoro --dispositivo cuda`), `CUDA_VISIBLE_DEVICES` must be exactly one `GPU-<uuid>`. The run is **refused** if the variable is unset, empty, an index, a list, equal to `GPU_PROIBIDA_UUID`, or outside `FALA_GPUS_PERMITIDAS` when that list is set. Like `gpu_guard.sh`, it is also refused when `nvidia-smi --query-gpu` (NVML, no CUDA context) is missing or fails, when the UUID is not on this host, and when the UUID is the GPU at index 0, even if `GPU_PROIBIDA_UUID` is not in the environment. `NVIDIA_VISIBLE_DEVICES`, `ROCR_VISIBLE_DEVICES`, `HIP_VISIBLE_DEVICES` and `GPU_DEVICE_ORDINAL` are removed from the environment.
- VRAM is capped per process with `--fracao-vram` (default 0.30).
- CPU engines force `CUDA_VISIBLE_DEVICES=""`.
- `HF_HUB_OFFLINE=1`, so weights must already be on disk.

**Output:**

- WAVs go to `$S/<label>/<id>.wav`.
- `metricas.json` holds, per phrase: time to first audio, total time, audio length and real-time factor. It also holds p50/p95, the VRAM peak and the §7.3 gate.
- Nothing prints except ids and numbers, and no answer text from users is ever used.

Share only `cego/` with listeners. The person running the test keeps `chave.json`.

Round 1 has Qwen 0.6B (synthetic female and male references), Pocket `portuguese` / `portuguese_24l`, Kokoro `pf_dora` / `pm_alex` / `pm_santa`, and Piper `faber` / `cadu` as the baseline. Round 2, only if neither neural voice passes: Qwen 1.7B and Chatterbox pt-br, using the same reference.

The samples are synthetic and contain no personal data. Deliver them as an Artifact listening page (audio files uploaded as assets) or as a zip attachment. **2–3 native pt-BR listeners** score each voice from 1 to 5 on naturalness, Brazilian accent and number/plate clarity. The raw controls `c1` and `c2` also show how much `falavel` matters.

**Pass bar:** average ≥ 3.5, no listener hears a Portugal or Spanish accent, and no audible periodic echo (open issue on the 12 Hz models).

### 7.2 Automated tests

- **`falavel` golden cases** (pytest and vitest, same JSON), including:
  - every `Fonte:` variant from `generate.py` (own line, inline, `— período:`, per-section, inside list items);
  - help answers (Wiki pointer removed, `Menu > Item`);
  - lists of 1, 3, 4 and 12 items;
  - disambiguation lists;
  - gender agreement (1/2/200 with feminine nouns);
  - hour words (01:00, 21:00, 00:00, 12:00);
  - dates `01/12`;
  - Mercosul and old-format plates;
  - `R$`, percentages, `#123`, units, the "texto suspeito" warning kept, the 450 cap with `O restante está na tela.`, and `TEXTO_VAZIO`.
- **LGPD fuzz:** 10,000 random CPF, CNPJ, masked, phone and email strings embedded in answers. **None** of their digit runs of 4 or more may appear in the output.
- **Agent:**
  - `backend_falso` gains `synthesize`/`cancel`;
  - a fake TTS server streams PCM;
  - tests cover: `fala` absent from hello when health fails; fallback socket used when the primary is busy or down before the first byte; cancellation closes the unix connection within one chunk; `TEXTO_VAZIO`; disconnect cancels everything.
- **TTS server:**
  - framing: oversize header, odd PCM, client EOF mid-stream aborts generation;
  - `saude` before and after warm-up.
- **Backend (jest):**
  - strict parsers;
  - `speak` for another user's requestId gives `FALA_NAO_ENCONTRADA`;
  - chunks from a non-current agent are dropped;
  - seq gap or odd length gives `FALA_INVALIDA`;
  - byte cap;
  - timers;
  - new `ask` cancels the fala;
  - owner disconnect;
  - relay goes only to the owner socket;
  - status `fala` follows the kill switch, the tenant allowlist and the module;
  - the audit row has metadata only.
- **Canary log test (end to end):**
  - inject the answer text `CANARIO-7Q2` and a plate `ZZZ9Z99`;
  - run the whole fala flow;
  - grep the agent, TTS server, backend and audit logs, which must contain **zero** hits.
- **PWA (vitest + jsdom/fake AudioContext):**
  - the scheduler orders buffers and handles underrun;
  - every fallback branch;
  - every stop trigger sends `speak:cancel`;
  - old-backend behaviour (no ack, then device voice).

### 7.3 Benchmark on the server (go/no-go)

`amostras_fala.py` metrics plus a `bench_fala.py` that runs 20 real-shaped (fictitious) answers through `servidor_fala`:

- at concurrency 1 and 2;
- **while vLLM on GPU 2 is serving** and training runs on GPUs 3+4;
- recording TTFA p50/p95, RTF and VRAM peak on GPU 1;
- checking `nvidia-smi` shows **no new process on GPU 0** and `fala-qwen` VRAM stays under the fraction cap;
- checking STT latency is unchanged (run the existing STT check in parallel).

Gate: TTFA p95 ≤ 1.0 s, RTF ≥ 1.3.

### 7.4 Device matrix (manual, before enabling for Alphaville)

- iPhone, iOS 16.4+ and 17/18: speaker after recording, silent switch, lock or background, "Parar de falar".
- Android Chrome.
- Desktop Chrome, Edge, Firefox and Safari.
- A slow 4G network (Chrome throttling "Fast 4G" and "Slow 4G"), checking for stutter.
- An old PWA tab against the new backend.

---

## 8. Risks

| Risk | Mitigation |
|---|---|
| Qwen pt-BR accent drift (Spanish or Portugal) or flat prosody | Pin `language="Portuguese"` and `ref_text`; Brazilian reference; listening test gate; Pocket or Chatterbox as alternates. |
| GPU 1 reclaimed or out of memory | VRAM fraction cap; the Pocket fallback is always warm; the agent picks it automatically before the first byte. |
| Wrong-GPU launch hitting FindFace | UUID-only `CUDA_VISIBLE_DEVICES`, allowlist, refusal when empty, `gpu_guard_antes`, `vigia`. |
| CPU contention with STT and FindFace | NUMA1 pinning; **verify the real STT CPU set first**; fixed thread counts. |
| Bandwidth (PCM is 384 kbps) on weak mobile links | 250 ms prebuffer, 35 s cap; Opus later (§9 C1). |
| Text normalization changes meaning (`1.250` read as a version, `11/12` as a fraction) | Context rules, golden cases, a lexicon file tunable without a deploy; the screen still shows the exact text. |
| Leaks of text or voice in logs | No text in any log call; library loggers quiet; exception types only; canary test. |
| Licenses | Qwen Apache-2.0 (keep NOTICE). faster-qwen3-tts MIT. **Verify the `qwen-tts-hf` license** before production. Pocket weights CC-BY-4.0, so add attribution in docs or "Sobre"; HF terms accepted with a company account. Piper (GPL-3) only as a separate process; **on-prem installs at customer sites count as distribution**, so keep Piper out of shipped bundles or comply with the GPL (source offer). |
| Voice consent revoked | The contract defines a replacement window; the reference file can be swapped without code changes. |
| End of life or unmaintained upstream (Chatterbox, Supertonic) | Not used in production. |

---

## 9. Adversarial critique of the first draft, and the fixes applied

The first draft followed the research's suggestions: MP3 per sentence, the backend adds `fala:true` to `assistant:pergunta`, engine on NUMA0, PWA-only text cleaning. Problems found and what changed:

| # | Attack | What would break | Fix (already in the design above) |
|---|---|---|---|
| C1 | MP3 per sentence | First audio waits for a **whole sentence** (1–2 s). MP3 encoder padding causes **gaps and clicks** between segments when they are joined with `decodeAudioData`. It also needs libmp3lame, whose presence in the PyAV wheels is unverified. | **Raw PCM s16le streaming**, first chunk at 0.2 s, gapless scheduling, no codec. Cost: 48 KB/s, capped at 35 s (about 1.6 MB). An Opus/WebM option can be added later behind `codec` negotiation if field data shows stutter. |
| C2 | `fala:true` inside `assistant:pergunta` | The agent's `validar_pergunta` refuses unknown fields; the backend can't know the PWA's "Responder em voz" switch without changing the `ask` payload, which an old backend would refuse; and it sends a second copy of the text path. | **PWA-initiated `speak`**: no change to `pergunta`/`ask`, the switch and hidden-page state are known locally, the authoritative validated text comes from the backend. Cost: about 150–250 ms. Later optimization: a per-socket "auto-falar" preference so the backend starts synthesis in `handleResposta`. |
| C3 | Reusing `requestId` | It is a tombstone after `resposta`, so chunks would be dropped or confused with stale events. | A separate `falaId` (`f-…`) and its own state machine and timers. |
| C4 | Agent-only `falavel` | When server TTS is down (the very time the fallback runs), the device voice would still read "Fonte: …". | **Phase 3a ships the TS port first**, with shared golden cases. |
| C5 | Engine host threads on NUMA0 (research suggestion) | NUMA0 holds FindFace's GPU 0 and STT (8–11). | **NUMA1** CPUs for both TTS processes; the cross-NUMA cost for TTS I/O is negligible. Also: the repo defaults put STT on NUMA1, so **check production before picking cores**. |
| C6 | Qwen single stream | Two operators asking at once means the second waits 10–25 s. | `FALA_ESPERA_S=1.5`, then **overflow to Pocket** with the same cloned voice; `TTS_OCUPADO` leads to the device voice. |
| C7 | Cancellation only between sentences | Pressing "Parar" leaves the GPU busy for seconds and delays the next answer. | Cancel by **closing the unix socket**; the generator checks for EOF **per chunk**. |
| C8 | iOS earpiece routing after `getUserMedia`, and the silent switch | Audio comes out quiet or not at all on iPhone. | Stop the mic tracks right away, `navigator.audioSession.type='playback'` during playback, and an `<audio>` + WAV-per-sentence contingency (`fimSegmento` field reserved now). |
| C9 | Unlock outside a gesture | Autoplay blocked; silent failure. | Unlock in `pressVoice`; if the context isn't `running`, use the device voice or show a "Tocar resposta" tap. |
| C10 | Failure after audio started, then the device voice repeats from the start | Double speech, confusing. | Fall back **only before the first audio**; after that, stop quietly. |
| C11 | LGPD: tracebacks and progress bars can print text; `ref` audio in git | Personal data in logs or the repo. | Type-only exception logging, quiet library loggers, `TQDM_DISABLE`, canary test, reference audio 0600 outside the repo with a gitleaks check. |
| C12 | Test voice from a CC-BY dataset slipping into production | Personality-rights claim from the reader. | Dataset speakers allowed **for internal tests only**; production requires the contracted brand voice. |
| C13 | Piper GPL on on-prem installs | Distribution obligations. | Piper is not in the production path; if it is ever used, run it as a separate process with a source offer. |
| C14 | Hello-time negotiation | TTS restarted after the agent never gets used. | Same behaviour as `voz`, documented. Start order is TTS first, then agent. `status.sh` warns "fala entra no próximo hello". |
| C15 | Backend memory and abuse: replaying a `speak` for any requestId | Another user hears someone else's answer; unbounded cache. | The cache is keyed to the owner's `userId` and `tenantId`, one entry per user, 60 s TTL, global cap, deleted on use, plus rate and concurrency limits. |
| C16 | Personal names read aloud in a shared booth | Bystanders hear names. | It is the operator's explicit choice. Documents, phones and emails are never spoken. A future per-tenant "não falar nomes" option is possible. |
| C17 | 24-layer Pocket may be about 1x real time on 4 cores | Playback runs ahead of synthesis and stutters. | The benchmark gate (RTF ≥ 1.3); otherwise use the 6-layer model for the fallback. |
| C18 | Prebuffer too short on slow 4G | Stutter. | Adaptive: on underrun, add +150 ms to the target buffer for the rest of that fala. |

**What is still open:** real L4 and NUMA1 latency, real pt-BR quality (the listening test), and iOS routing behaviour on actual devices. All three are gates before enabling Alphaville, and all three can be rolled back with one switch.

---

## 10. Resumo para o usuário (PT-BR)

**O que muda para o operador**
- A resposta falada passa a usar uma **voz neural brasileira gerada no nosso servidor**, bem mais natural que a voz do celular.
- A fala fica **mais conversada**: não lê mais "Fonte: …", períodos, links, "o botão da Wiki aparece abaixo" nem documentos.
- Listas longas viram um resumo, por exemplo: "Encontrei 12 acessos; os três últimos foram… a lista completa está na tela".
- Horários, datas, números e placas são falados do jeito certo: "catorze e trinta", "onze de dezembro", "mil duzentos e cinquenta", "placa bê, érre, á, dois, é, um, nove". CPF, telefone e e-mail nunca são falados.
- O botão "Parar de falar" e a chave "Responder em voz" continuam.
- Se a voz do servidor falhar, o app volta sozinho para a voz do aparelho, já sem a leitura das fontes.

**Quais vozes**
- Principal: **Qwen3-TTS** (licença comercial Apache-2.0) num pedaço pequeno da GPU 1, cerca de 6 GB.
- Reserva: **Pocket TTS**, só em CPU, que também serve para clientes com uma única GPU.
- As duas usam a **mesma voz da marca**: uma gravação de 10 a 15 segundos de uma pessoa brasileira, com termo de consentimento por escrito.
- Ficaram de fora modelos bons, mas não comerciais (OmniVoice, XTTS, F5, Voxtral, Fish).
- A primeira resposta falada deve começar cerca de 1 segundo depois do texto aparecer. É estimativa; vamos medir na L4 antes de ligar.

**Como vamos entregar**
1. **Já:** atualização só do PWA tirando fontes, links e documentos da fala do aparelho. Resolve a segunda parte do pedido sem mexer no modelo.
2. **No servidor GPU (pela sessão de controle remoto):** instalamos as vozes e geramos **amostras com 3 vozes** (Qwen, Pocket e Piper como referência) em 12 frases de exemplo com dados fictícios. Você e 2 ou 3 pessoas do time ouvem às cegas e escolhem.
3. **Depois:** ligamos a voz do servidor no Alphaville. Fica atrás de um interruptor geral, e a chave "Voz no Assistente IA" continua desligada por padrão. Desligar o interruptor volta tudo para a voz do aparelho na hora.

O modelo da IA e o contrato com o backend **não mudam**, então não é preciso retreinar. No futuro (rodada 5), dá para treinar o modelo a responder num estilo falado próprio.

**Preciso que você decida**
1. **Autoriza usar cerca de 6 GB da GPU 1** (a reserva) para a voz? Sem isso, a voz principal vira o Pocket em CPU, com qualidade um pouco menor.
2. **Quem grava a voz da marca**, e se você prefere voz feminina ou masculina. Precisamos de termo de consentimento por escrito: voz é dado pessoal pela LGPD e é protegida pelo Código Civil. Para as amostras, pode ser alguém do time que concorde por escrito.
3. Uma **conta Hugging Face da empresa** para aceitar os termos do Pocket TTS, que exige login para baixar o modelo.

---

### Notes for the main session

- **From memory**, used here:
  - GPU rules: GPU 0 never touched, only idle GPUs, GPU 1 is the reserve;
  - the portability target is an RTX 4000 Ada with 20 GB;
  - the Hostinger GitOps flow (`release/hostinger-*`, pin PRs in AccessOS-infra, release permits, never `docker compose` by hand);
  - no Actions runs before validation; the self-hosted runners;
  - the cloud session cannot reach acessos.cloud or Hugging Face, so it works through the GPU server via Remote Control;
  - the `ASSISTANT_VOICE` panel toggle is off by default.
- **Checked in code this session:**
  - `transporte.py` declares `voz` only at hello time (STT health logs "a voz entra no próximo hello"), so `fala` must behave the same way;
  - `voz/protocolo.py` has no response-body framing (`MAX_CABECALHO_RESPOSTA=16384`, header-only responses);
  - `assistant-speech.ts` exports `assistantSpeechText` and `splitAssistantSpeech` as described.
- **Not verified:**
  - the exact Python APIs of faster-qwen3-tts, pocket-tts and piper (the sample script has a `--checar` mode for this);
  - whether Qwen3-TTS needs a separate speech-tokenizer repo;
  - the license of the `qwen-tts-hf` dependency;
  - the production STT CPU set.
- **Possible new memory item:** the voice phase-3 decisions on PCM streaming, PWA-initiated `speak`, reuse of `ASSISTANT_VOICE` plus a kill switch, and the pending user decisions (GPU 1 use, brand voice, HF account). This is new from this design, not from the user.
## Decision after the blind test (2026-12-14)

The user rated the blind samples (1 to 5 for naturalness, accent and clarity). Voice D, Kokoro-82M `pf_dora`, got 5 in everything, as did F (`pm_santa`). Piper `faber` got 4. Both Qwen 0.6B voices got 1 and were marked as sounding European Portuguese. The user chose **D**.

- Principal: engine `kokoro_gpu` on GPU 1 (by UUID, same guards as qwen, VRAM capped). Measured end to end through the socket: time to first audio p50 0.04 s, max 0.10 s, about 1 GB of VRAM.
- Reserve: engine `kokoro` on CPU (NUMA1), same voice, so a fallback does not change the voice. Measured p50 0.81 s, max 0.93 s with the training on the same node.
- Env: `FALA_MOTOR_PRINCIPAL=kokoro_gpu`, `FALA_MOTOR_RESERVA=kokoro`, `FALA_KOKORO_MODELO` (local folder with `config.json`, the `.pth` and `voices/pf_dora.pt`), `FALA_KOKORO_VOZ=pf_dora`, `FALA_KOKORO_VELOCIDADE=1.0`. The code defaults stay qwen/pocket; production sets these in `deploy/.env`.
- Stopping: Kokoro synthesizes a whole segment (up to 220 characters) per call, so a cancel takes effect between segments, not mid-sentence.
- Licenses: Kokoro code and weights are Apache-2.0 and misaki is MIT. espeak-ng (bundled by espeakng-loader) is GPL-3.0. Running it on our own server is not distribution, so this is fine for the hosted service. Shipping it to customers on-prem needs a license review first, the same as Piper.
