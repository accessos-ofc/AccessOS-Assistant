"""Transporte do agente com o backend do AccessOS (docs/PROTOCOLO_AGENTE.md §1.1, §3.4–§3.7, §8).

Conexão de SAÍDA Socket.IO para `${ASSISTANT_BACKEND_URL}/assistant` com
`auth: {token}`, só websocket, reconexão com backoff (1 s → 30 s). Depois de cada
conexão: `assistant:agent:hello` (hashes de shared/), heartbeat a cada 10 s e
saúde do vLLM a cada 30 s.

Cada `assistant:pergunta` aceito roda `orquestrador.responder()` numa thread; as
ferramentas vão por `assistant:tool:call` (ack) e voltam por
`assistant:tool:result`; o texto sai em `assistant:resposta:delta` agrupado
(~40 caracteres ou 100 ms) e termina em `assistant:resposta` ou `assistant:erro`.

Rodada 4 (recursos do `hello`, §3.4): com `ferramentas`, só os schemas da lista
`assistant:pergunta.ferramentas` vão ao modelo (§3.10); com `ajuda`, `consultar_ajuda`
roda no agente e é relatada com `assistant:tool:local`, e a resposta leva `link_ajuda`
(§3.9). Um recurso só vale quando aparece no hello **e** no ack.

Voz, fase 1 (§11): com STT_HABILITADO=1, o agente confere o health do servidor de STT
(unix socket) antes de cada hello e só declara `voz` se ele respondeu. Com `voz` nos
dois lados, cada `assistant:voice:audio` vira uma transcrição (até STT_MAX_SIMULTANEAS ao
mesmo tempo e STT_FILA esperando; prazo STT_TIMEOUT_S) devolvida em
`assistant:voice:transcript` ou `assistant:voice:error`. STT caído = STT_INDISPONIVEL.

Log: só os 8 primeiros caracteres do requestId, nomes de ferramenta, tempos e
códigos. Nunca pergunta, argumentos, resultados ou resposta (§3.7.7), nem áudio
ou texto transcrito (§11.5).
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import socketio

from . import VERSAO_AGENTE
from .ajuda import contexto_do_pedido, ler_ajuda_do_pedido
from .ajuda.corpus import carregar_corpus
from .cliente_vllm import ClienteVLLM
from .config import Config, base_wiki, dominio_apps
from .contrato import ContextoSessao, Contrato
from .executor import MSG_TEMPO_FERRAMENTA, ChamadaFerramenta, ErroExecutor, com_ajuda, resultado_erro
from .orquestrador import CODIGOS_SEM_EVENTO, Eventos, responder
from .voz import AUDIO_INVALIDO, MAX_AUDIO_BYTES, STT_INDISPONIVEL, STT_TIMEOUT, ErroVoz, normalizar_mime
from .voz.cliente import ClienteSTT

NS = "/assistant"
log = logging.getLogger("accessos_agente")

_RE_REQUEST_ID = re.compile(r"[0-9a-f]{32}")
_RE_PARTICAO = re.compile(r"[0-9a-f]{8,128}")
MAX_ARGUMENTOS_BYTES = 4096
MAX_DELTAS_CHARS = 8000
DELTA_CHARS = 40
DELTA_MS = 0.1
ACK_TIMEOUT_S = 5.0
RECURSOS = ("ferramentas", "ajuda", "voz")  # recursos do protocolo que este agente entende (§3.4)
_RE_VOZ_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_RE_WIKIA_REF = re.compile(r"[0-9a-f]{7,40}")
MSG_CHAMADA_INVALIDA = "Chamada inválida: ferramenta desconhecida ou argumentos grandes demais."


class HelloRecusado(Exception):
    pass


def _rid(request_id: str) -> str:
    return (request_id or "")[:8]


def validar_pergunta(d: Any) -> Optional[str]:
    """None se o payload de assistant:pergunta (§3.5) é válido; senão o motivo (só para log)."""
    if not isinstance(d, dict):
        return "payload não é objeto"
    # `ferramentas` e `ajuda` (rodada 4) são opcionais: inválidos valem como ausentes, nunca recusam.
    campos = {"requestId", "mensagens", "agora", "timezone", "site", "usuario", "particao_cache", "prazo_em",
              "ferramentas", "ajuda"}
    if set(d) - campos:
        return "campo extra"
    if not isinstance(d.get("requestId"), str) or not _RE_REQUEST_ID.fullmatch(d["requestId"]):
        return "requestId"
    m = d.get("mensagens")
    if not isinstance(m, list) or not m or not isinstance(m[-1], dict) or m[-1].get("role") != "user" \
            or not isinstance(m[-1].get("content"), str) or not m[-1]["content"].strip():
        return "mensagens"
    for chave in ("agora", "timezone", "prazo_em"):
        if not isinstance(d.get(chave), str) or not d[chave] or len(d[chave]) > 64:
            return chave
    try:
        if datetime.fromisoformat(d["agora"].replace("Z", "+00:00")).tzinfo is None:
            return "agora sem fuso"
        datetime.fromisoformat(d["prazo_em"].replace("Z", "+00:00"))
    except ValueError:
        return "data"
    s = d.get("site")
    if not isinstance(s, dict) or not isinstance(s.get("id"), int) or isinstance(s.get("id"), bool) \
            or not isinstance(s.get("nome"), str):
        return "site"
    u = d.get("usuario")
    if not isinstance(u, dict) or not isinstance(u.get("nome"), str) or not isinstance(u.get("papel"), str):
        return "usuario"
    p = d.get("particao_cache")
    if p is not None and (not isinstance(p, str) or not _RE_PARTICAO.fullmatch(p)):
        return "particao_cache"
    return None


def validar_audio(d: Any) -> Optional[str]:
    """None se o payload de assistant:voice:audio (§11.3) é válido; senão o motivo (só para log)."""
    if not isinstance(d, dict):
        return "payload não é objeto"
    if set(d) != {"requestId", "mime", "data"}:
        return "campos"
    if not isinstance(d.get("requestId"), str) or not _RE_VOZ_ID.fullmatch(d["requestId"]):
        return "requestId"
    if normalizar_mime(d.get("mime")) is None:
        return "mime"
    dados = d.get("data")
    if not isinstance(dados, (bytes, bytearray, memoryview)):
        return "data não é binário"
    if not 0 < len(dados) <= MAX_AUDIO_BYTES:
        return "tamanho"
    return None


def _prazo_monotonic(prazo_em: str, teto_s: float) -> float:
    """Converte prazo_em (ISO UTC) para time.monotonic(), limitado a [1 s, teto_s] a partir de agora."""
    try:
        fim = datetime.fromisoformat(prazo_em.replace("Z", "+00:00"))
        if fim.tzinfo is None:
            fim = fim.replace(tzinfo=timezone.utc)
        restante = (fim - datetime.now(timezone.utc)).total_seconds()
    except ValueError:
        restante = teto_s
    return time.monotonic() + max(1.0, min(restante, teto_s))


@dataclass
class Pedido:
    request_id: str
    cancelado: bool = False
    seq: int = 0
    chars_deltas: int = 0
    fila: "asyncio.Queue" = field(default_factory=asyncio.Queue)
    futuros: Dict[str, "asyncio.Future"] = field(default_factory=dict)
    envio: Optional["asyncio.Task"] = None
    t0: float = field(default_factory=time.monotonic)


class Agente:
    def __init__(self, cfg: Config, contrato: Contrato, cliente: Optional[ClienteVLLM] = None,
                 http_session=None):
        self.cfg = cfg
        self.contrato = contrato
        self.cliente = cliente or ClienteVLLM.da_config(cfg)
        self._http_session = http_session
        self.sio = socketio.AsyncClient(reconnection=True, reconnection_delay=1, reconnection_delay_max=30,
                                        randomization_factor=0.5, logger=False, engineio_logger=False,
                                        http_session=http_session)
        self.pedidos: Dict[str, Pedido] = {}
        self.pronto = asyncio.Event()
        self.limites: Dict[str, Any] = {}
        self.modelo_ok = False
        self.recursos: frozenset = frozenset()          # aceitos nos dois lados (hello ∩ ack)
        self.ajuda_base_url = cfg.wiki_base_url
        self.ajuda_dominio = cfg.apps_dominio
        self.corpus_ajuda, motivo = carregar_corpus(cfg.shared_dir / "ajuda")
        if motivo:
            log.error("ajuda indisponível: %s (consultar_ajuda vai responder INDISPONIVEL)", motivo)
        # Voz (§11): cliente do STT só com STT_HABILITADO=1 e um socket configurado.
        self.stt: Optional[ClienteSTT] = ClienteSTT(cfg.stt_socket) if cfg.stt_habilitado and cfg.stt_socket \
            else None
        if cfg.stt_habilitado and not cfg.stt_socket:
            log.error("STT_HABILITADO=1 sem STT_SOCKET nem ASSISTANT_DATA_DIR: voz desligada")
        self.stt_ok = False
        self._recursos_hello: List[str] = []
        self._voz: Dict[str, asyncio.Task] = {}
        self._voz_sem = asyncio.Semaphore(cfg.stt_simultaneas)
        self.fatal: Optional[str] = None
        self._parar = asyncio.Event()
        self._tarefas: List[asyncio.Task] = []
        self._registrar()

    # ------------------------------------------------------------------ eventos
    def _registrar(self) -> None:
        self.sio.on("connect", self._ao_conectar, namespace=NS)
        self.sio.on("disconnect", self._ao_desconectar, namespace=NS)
        self.sio.on("assistant:pergunta", self._ao_pergunta, namespace=NS)
        self.sio.on("assistant:tool:result", self._ao_tool_result, namespace=NS)
        self.sio.on("assistant:cancelar", self._ao_cancelar, namespace=NS)
        self.sio.on("assistant:voice:audio", self._ao_voz_audio, namespace=NS)

    async def _ao_conectar(self) -> None:
        log.info("conectado a %s; enviando hello", NS)
        asyncio.get_running_loop().create_task(self._hello())

    async def _ao_desconectar(self, *motivo) -> None:
        self.pronto.clear()
        n = len(self.pedidos)
        for p in list(self.pedidos.values()):
            self._cancelar_pedido(p, "DESCONECTADO")
        nv = self._cancelar_voz()
        log.warning("desconectado de %s (%d pedido(s) e %d transcrição(ões) em andamento descartados)", NS, n, nv)

    async def _hello(self) -> None:
        if self.stt is not None:
            await self._conferir_stt()
        self._recursos_hello = ["ferramentas", "ajuda"] + (["voz"] if self.stt_ok else [])
        corpo = {"versao_agente": VERSAO_AGENTE, "contrato": self.contrato.hashes_hello(),
                 "modelo": self.cfg.modelo, "max_concorrencia": self.cfg.concorrencia,
                 "recursos": list(self._recursos_hello)}
        if self.corpus_ajuda is not None and _RE_WIKIA_REF.fullmatch(self.corpus_ajuda.wikia_ref or ""):
            corpo["ajuda"] = {"sha256": self.corpus_ajuda.sha256, "wikia_ref": self.corpus_ajuda.wikia_ref}
        try:
            ack = await self.sio.call("assistant:agent:hello", corpo, namespace=NS, timeout=ACK_TIMEOUT_S)
        except (socketio.exceptions.TimeoutError, socketio.exceptions.BadNamespaceError,
                socketio.exceptions.DisconnectedError) as e:
            log.warning("hello sem resposta (%s); o backend vai desconectar e a reconexão tenta de novo",
                        type(e).__name__)
            return
        if isinstance(ack, dict) and ack.get("ok") is True:
            self.limites = ack.get("limites") or {}
            self._ler_recursos(ack)
            self.pronto.set()
            log.info("hello aceito: limites=%s recursos=%s", self.limites, sorted(self.recursos))
            return
        motivo = ack.get("motivo") if isinstance(ack, dict) else "RESPOSTA_INVALIDA"
        self.fatal = f"hello recusado: {motivo}"
        log.error("%s (contrato do agente: %s). O agente vai parar.", self.fatal, self.contrato.hashes_hello())
        self._parar.set()

    def _ler_recursos(self, ack: dict) -> None:
        """Recursos que valem: os do hello que voltaram no ack. Backend antigo (sem `recursos`) = nenhum."""
        aceitos = ack.get("recursos")
        self.recursos = frozenset(r for r in aceitos if r in RECURSOS and r in self._recursos_hello) \
            if isinstance(aceitos, list) else frozenset()
        self.ajuda_base_url, self.ajuda_dominio = self.cfg.wiki_base_url, self.cfg.apps_dominio
        ajuda = ack.get("ajuda")
        if "ajuda" in self.recursos and isinstance(ajuda, dict):
            try:
                self.ajuda_base_url = base_wiki(str(ajuda.get("base_url") or ""))
            except ValueError:
                log.warning("ack.ajuda.base_url inválida; usando ASSISTANT_WIKI_BASE_URL")
            try:
                self.ajuda_dominio = dominio_apps(str(ajuda.get("dominio") or ""))
            except ValueError:
                log.warning("ack.ajuda.dominio inválido; usando ASSISTANT_APPS_DOMINIO")

    async def _ao_pergunta(self, dados) -> dict:
        motivo = validar_pergunta(dados)
        if motivo is not None:
            log.warning("pergunta recusada: PAYLOAD_INVALIDO (%s)", motivo)
            return {"aceito": False, "motivo": "PAYLOAD_INVALIDO"}
        rid = dados["requestId"]
        if not self.pronto.is_set() or len(self.pedidos) >= self.cfg.concorrencia or rid in self.pedidos:
            log.warning("pergunta %s recusada: OCUPADO (%d em andamento)", _rid(rid), len(self.pedidos))
            return {"aceito": False, "motivo": "OCUPADO"}
        p = Pedido(rid)
        self.pedidos[rid] = p
        p.envio = asyncio.get_running_loop().create_task(self._enviar_deltas(p))
        asyncio.get_running_loop().create_task(self._processar(p, dados))
        return {"aceito": True}

    async def _ao_tool_result(self, dados) -> None:
        if not isinstance(dados, dict):
            return
        p = self.pedidos.get(dados.get("requestId"))
        fut = p.futuros.get(dados.get("callId")) if p else None
        if fut is None or fut.done():
            return
        res = dados.get("resultado")
        fut.set_result(res if isinstance(res, dict) else None)

    async def _ao_cancelar(self, dados) -> None:
        if not isinstance(dados, dict):
            return
        p = self.pedidos.get(dados.get("requestId"))
        if p is not None:
            log.info("pedido %s cancelado pelo backend: %s", _rid(p.request_id), dados.get("motivo"))
            self._cancelar_pedido(p, "CANCELADO")

    def _cancelar_pedido(self, p: Pedido, codigo: str) -> None:
        p.cancelado = True
        for f in p.futuros.values():
            if not f.done():
                f.set_exception(ErroExecutor(codigo, "pedido encerrado"))

    # ------------------------------------------------------------------ voz (§11)
    async def _conferir_stt(self) -> bool:
        anterior = self.stt_ok
        s = await self.stt.saude() if self.stt is not None else None
        self.stt_ok = s is not None
        if self.stt_ok != anterior:
            if self.stt_ok:
                log.info("STT ok (modelo %s em %s)%s", s.get("modelo"), s.get("device"),
                         "" if "voz" in self.recursos or not self.pronto.is_set()
                         else "; a voz entra no próximo hello (reconexão ou subir_agente.sh --recriar)")
            else:
                log.warning("STT indisponível: áudio recebido vai responder %s", STT_INDISPONIVEL)
        return self.stt_ok

    async def _ao_voz_audio(self, dados) -> None:
        """assistant:voice:audio (§11.3). Sem ack: a resposta é transcript ou error, com o mesmo requestId."""
        rid = dados.get("requestId") if isinstance(dados, dict) else None
        if "voz" not in self.recursos:
            log.warning("voice:audio %s descartado: recurso voz não negociado",
                        _rid(rid if isinstance(rid, str) else ""))
            return
        if not isinstance(rid, str) or not _RE_VOZ_ID.fullmatch(rid):
            log.warning("voice:audio descartado: requestId inválido")
            return
        if rid in self._voz:
            log.warning("voice:audio %s descartado: requestId repetido", _rid(rid))
            return
        motivo = validar_audio(dados)
        if motivo is not None:
            log.warning("voz %s: %s (%s)", _rid(rid), AUDIO_INVALIDO, motivo)
            await self._emitir_voz("assistant:voice:error", {"requestId": rid, "codigo": AUDIO_INVALIDO})
            return
        if not self.stt_ok:
            log.warning("voz %s: %s (STT fora do ar)", _rid(rid), STT_INDISPONIVEL)
            await self._emitir_voz("assistant:voice:error", {"requestId": rid, "codigo": STT_INDISPONIVEL})
            return
        if len(self._voz) >= self.cfg.stt_simultaneas + self.cfg.stt_fila:
            log.warning("voz %s: %s (fila cheia: %d)", _rid(rid), STT_INDISPONIVEL, len(self._voz))
            await self._emitir_voz("assistant:voice:error", {"requestId": rid, "codigo": STT_INDISPONIVEL})
            return
        audio, mime = dados.pop("data"), dados["mime"]
        self._voz[rid] = asyncio.get_running_loop().create_task(self._transcrever(rid, mime, audio))

    async def _transcrever(self, rid: str, mime: str, audio) -> None:
        t0 = time.monotonic()
        n = len(audio)
        try:
            try:
                texto = await asyncio.wait_for(self._transcrever_na_fila(mime, audio), self.cfg.stt_timeout_s)
            except asyncio.TimeoutError:
                raise ErroVoz(STT_TIMEOUT, "prazo do agente") from None
            finally:
                audio = None  # o áudio não fica referenciado depois da transcrição
            await self._emitir_voz("assistant:voice:transcript", {"requestId": rid, "texto": texto})
            log.info("voz %s ok em %.2fs (%d bytes, %s)", _rid(rid), time.monotonic() - t0, n, normalizar_mime(mime))
        except ErroVoz as e:
            log.warning("voz %s: %s em %.2fs (%d bytes)", _rid(rid), e.codigo, time.monotonic() - t0, n)
            await self._emitir_voz("assistant:voice:error", {"requestId": rid, "codigo": e.codigo})
            if e.codigo == STT_INDISPONIVEL and self.stt is not None:
                await self._conferir_stt()  # caiu ou só fila cheia? o health decide
        except asyncio.CancelledError:
            log.info("voz %s descartada (conexão encerrada)", _rid(rid))
            raise
        except Exception as e:  # noqa: BLE001 — nunca derrubar o agente; nunca logar conteúdo
            log.error("voz %s: falha interna (%s)", _rid(rid), type(e).__name__)
            await self._emitir_voz("assistant:voice:error", {"requestId": rid, "codigo": STT_INDISPONIVEL})
        finally:
            self._voz.pop(rid, None)

    async def _transcrever_na_fila(self, mime: str, audio) -> str:
        async with self._voz_sem:
            # O prazo do cliente é folgado: quem corta é o wait_for de _transcrever (STT_TIMEOUT_S).
            return await self.stt.transcrever(audio, mime, timeout_s=self.cfg.stt_timeout_s + 5)

    async def _emitir_voz(self, evento: str, corpo: dict) -> None:
        if not self.sio.connected:
            return
        try:
            await self.sio.emit(evento, corpo, namespace=NS)
        except (socketio.exceptions.BadNamespaceError, socketio.exceptions.DisconnectedError):
            log.warning("%s %s não enviado (desconectado)", evento, _rid(corpo.get("requestId", "")))

    def _cancelar_voz(self) -> int:
        n = 0
        for t in list(self._voz.values()):
            if not t.done():
                t.cancel()
                n += 1
        self._voz.clear()
        return n

    # ------------------------------------------------------------------ pedido
    async def _processar(self, p: Pedido, dados: dict) -> None:
        loop = asyncio.get_running_loop()
        ctx = ContextoSessao(agora=dados["agora"], site=dados["site"]["nome"], usuario_nome=dados["usuario"]["nome"],
                             usuario_papel=dados["usuario"]["papel"], timezone=dados["timezone"])
        prazo = _prazo_monotonic(dados["prazo_em"], self.cfg.prazo_total_s)
        executor = _ExecutorSocket(self, p, loop)
        ferramentas = None
        if "ferramentas" in self.recursos:
            ferramentas = self.contrato.ferramentas_do_pedido(dados.get("ferramentas"))
            if ferramentas is None and "ferramentas" in dados:
                log.warning("pedido %s: lista de ferramentas inválida; usando todas", _rid(p.request_id))
        com_link_ajuda = "ajuda" in self.recursos
        if com_link_ajuda:
            ctx_ajuda = contexto_do_pedido(ler_ajuda_do_pedido(dados.get("ajuda")), dados["site"],
                                           self.ajuda_base_url, self.ajuda_dominio)
            executor = com_ajuda(executor, self.cfg.shared_dir, self.contrato, ctx_ajuda, relatar=executor.relatar,
                                 max_chamadas=int(self.limites.get("max_ferramentas") or 6),
                                 max_argumentos_bytes=MAX_ARGUMENTOS_BYTES)

        def delta(texto: str) -> None:
            loop.call_soon_threadsafe(p.fila.put_nowait, ("delta", texto))

        def descartar() -> None:
            loop.call_soon_threadsafe(p.fila.put_nowait, ("descartar", ""))

        ev = Eventos(ao_delta=delta, ao_descartar=descartar)
        try:
            r = await asyncio.to_thread(
                responder, dados["mensagens"], ctx, executor, cfg=self.cfg, contrato=self.contrato,
                cliente=self.cliente, eventos=ev, cancelado=lambda: p.cancelado, prazo_abs=prazo,
                cache_salt=dados.get("particao_cache"), ferramentas=ferramentas)
        except Exception as e:  # nunca derrubar o agente por um pedido
            log.exception("pedido %s: falha interna (%s)", _rid(p.request_id), type(e).__name__)
            r = None
        try:
            await p.fila.join()  # todo delta enfileirado sai antes do fim
            if p.cancelado:
                return
            nomes = ",".join(c.nome for c in r.chamadas) if r else ""
            if r is not None and r.ok:
                corpo = {"requestId": p.request_id, "texto": r.texto, "fontes": r.fontes, "link_tela": r.link_tela}
                if com_link_ajuda:
                    corpo["link_ajuda"] = r.link_ajuda
                ack = await self._call("assistant:resposta", corpo)
                log.info("pedido %s ok em %.1fs: %d passo(s), ferramentas=[%s] de %s, 1º texto em %s, "
                         "rótulos fora da ajuda=%d, ack=%s",
                         _rid(p.request_id), r.duracao_s, r.passos, nomes,
                         r.ferramentas_oferecidas if r.ferramentas_oferecidas is not None else "todas",
                         f"{r.ttft_final_s:.1f}s" if r.ttft_final_s is not None else "-", r.rotulos_inventados,
                         (ack or {}).get("ok") if isinstance(ack, dict) else ack)
                return
            codigo = r.erro["codigo"] if r is not None else "FALHA_INTERNA"
            interna = r.erro.get("mensagem_interna", "") if r is not None else "exceção no orquestrador"
            if codigo in CODIGOS_SEM_EVENTO:
                log.info("pedido %s encerrado sem evento: %s", _rid(p.request_id), codigo)
                return
            await self._call("assistant:erro", {"requestId": p.request_id, "codigo": codigo,
                                                "mensagem_interna": interna[:200]})
            log.warning("pedido %s erro %s após %.1fs, ferramentas=[%s]", _rid(p.request_id), codigo,
                        time.monotonic() - p.t0, nomes)
        finally:
            if p.envio is not None:
                p.envio.cancel()
            self.pedidos.pop(p.request_id, None)

    async def _call(self, evento: str, dados: dict):
        try:
            return await self.sio.call(evento, dados, namespace=NS, timeout=ACK_TIMEOUT_S)
        except (socketio.exceptions.TimeoutError, socketio.exceptions.BadNamespaceError,
                socketio.exceptions.DisconnectedError) as e:
            log.warning("%s sem ack (%s)", evento, type(e).__name__)
            return None

    async def _enviar_deltas(self, p: Pedido) -> None:
        """Agrupa deltas (~40 caracteres ou 100 ms) e preserva a ordem com 'descartar'."""
        buf = ""
        while True:
            op, texto = await p.fila.get()
            try:
                if op == "descartar":
                    buf = ""
                    await self._emitir_delta(p, "", True)
                    continue
                buf += texto
                limite = time.monotonic() + DELTA_MS
                while len(buf) < DELTA_CHARS:
                    falta = limite - time.monotonic()
                    if falta <= 0:
                        break
                    try:
                        op2, t2 = await asyncio.wait_for(p.fila.get(), falta)
                    except asyncio.TimeoutError:
                        break
                    p.fila.task_done()
                    if op2 == "descartar":
                        buf = ""
                        await self._emitir_delta(p, "", True)
                        break
                    buf += t2
                if buf:
                    await self._emitir_delta(p, buf, False)
                    buf = ""
            finally:
                p.fila.task_done()

    async def _emitir_delta(self, p: Pedido, texto: str, descartar: bool) -> None:
        if p.cancelado or not self.sio.connected:
            return
        if not descartar:
            if p.chars_deltas + len(texto) > MAX_DELTAS_CHARS:
                return  # a resposta final (≤ 4.000) continua valendo
            p.chars_deltas += len(texto)
        p.seq += 1
        corpo = {"requestId": p.request_id, "seq": p.seq, "texto": texto}
        if descartar:
            corpo["descartar"] = True
        await self.sio.emit("assistant:resposta:delta", corpo, namespace=NS)

    async def executar_lote(self, p: Pedido, lote: List[ChamadaFerramenta], timeout_s: float) -> List[dict]:
        await p.fila.join()  # 'descartar' do passo sai antes da chamada de ferramenta
        resultados: List[Optional[dict]] = [None] * len(lote)
        enviados: List[int] = []
        for i, c in enumerate(lote):
            if p.cancelado:
                raise ErroExecutor("CANCELADO", "pedido cancelado")
            if c.nome not in self.contrato.nomes or len(c.argumentos.encode("utf-8")) > MAX_ARGUMENTOS_BYTES:
                resultados[i] = resultado_erro(c.nome, "PARAMETRO_INVALIDO", MSG_CHAMADA_INVALIDA)
                continue
            fut = asyncio.get_running_loop().create_future()
            p.futuros[c.call_id] = fut
            ack = await self._call("assistant:tool:call", {"requestId": p.request_id, "callId": c.call_id,
                                                           "nome": c.nome, "argumentos": c.argumentos})
            if not isinstance(ack, dict):
                raise ErroExecutor("DESCONECTADO", "tool:call sem ack")
            if ack.get("aceito") is not True:
                cod = ack.get("codigo") or "PAYLOAD_INVALIDO"
                log.warning("pedido %s: tool:call %s recusada: %s", _rid(p.request_id), c.nome, cod)
                raise ErroExecutor(cod, "tool:call recusada")
            enviados.append(i)
        prazo = time.monotonic() + timeout_s
        for i in enviados:
            c = lote[i]
            t0 = time.monotonic()
            try:
                res = await asyncio.wait_for(p.futuros[c.call_id], max(0.01, prazo - time.monotonic()))
            except asyncio.TimeoutError:
                res = resultado_erro(c.nome, "TEMPO_ESGOTADO", MSG_TEMPO_FERRAMENTA)
            resultados[i] = res if isinstance(res, dict) else resultado_erro(
                c.nome, "INDISPONIVEL", "O serviço está indisponível no momento.")
            cod = (resultados[i].get("erro") or {}).get("codigo", "OK") if isinstance(resultados[i], dict) else "?"
            log.info("pedido %s: %s -> %s em %.2fs", _rid(p.request_id), c.nome, cod, time.monotonic() - t0)
        return resultados  # type: ignore[return-value]

    async def relatar_local(self, p: Pedido, c: ChamadaFerramenta, resultado: dict, links: List[str]) -> None:
        """`assistant:tool:local` (§3.9): a chamada já rodou no agente; o backend valida, conta no limite,
        guarda no histórico e na auditoria. Ack recusado encerra o pedido como um tool:call recusado."""
        await p.fila.join()  # 'descartar' do passo sai antes do relato, como em executar_lote
        if p.cancelado:
            raise ErroExecutor("CANCELADO", "pedido cancelado")
        ack = await self._call("assistant:tool:local", {"requestId": p.request_id, "callId": c.call_id,
                                                        "nome": c.nome, "argumentos": c.argumentos,
                                                        "resultado": resultado, "links_ajuda": links})
        if not isinstance(ack, dict):
            raise ErroExecutor("DESCONECTADO", "tool:local sem ack")
        if ack.get("aceito") is not True:
            cod = ack.get("codigo") or "PAYLOAD_INVALIDO"
            log.warning("pedido %s: tool:local %s recusada: %s", _rid(p.request_id), c.nome, cod)
            raise ErroExecutor(cod, "tool:local recusada")

    # ------------------------------------------------------------------ ciclo de vida
    async def _batimento(self) -> None:
        while not self._parar.is_set():
            if self.pronto.is_set():
                try:
                    await self.sio.emit("assistant:agent:heartbeat",
                                        {"em_andamento": len(self.pedidos), "modelo_ok": self.modelo_ok}, namespace=NS)
                except (socketio.exceptions.BadNamespaceError, socketio.exceptions.DisconnectedError):
                    pass
            try:
                await asyncio.wait_for(self._parar.wait(), self.cfg.heartbeat_s)
            except asyncio.TimeoutError:
                pass

    async def _saude_modelo(self) -> None:
        anterior = None
        while not self._parar.is_set():
            s = await asyncio.to_thread(self.cliente.saude)
            self.modelo_ok = bool(s.get("pronto"))
            if self.modelo_ok != anterior:
                log.info("modelo %s: %s", self.cfg.modelo, "ok" if self.modelo_ok else s.get("motivo"))
                anterior = self.modelo_ok
            try:
                await asyncio.wait_for(self._parar.wait(), self.cfg.saude_modelo_s)
            except asyncio.TimeoutError:
                pass

    async def _saude_stt(self) -> None:
        while not self._parar.is_set():
            await self._conferir_stt()
            try:
                await asyncio.wait_for(self._parar.wait(), self.cfg.stt_saude_s)
            except asyncio.TimeoutError:
                pass

    async def conectar(self) -> None:
        """Primeira conexão com backoff (1 s → 30 s); depois a reconexão é do python-socketio."""
        espera = 1.0
        while not self._parar.is_set():
            try:
                await self.sio.connect(self.cfg.backend_url, namespaces=[NS], auth={"token": self.cfg.agente_token},
                                       transports=["websocket"], wait_timeout=10)
                return
            except socketio.exceptions.ConnectionError as e:
                log.warning("sem conexão com o backend (%s); nova tentativa em %.0fs", str(e)[:120], espera)
                try:
                    await asyncio.wait_for(self._parar.wait(), espera)
                except asyncio.TimeoutError:
                    pass
                espera = min(espera * 2, 30.0)

    async def rodar(self) -> int:
        self._tarefas = [asyncio.get_running_loop().create_task(self._saude_modelo()),
                         asyncio.get_running_loop().create_task(self._batimento())]
        if self.stt is not None:
            await self._conferir_stt()  # antes do 1º hello: "voz" só com o STT no ar
            self._tarefas.append(asyncio.get_running_loop().create_task(self._saude_stt()))
        await self.conectar()
        await self._parar.wait()
        await self.encerrar()
        return 3 if self.fatal else 0

    def parar(self) -> None:
        self._parar.set()

    async def encerrar(self) -> None:
        self._parar.set()
        for p in list(self.pedidos.values()):
            self._cancelar_pedido(p, "CANCELADO")
        self._cancelar_voz()
        try:
            await self.sio.disconnect()
        except Exception:  # noqa: BLE001
            pass
        for t in self._tarefas:
            t.cancel()


class _ExecutorSocket:
    """ExecutorDeFerramentas síncrono (thread do orquestrador) sobre o laço asyncio do agente."""

    def __init__(self, agente: Agente, pedido: Pedido, loop: asyncio.AbstractEventLoop):
        self.agente, self.pedido, self.loop = agente, pedido, loop

    def executar_lote(self, chamadas: List[ChamadaFerramenta], timeout_s: float) -> List[dict]:
        fut = asyncio.run_coroutine_threadsafe(self.agente.executar_lote(self.pedido, chamadas, timeout_s), self.loop)
        return fut.result(timeout_s + 2 * ACK_TIMEOUT_S * max(1, len(chamadas)) + 5)

    def relatar(self, chamada: ChamadaFerramenta, resultado: dict, links: List[str]) -> None:
        fut = asyncio.run_coroutine_threadsafe(self.agente.relatar_local(self.pedido, chamada, resultado, links),
                                               self.loop)
        fut.result(2 * ACK_TIMEOUT_S + 5)


def sessao_http_com_ca(ca_file: str):
    """aiohttp.ClientSession com uma CA extra (ASSISTANT_TLS_CA_FILE), para backend com certificado interno."""
    import aiohttp

    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=ca_file)
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ctx))
