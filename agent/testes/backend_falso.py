"""Backend falso do namespace /assistant (docs/PROTOCOLO_AGENTE.md §9.2.6), em python-socketio.

Implementa o lado do backend que o agente vê: handshake com token (sha256 +
compare_digest), recusa de `Origin`, `hello` com conferência dos hashes do
contrato, `assistant:pergunta` com ack, `assistant:tool:call` com ack e as
recusas do protocolo (PEDIDO_DESCONHECIDO, CALL_ID_REPETIDO, LIMITE_FERRAMENTAS,
PAYLOAD_INVALIDO), execução das ferramentas no eval/mock_backend com a string
crua (parse + validação como o backend real), `assistant:tool:result`,
conferência de `seq` dos deltas, `assistant:resposta` (fontes e link_tela
filtrados pelo que o backend emitiu) e `assistant:erro`.

Rodada 4 (§3.4, §3.9, §3.10): `recursos` no hello e no ack (`recursos=None` simula um
backend que não negocia nenhum recurso e não devolve o campo no ack), `ferramentas` e `ajuda` na pergunta só com o
recurso negociado, `assistant:tool:local` com as checagens do coordinator
(`handleToolLocal`: limite contando as locais, callId, nome local, argumentos, schema do
resultado, `link_tela` ∈ menu e `links_ajuda` na base da Wiki), ferramenta local recusada
em `tool:call` ("Ferramenta local.") e `link_ajuda` filtrado pelos links relatados.

Voz, fase 1 (§11): `voz` no ack só se o agente declarou; `enviar_audio()` manda um
`assistant:voice:audio` com requestId `v-...` aberto pelo backend e espera
`assistant:voice:transcript` ou `assistant:voice:error`. Transcript/error de requestId
que o backend não abriu (ou que já terminou) é descartado e contado em `voz_descartados`.

Fala, fase 3 (§12): `fala` no ack só se o agente declarou; `sintetizar()` manda um
`assistant:voice:synthesize` com falaId `f-...` e confere o fluxo como o backend real (§12.5):
no máximo um `start` antes de qualquer `chunk`, `seq` 0, 1, 2… sem buraco, binário par de
2..32768 bytes, teto de 35 s, um `end` com `amostras * 2 === bytes` ou um `error`. Violação
encerra a fala com FALA_INVALIDA e manda `synthesize:cancel`. Evento de fala encerrada,
cancelada ou desconhecida é contado em `fala_descartados` (e em `Fala.tardios`).

Uso programático (testes): `async with BackendFalso(token) as b: ... await b.perguntar(...)`.
Uso manual: `python testes/backend_falso.py --porta 8765` (token em ASSISTANT_AGENT_TOKEN).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import socketio
from aiohttp import web

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
sys.path.insert(0, str(RAIZ / "eval"))
from mock_backend import backend_padrao  # noqa: E402
from mock_backend.ferramentas import erros_de_argumentos, validador_saida  # noqa: E402

NS = "/assistant"
_RE_CALL = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
RECURSOS_BACKEND = ("ferramentas", "ajuda", "voz", "fala")
CODIGOS_VOZ_AGENTE = ("STT_INDISPONIVEL", "STT_TIMEOUT", "AUDIO_INVALIDO", "TRANSCRICAO_VAZIA")
CODIGOS_FALA_AGENTE = ("TTS_INDISPONIVEL", "TTS_TIMEOUT", "TTS_OCUPADO", "TEXTO_VAZIO", "FALA_INVALIDA")
TAXAS_FALA = (16000, 22050, 24000, 44100, 48000)
_RE_FALA_ID = re.compile(r"f-[0-9a-f]{32}")
FERRAMENTAS_LOCAIS = ("consultar_ajuda",)
WIKI_BASE = "https://wikia.teste.local"
_RE_LINK_TELA = re.compile(r"^/porteiro/[A-Za-z0-9/_-]{1,120}$")


def hashes_contrato() -> Dict[str, str]:
    s = RAIZ / "shared"
    return {"tools_sha256": hashlib.sha256((s / "tools.json").read_bytes()).hexdigest(),
            "results_sha256": hashlib.sha256((s / "tool_results.schema.json").read_bytes()).hexdigest()}


@dataclass
class Registro:
    request_id: str
    usuario: str
    agora: str
    max_chamadas: int
    chamadas: List[dict] = field(default_factory=list)
    call_ids: set = field(default_factory=set)
    fontes: List[str] = field(default_factory=list)
    links: set = field(default_factory=set)
    deltas: List[dict] = field(default_factory=list)
    pergunta: Optional[dict] = None
    menu: Optional[List[dict]] = None
    links_ajuda: set = field(default_factory=set)
    locais: List[dict] = field(default_factory=list)
    recusas_local: List[str] = field(default_factory=list)
    texto_deltas: str = ""
    seq_erros: int = 0
    resposta: Optional[dict] = None
    erro: Optional[dict] = None
    fim: "asyncio.Future" = None
    t0: float = field(default_factory=time.monotonic)
    primeiro_delta_s: Optional[float] = None
    terminal: bool = False


@dataclass
class Fala:
    fala_id: str
    eventos: List[tuple] = field(default_factory=list)   # (evento, payload sem o binário)
    start: Optional[dict] = None
    pedacos: List[int] = field(default_factory=list)      # tamanho de cada chunk, na ordem
    audio: bytearray = field(default_factory=bytearray)
    amostras: Optional[int] = None
    codigo: Optional[str] = None                          # do error (ou FALA_INVALIDA por violação)
    violacoes: List[str] = field(default_factory=list)
    cancelada: bool = False
    terminal: bool = False
    tardios: int = 0
    fim: "asyncio.Future" = None
    t0: float = field(default_factory=time.monotonic)
    primeiro_chunk_s: Optional[float] = None


class BackendFalso:
    def __init__(self, token: str, porta: int = 0, max_chamadas: int = 6, atraso_ferramenta_s: float = 0.0,
                 contrato: Optional[Dict[str, str]] = None, executar=None,
                 recursos: Optional[tuple] = RECURSOS_BACKEND, wiki_base: str = WIKI_BASE,
                 dominio: str = "acessos.teste"):
        self.token_digest = hashlib.sha256(token.encode()).digest()
        self.porta = porta
        self.max_chamadas = max_chamadas
        self.atraso_ferramenta_s = atraso_ferramenta_s
        self.contrato = contrato or hashes_contrato()
        self.executar = executar
        self.recursos_backend = recursos          # None = não negocia recursos (ack sem o campo)
        self.recursos: set = set()                # aceitos no último hello
        self.wiki_base = wiki_base
        self.dominio = dominio
        self.sio = socketio.AsyncServer(async_mode="aiohttp", cors_allowed_origins=[], logger=False,
                                        engineio_logger=False, max_http_buffer_size=1_048_576)
        self.app = web.Application()
        self.sio.attach(self.app)
        self.agente_sid: Optional[str] = None
        self.agente_pronto = asyncio.Event()
        self.hello: Optional[dict] = None
        self.heartbeats: List[dict] = []
        self.registros: Dict[str, Registro] = {}
        self.recusas_conexao: List[str] = []
        self.origens: List[Optional[str]] = []
        self._runner: Optional[web.AppRunner] = None
        self.backend = backend_padrao()
        self.voz_pendentes: Dict[str, "asyncio.Future"] = {}
        self.voz_eventos: List[tuple] = []        # (evento, payload) recebidos do agente, na ordem
        self.voz_descartados: int = 0
        self.falas: Dict[str, Fala] = {}
        self.fala_descartados: int = 0
        self._registrar()

    # --------------------------------------------------------------- servidor
    async def __aenter__(self):
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.porta)
        await site.start()
        self.porta = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
        return self

    async def __aexit__(self, *exc):
        await self._runner.cleanup()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.porta}"

    # --------------------------------------------------------------- handlers
    def _registrar(self) -> None:
        sio = self.sio

        @sio.on("connect", namespace=NS)
        async def connect(sid, environ, auth):
            origem = environ.get("HTTP_ORIGIN")
            self.origens.append(origem)
            if origem:
                self.recusas_conexao.append("origin")
                raise socketio.exceptions.ConnectionRefusedError("origin")
            tok = (auth or {}).get("token") if isinstance(auth, dict) else None
            if not isinstance(tok, str) or not hmac.compare_digest(hashlib.sha256(tok.encode()).digest(),
                                                                   self.token_digest):
                self.recusas_conexao.append("token")
                raise socketio.exceptions.ConnectionRefusedError("token")
            asyncio.get_running_loop().call_later(10, lambda: None)

        @sio.on("disconnect", namespace=NS)
        async def disconnect(sid, *a):
            if sid == self.agente_sid:
                self.agente_sid = None
                self.agente_pronto.clear()
                for r in self.registros.values():
                    self._terminar(r, erro={"codigo": "ASSISTENTE_INDISPONIVEL"})

        @sio.on("assistant:agent:hello", namespace=NS)
        async def hello(sid, dados):
            base = {"versao_agente", "contrato", "modelo", "max_concorrencia"}
            extras = {"recursos", "ajuda"}
            if not isinstance(dados, dict) or not base <= set(dados) or set(dados) - base - extras or \
                    not _hello_extras_validos(dados):
                asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(sio.disconnect(sid, namespace=NS)))
                return {"ok": False, "motivo": "PAYLOAD_INVALIDO"}
            c = dados["contrato"] or {}
            if c.get("tools_sha256") != self.contrato["tools_sha256"] or \
                    c.get("results_sha256") != self.contrato["results_sha256"]:
                asyncio.get_running_loop().call_later(0.2, lambda: asyncio.ensure_future(
                    sio.disconnect(sid, namespace=NS)))
                return {"ok": False, "motivo": "CONTRATO_DIVERGENTE"}
            anterior = self.agente_sid
            self.agente_sid, self.hello = sid, dados
            if anterior and anterior != sid:
                await sio.disconnect(anterior, namespace=NS)
            self.agente_pronto.set()
            ack = {"ok": True, "limites": {"max_ferramentas": self.max_chamadas, "timeout_ferramenta_ms": 15000,
                                           "timeout_pedido_ms": 90000}}
            self.recursos = set()
            if self.recursos_backend is not None and "recursos" in dados:
                self.recursos = {r for r in self.recursos_backend if r in dados["recursos"]}
                ack["recursos"] = [r for r in self.recursos_backend if r in self.recursos]
                if "ajuda" in self.recursos:
                    ack["ajuda"] = {"base_url": self.wiki_base, "dominio": self.dominio}
            return ack

        @sio.on("assistant:agent:heartbeat", namespace=NS)
        async def heartbeat(sid, dados):
            self.heartbeats.append(dados)

        @sio.on("assistant:tool:call", namespace=NS)
        async def tool_call(sid, dados):
            if sid != self.agente_sid:
                return {"aceito": False, "codigo": "PEDIDO_DESCONHECIDO"}
            if not isinstance(dados, dict) or set(dados) != {"requestId", "callId", "nome", "argumentos"} or \
                    not isinstance(dados.get("argumentos"), str) or len(dados["argumentos"].encode()) > 4096 or \
                    not isinstance(dados.get("callId"), str) or not _RE_CALL.fullmatch(dados["callId"]):
                return {"aceito": False, "codigo": "PAYLOAD_INVALIDO"}
            r = self.registros.get(dados["requestId"])
            if r is None or r.terminal:
                return {"aceito": False, "codigo": "PEDIDO_DESCONHECIDO"}
            if dados["callId"] in r.call_ids:
                return {"aceito": False, "codigo": "CALL_ID_REPETIDO"}
            if len(r.call_ids) >= r.max_chamadas:
                return {"aceito": False, "codigo": "LIMITE_FERRAMENTAS"}
            r.call_ids.add(dados["callId"])
            asyncio.get_running_loop().create_task(self._executar(sid, r, dados))
            return {"aceito": True}

        @sio.on("assistant:tool:local", namespace=NS)
        async def tool_local(sid, dados):
            r = self.registros.get((dados or {}).get("requestId")) if isinstance(dados, dict) else None
            ack = self._tool_local(sid, r, dados)
            if r is not None and ack.get("aceito") is not True:
                r.recusas_local.append(ack["codigo"])
            return ack

        @sio.on("assistant:resposta:delta", namespace=NS)
        async def delta(sid, dados):
            r = self.registros.get((dados or {}).get("requestId"))
            if r is None or r.terminal:
                return
            if dados.get("seq") != len(r.deltas) + 1:
                r.seq_erros += 1
            r.deltas.append(dados)
            if dados.get("descartar"):
                r.texto_deltas = ""
            else:
                if r.primeiro_delta_s is None:
                    r.primeiro_delta_s = time.monotonic() - r.t0
                r.texto_deltas += dados.get("texto", "")

        @sio.on("assistant:resposta", namespace=NS)
        async def resposta(sid, dados):
            r = self.registros.get((dados or {}).get("requestId"))
            if r is None or r.terminal or not isinstance(dados.get("texto"), str):
                return {"ok": False}
            texto = dados["texto"]
            if not (1 <= len(texto) <= 4000) or "<tool_call>" in texto or "<think>" in texto:
                self._terminar(r, erro={"codigo": "FALHA", "detalhe": "resposta_invalida"})
                return {"ok": False}
            permitidas = {"requestId", "texto", "fontes", "link_tela"} | (
                {"link_ajuda"} if "ajuda" in self.recursos else set())
            if set(dados) - permitidas:
                self._terminar(r, erro={"codigo": "FALHA", "detalhe": "campo_extra"})
                return {"ok": False}
            fontes = [f for f in dados.get("fontes") or [] if f in r.fontes]
            link = dados.get("link_tela") if dados.get("link_tela") in r.links else None
            link_ajuda = dados.get("link_ajuda") if dados.get("link_ajuda") in r.links_ajuda else None
            self._terminar(r, resposta={"texto": texto, "fontes": fontes, "link_tela": link,
                                        "fontes_agente": dados.get("fontes"), "link_agente": dados.get("link_tela"),
                                        "link_ajuda": link_ajuda, "link_ajuda_agente": dados.get("link_ajuda"),
                                        "tem_link_ajuda": "link_ajuda" in dados})
            return {"ok": True}

        @sio.on("assistant:voice:transcript", namespace=NS)
        async def voz_transcript(sid, dados):
            self._voz_resposta(sid, "transcript", dados)

        @sio.on("assistant:voice:error", namespace=NS)
        async def voz_erro(sid, dados):
            self._voz_resposta(sid, "error", dados)

        for _ev in ("start", "chunk", "end", "error"):
            sio.on(f"assistant:voice:speech:{_ev}", self._fala_handler(_ev), namespace=NS)

        @sio.on("assistant:erro", namespace=NS)
        async def erro(sid, dados):
            r = self.registros.get((dados or {}).get("requestId"))
            if r is None or r.terminal:
                return {"ok": False}
            self._terminar(r, erro={"codigo": dados.get("codigo"), "mensagem_interna": dados.get("mensagem_interna")})
            return {"ok": True}

    def _voz_resposta(self, sid: str, tipo: str, dados: Any) -> None:
        self.voz_eventos.append((tipo, dados))
        campos = {"requestId", "texto"} if tipo == "transcript" else {"requestId", "codigo"}
        fut = self.voz_pendentes.get(dados.get("requestId")) if isinstance(dados, dict) else None
        ok = isinstance(dados, dict) and set(dados) == campos and sid == self.agente_sid and fut is not None \
            and not fut.done()
        if ok and tipo == "transcript":
            ok = isinstance(dados["texto"], str) and 0 < len(dados["texto"]) <= 2000
        if ok and tipo == "error":
            ok = dados["codigo"] in CODIGOS_VOZ_AGENTE
        if not ok:
            self.voz_descartados += 1
            return
        self.voz_pendentes.pop(dados["requestId"])
        fut.set_result({"evento": tipo, **dados})

    def _fala_handler(self, tipo: str):
        async def handler(sid, dados):
            await self._fala_evento(sid, tipo, dados)
        return handler

    async def _fala_evento(self, sid: str, tipo: str, dados: Any) -> None:
        fid = dados.get("falaId") if isinstance(dados, dict) else None
        f = self.falas.get(fid) if isinstance(fid, str) else None
        if f is None or sid != self.agente_sid or f.terminal:
            self.fala_descartados += 1
            if f is not None:
                f.tardios += 1
            return
        f.eventos.append((tipo, {k: v for k, v in dados.items() if k != "data"}))
        violacao = None
        if tipo == "start":
            if set(dados) != {"falaId", "codec", "taxaHz", "canais"} or dados.get("codec") != "pcm_s16le" or \
                    dados.get("canais") != 1 or type(dados.get("taxaHz")) is not int or \
                    dados["taxaHz"] not in TAXAS_FALA:
                violacao = "start fora do formato"
            elif f.start is not None:
                violacao = "start repetido"
            else:
                f.start = dados
        elif tipo == "chunk":
            data = dados.get("data")
            if f.start is None:
                violacao = "chunk antes do start"
            elif set(dados) - {"fimSegmento"} != {"falaId", "seq", "data"} or \
                    ("fimSegmento" in dados and dados["fimSegmento"] is not True):
                violacao = "chunk com campos errados"
            elif type(dados.get("seq")) is not int or dados["seq"] != len(f.pedacos):
                violacao = "seq fora de ordem"
            elif not isinstance(data, (bytes, bytearray, memoryview)):
                violacao = "chunk não binário"
            elif len(data) % 2 or not 2 <= len(data) <= 32768:
                violacao = "tamanho do chunk"
            elif len(f.audio) + len(data) > 35 * f.start["taxaHz"] * 2:
                violacao = "teto de 35 s"
            else:
                if f.primeiro_chunk_s is None:
                    f.primeiro_chunk_s = time.monotonic() - f.t0
                f.pedacos.append(len(data))
                f.audio += data
        elif tipo == "end":
            a = dados.get("amostras")
            if set(dados) != {"falaId", "amostras"} or type(a) is not int or a < 1 or not f.pedacos or \
                    a * 2 != len(f.audio):
                violacao = "end inválido"
            else:
                f.amostras = a
                self._fala_fim(f)
        else:
            if set(dados) != {"falaId", "codigo"} or dados.get("codigo") not in CODIGOS_FALA_AGENTE:
                violacao = "error inválido"
            else:
                f.codigo = dados["codigo"]
                self._fala_fim(f)
        if violacao is not None:
            f.violacoes.append(violacao)
            f.codigo = "FALA_INVALIDA"
            self._fala_fim(f)
            await self.sio.emit("assistant:voice:synthesize:cancel", {"falaId": f.fala_id}, to=self.agente_sid,
                                namespace=NS)

    def _fala_fim(self, f: Fala) -> None:
        f.terminal = True
        if f.fim is not None and not f.fim.done():
            f.fim.set_result(f)

    def _terminar(self, r: Registro, resposta: Optional[dict] = None, erro: Optional[dict] = None) -> None:
        if r.terminal:
            return
        r.terminal = True
        r.resposta, r.erro = resposta, erro
        if r.fim is not None and not r.fim.done():
            r.fim.set_result(r)

    def _tool_local(self, sid: str, r: Optional[Registro], dados: Any) -> dict:
        """Mesma ordem de `AssistantCoordinatorService.handleToolLocal` (PROTOCOLO §3.9)."""
        chaves = {"requestId", "callId", "nome", "argumentos", "resultado", "links_ajuda"}
        if not isinstance(dados, dict) or set(dados) != chaves or not isinstance(dados.get("argumentos"), str) or \
                len(dados["argumentos"].encode()) > 4096 or not isinstance(dados.get("callId"), str) or \
                not _RE_CALL.fullmatch(dados["callId"]) or not isinstance(dados.get("resultado"), dict) or \
                len(json.dumps(dados["resultado"]).encode()) > 16_384 or \
                not isinstance(dados.get("links_ajuda"), list) or len(dados["links_ajuda"]) > 4 or \
                any(not isinstance(l, str) or len(l) > 300 for l in dados["links_ajuda"]):
            return {"aceito": False, "codigo": "PAYLOAD_INVALIDO"}
        if sid != self.agente_sid or r is None or r.terminal:
            return {"aceito": False, "codigo": "PEDIDO_DESCONHECIDO"}
        if "ajuda" not in self.recursos:
            return {"aceito": False, "codigo": "PAYLOAD_INVALIDO"}
        if len(r.call_ids) >= r.max_chamadas:
            return {"aceito": False, "codigo": "LIMITE_FERRAMENTAS"}
        if dados["callId"] in r.call_ids:
            return {"aceito": False, "codigo": "CALL_ID_REPETIDO"}
        res = dados["resultado"]
        if dados["nome"] not in FERRAMENTAS_LOCAIS or res.get("ferramenta") != dados["nome"]:
            return {"aceito": False, "codigo": "PAYLOAD_INVALIDO"}
        try:
            args = json.loads(dados["argumentos"]) if dados["argumentos"].strip() else {}
            args_ok = isinstance(args, dict) and not erros_de_argumentos(dados["nome"], args)
        except ValueError:
            args_ok = False
        if not args_ok and "erro" not in res:
            return {"aceito": False, "codigo": "PAYLOAD_INVALIDO"}
        r.call_ids.add(dados["callId"])
        schema_ok = not list(validador_saida().erros(res))
        if not schema_ok:
            res = {"ferramenta": dados["nome"], "erro": {"codigo": "INDISPONIVEL",
                                                         "mensagem": "O serviço de consulta está indisponível no momento."}}
        if "erro" not in res:
            link = res.get("link_tela")
            ok_link = isinstance(link, str) and link.startswith("/porteiro/") and (
                any(e["rota"] == link for e in r.menu) if r.menu is not None else bool(_RE_LINK_TELA.fullmatch(link)))
            res = {**res, "link_tela": link if ok_link else None}
            padrao = re.compile("^" + re.escape(self.wiki_base) + r"/(?:[a-z0-9_-]+/)*[a-z0-9_-]*(#[a-z0-9_-]{1,80})?$")
            for l in dados["links_ajuda"]:
                if padrao.fullmatch(l):
                    r.links_ajuda.add(l)
            if isinstance(res.get("fonte"), str) and res["fonte"] not in r.fontes:
                r.fontes.append(res["fonte"])
            if res.get("link_tela"):
                r.links.add(res["link_tela"])
        registro = {"callId": dados["callId"], "nome": dados["nome"], "argumentos": dados["argumentos"],
                    "resultado": res, "local": True, "schema_ok": schema_ok, "links_ajuda": list(dados["links_ajuda"])}
        r.chamadas.append(registro)
        r.locais.append(registro)
        return {"aceito": True}

    async def _executar(self, sid: str, r: Registro, dados: dict) -> None:
        if self.atraso_ferramenta_s:
            await asyncio.sleep(self.atraso_ferramenta_s)
        if dados["nome"] in FERRAMENTAS_LOCAIS:
            # O backend não tem política para ferramenta local: PARAMETRO_INVALIDO (PROTOCOLO §3.6).
            exe = (lambda nome, args, usuario, agora:
                   {"ferramenta": nome, "erro": {"codigo": "PARAMETRO_INVALIDO", "mensagem": "Ferramenta local."}})
        else:
            exe = self.executar or (lambda nome, args, usuario, agora:
                                    self.backend.executar(nome, args, usuario, agora, validar_saida=True))
        res = await asyncio.to_thread(exe, dados["nome"], dados["argumentos"], r.usuario, r.agora)
        r.chamadas.append({"callId": dados["callId"], "nome": dados["nome"], "argumentos": dados["argumentos"],
                           "resultado": res})
        if "erro" not in res:
            if isinstance(res.get("fonte"), str) and res["fonte"] not in r.fontes:
                r.fontes.append(res["fonte"])
            if res.get("link_tela"):
                r.links.add(res["link_tela"])
        if not r.terminal:
            await self.sio.emit("assistant:tool:result", {"requestId": r.request_id, "callId": dados["callId"],
                                                          "resultado": res}, to=sid, namespace=NS)

    # --------------------------------------------------------------- API de teste
    async def perguntar(self, mensagens: List[dict], *, usuario: str = "operador", agora: Optional[str] = None,
                        site: Optional[dict] = None, usuario_ctx: Optional[dict] = None, timezone_iana="America/Sao_Paulo",
                        prazo_s: float = 90.0, particao_cache: Optional[str] = None,
                        request_id: Optional[str] = None, ferramentas: Optional[list] = None,
                        ajuda: Optional[dict] = None) -> Registro:
        """`ferramentas` e `ajuda` só vão quando o recurso foi negociado no hello (como o backend real)."""
        await asyncio.wait_for(self.agente_pronto.wait(), 30)
        m = self.backend.m
        u = m.usuarios[usuario]
        agora = agora or m.agora.isoformat()
        rid = request_id or secrets.token_hex(16)
        r = Registro(rid, usuario, agora, self.max_chamadas, fim=asyncio.get_running_loop().create_future())
        self.registros[rid] = r
        corpo = {"requestId": rid, "mensagens": mensagens, "agora": agora, "timezone": timezone_iana,
                 "site": site or {"id": u.site_ativo, "nome": m.sites[u.site_ativo].nome},
                 "usuario": usuario_ctx or {"nome": u.nome, "papel": u.papel},
                 "particao_cache": particao_cache,
                 "prazo_em": (datetime.now(timezone.utc) + timedelta(seconds=prazo_s)).replace(microsecond=0)
                 .isoformat().replace("+00:00", "Z")}
        if ferramentas is not None and "ferramentas" in self.recursos:
            corpo["ferramentas"] = ferramentas
        if "ajuda" in self.recursos:
            a = ajuda or {}
            corpo["ajuda"] = {"rota": a.get("rota"), "layout": a.get("layout"), "menu": a.get("menu")}
            r.menu = a.get("menu") if isinstance(a.get("menu"), list) else None
        r.pergunta = corpo
        try:
            ack = await self.sio.call("assistant:pergunta", corpo, to=self.agente_sid, namespace=NS, timeout=5)
        except socketio.exceptions.TimeoutError:
            ack = None
        if not isinstance(ack, dict) or ack.get("aceito") is not True:
            self._terminar(r, erro={"codigo": "ASSISTENTE_INDISPONIVEL", "ack": ack})
            return r
        try:
            await asyncio.wait_for(asyncio.shield(r.fim), prazo_s)
        except asyncio.TimeoutError:
            self._terminar(r, erro={"codigo": "TEMPO_ESGOTADO"})
            await self.sio.emit("assistant:cancelar", {"requestId": rid, "motivo": "TEMPO_ESGOTADO"},
                                to=self.agente_sid, namespace=NS)
        return r

    async def enviar_audio(self, data: Any = b"\x1aE\xdf\xa3audio", mime: Any = "audio/webm;codecs=opus", *,
                           request_id: Optional[str] = None, payload: Optional[dict] = None,
                           esperar_s: Optional[float] = 10.0, forcar: bool = False) -> Optional[dict]:
        """Manda um assistant:voice:audio (só com `voz` negociado, salvo `forcar`) e espera a resposta do agente.
        Devolve {"evento": "transcript"|"error", "requestId", "texto"|"codigo"} ou None sem resposta no prazo."""
        await asyncio.wait_for(self.agente_pronto.wait(), 30)
        if "voz" not in self.recursos and not forcar:
            raise AssertionError("voz não negociada")
        rid = request_id or "v-" + secrets.token_hex(16)
        fut = asyncio.get_running_loop().create_future()
        self.voz_pendentes[rid] = fut
        corpo = payload if payload is not None else {"requestId": rid, "mime": mime, "data": data}
        await self.sio.emit("assistant:voice:audio", corpo, to=self.agente_sid, namespace=NS)
        if esperar_s is None:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(fut), esperar_s)
        except asyncio.TimeoutError:
            self.voz_pendentes.pop(rid, None)  # como o backend real: expirou, o que chegar depois é descartado
            return None

    async def sintetizar(self, texto: Any = "Tudo certo por aqui.", *, fala_id: Optional[str] = None,
                         payload: Optional[dict] = None, esperar_s: Optional[float] = 10.0,
                         forcar: bool = False) -> Fala:
        """Manda um assistant:voice:synthesize (só com `fala` negociado, salvo `forcar`) e espera o
        end/error. Sem resposta no prazo, a Fala volta com terminal False."""
        await asyncio.wait_for(self.agente_pronto.wait(), 30)
        if "fala" not in self.recursos and not forcar:
            raise AssertionError("fala não negociada")
        fid = fala_id or "f-" + secrets.token_hex(16)
        f = Fala(fid, fim=asyncio.get_running_loop().create_future())
        self.falas[fid] = f
        corpo = payload if payload is not None else {"falaId": fid, "texto": texto}
        await self.sio.emit("assistant:voice:synthesize", corpo, to=self.agente_sid, namespace=NS)
        if esperar_s is not None:
            try:
                await asyncio.wait_for(asyncio.shield(f.fim), esperar_s)
            except asyncio.TimeoutError:
                pass
        return f

    async def esperar_fala(self, f: Fala, esperar_s: float = 10.0) -> Fala:
        try:
            await asyncio.wait_for(asyncio.shield(f.fim), esperar_s)
        except asyncio.TimeoutError:
            pass
        return f

    async def cancelar_fala(self, fala_id: str) -> None:
        f = self.falas.get(fala_id)
        if f is not None:
            f.cancelada = True
            self._fala_fim(f)
        await self.sio.emit("assistant:voice:synthesize:cancel", {"falaId": fala_id}, to=self.agente_sid,
                            namespace=NS)

    async def cancelar(self, request_id: str, motivo: str = "CANCELADO_PELO_USUARIO") -> None:
        r = self.registros.get(request_id)
        if r is not None:
            self._terminar(r, erro={"codigo": "CANCELADO"})
        await self.sio.emit("assistant:cancelar", {"requestId": request_id, "motivo": motivo},
                            to=self.agente_sid, namespace=NS)


def _hello_extras_validos(dados: dict) -> bool:
    rec = dados.get("recursos")
    if rec is not None and (not isinstance(rec, list) or len(rec) > 8 or
                            any(not isinstance(x, str) or not re.fullmatch(r"[a-z_]{1,32}", x) for x in rec)):
        return False
    a = dados.get("ajuda")
    if a is not None and (not isinstance(a, dict) or set(a) != {"sha256", "wikia_ref"} or
                          not re.fullmatch(r"[0-9a-f]{64}", str(a.get("sha256"))) or
                          not re.fullmatch(r"[0-9a-f]{7,40}", str(a.get("wikia_ref")))):
        return False
    return True


async def _main() -> None:
    import argparse
    import os

    ap = argparse.ArgumentParser()
    ap.add_argument("--porta", type=int, default=8765)
    a = ap.parse_args()
    tok = os.environ.get("ASSISTANT_AGENT_TOKEN") or ""
    if len(tok) < 16:
        sys.exit("defina ASSISTANT_AGENT_TOKEN (>= 16 caracteres)")
    async with BackendFalso(tok, a.porta) as b:
        print(f"backend falso em {b.url}{NS}; Ctrl+C para parar", flush=True)
        while True:
            await asyncio.sleep(3600)


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
