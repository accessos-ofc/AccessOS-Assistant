"""Backend falso do namespace /assistant (docs/PROTOCOLO_AGENTE.md §9.2.6), em python-socketio.

Implementa o lado do backend que o agente vê: handshake com token (sha256 +
compare_digest), recusa de `Origin`, `hello` com conferência dos hashes do
contrato, `assistant:pergunta` com ack, `assistant:tool:call` com ack e as
recusas do protocolo (PEDIDO_DESCONHECIDO, CALL_ID_REPETIDO, LIMITE_FERRAMENTAS,
PAYLOAD_INVALIDO), execução das ferramentas no eval/mock_backend com a string
crua (parse + validação como o backend real), `assistant:tool:result`,
conferência de `seq` dos deltas, `assistant:resposta` (fontes e link_tela
filtrados pelo que o backend emitiu) e `assistant:erro`.

Voz, fase 1 (§11), linha de release da rodada 3: o `hello` aceita `recursos` opcional
(até 8 nomes `^[a-z_]{1,32}$`, desconhecidos ignorados) e, quando o agente manda o campo,
o ack devolve em `recursos` os aceitos (só `voz`, se o agente declarou). Sem o campo, o
ack é o da rodada 3. `recursos=None` imita um backend com voz que não devolve `recursos`;
`hello_estrito=True` imita o backend da rodada 3 sem voz (campo extra = PAYLOAD_INVALIDO).
`enviar_audio()` manda um `assistant:voice:audio` com requestId `v-...` aberto pelo
backend e espera `assistant:voice:transcript` ou `assistant:voice:error`. Transcript/error
de requestId que o backend não abriu (ou que já terminou) é descartado e contado em
`voz_descartados`.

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

NS = "/assistant"
_RE_CALL = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
RECURSOS_BACKEND = ("voz",)
CODIGOS_VOZ_AGENTE = ("STT_INDISPONIVEL", "STT_TIMEOUT", "AUDIO_INVALIDO", "TRANSCRICAO_VAZIA")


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
    texto_deltas: str = ""
    seq_erros: int = 0
    resposta: Optional[dict] = None
    erro: Optional[dict] = None
    fim: "asyncio.Future" = None
    t0: float = field(default_factory=time.monotonic)
    primeiro_delta_s: Optional[float] = None
    terminal: bool = False


class BackendFalso:
    def __init__(self, token: str, porta: int = 0, max_chamadas: int = 6, atraso_ferramenta_s: float = 0.0,
                 contrato: Optional[Dict[str, str]] = None, executar=None,
                 recursos: Optional[tuple] = RECURSOS_BACKEND, hello_estrito: bool = False):
        self.token_digest = hashlib.sha256(token.encode()).digest()
        self.porta = porta
        self.max_chamadas = max_chamadas
        self.atraso_ferramenta_s = atraso_ferramenta_s
        self.contrato = contrato or hashes_contrato()
        self.executar = executar
        self.recursos_backend = recursos          # None = não devolve `recursos` no ack
        self.hello_estrito = hello_estrito        # True = backend da rodada 3 sem voz: recusa `recursos`
        self.recursos: set = set()                # aceitos no último hello
        self.hellos_recebidos: List[Any] = []     # todos os hellos, aceitos ou não, na ordem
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
            self.hellos_recebidos.append(dados)
            base = {"versao_agente", "contrato", "modelo", "max_concorrencia"}
            extras = set() if self.hello_estrito else {"recursos"}
            if not isinstance(dados, dict) or not base <= set(dados) or set(dados) - base - extras or \
                    not _recursos_validos(dados.get("recursos")):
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
            if len(r.chamadas) >= r.max_chamadas:
                return {"aceito": False, "codigo": "LIMITE_FERRAMENTAS"}
            r.call_ids.add(dados["callId"])
            asyncio.get_running_loop().create_task(self._executar(sid, r, dados))
            return {"aceito": True}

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
            fontes = [f for f in dados.get("fontes") or [] if f in r.fontes]
            link = dados.get("link_tela") if dados.get("link_tela") in r.links else None
            self._terminar(r, resposta={"texto": texto, "fontes": fontes, "link_tela": link,
                                        "fontes_agente": dados.get("fontes"), "link_agente": dados.get("link_tela")})
            return {"ok": True}

        @sio.on("assistant:voice:transcript", namespace=NS)
        async def voz_transcript(sid, dados):
            self._voz_resposta(sid, "transcript", dados)

        @sio.on("assistant:voice:error", namespace=NS)
        async def voz_erro(sid, dados):
            self._voz_resposta(sid, "error", dados)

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

    def _terminar(self, r: Registro, resposta: Optional[dict] = None, erro: Optional[dict] = None) -> None:
        if r.terminal:
            return
        r.terminal = True
        r.resposta, r.erro = resposta, erro
        if r.fim is not None and not r.fim.done():
            r.fim.set_result(r)

    async def _executar(self, sid: str, r: Registro, dados: dict) -> None:
        if self.atraso_ferramenta_s:
            await asyncio.sleep(self.atraso_ferramenta_s)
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
                        request_id: Optional[str] = None) -> Registro:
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

    async def cancelar(self, request_id: str, motivo: str = "CANCELADO_PELO_USUARIO") -> None:
        r = self.registros.get(request_id)
        if r is not None:
            self._terminar(r, erro={"codigo": "CANCELADO"})
        await self.sio.emit("assistant:cancelar", {"requestId": request_id, "motivo": motivo},
                            to=self.agente_sid, namespace=NS)


def _recursos_validos(rec: Any) -> bool:
    """`hello.recursos` opcional (§3.4): lista de até 8 nomes ^[a-z_]{1,32}$."""
    return rec is None or (isinstance(rec, list) and len(rec) <= 8 and
                           all(isinstance(x, str) and re.fullmatch(r"[a-z_]{1,32}", x) for x in rec))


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
