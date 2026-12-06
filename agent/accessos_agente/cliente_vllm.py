"""Cliente do vLLM (API OpenAI /v1/chat/completions) com streaming, só biblioteca padrão.

- Streaming SSE: o texto chega em `ao_texto(delta)` assim que o modelo gera;
  chamadas de ferramenta são montadas a partir dos deltas por `index`.
- Timeouts: conexão, ociosidade (nenhum byte do servidor por N s) e prazo
  absoluto (`prazo`, em time.monotonic()). Ociosidade e prazo são checados a cada
  leitura; o socket recebe o menor dos dois como timeout.
- Cancelamento: `cancelado()` é consultado a cada pedaço; ao cancelar, a conexão
  é fechada e o vLLM aborta a geração.
"""

from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

_RE_CALL_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class ErroModelo(Exception):
    """codigo: INDISPONIVEL | TEMPO_ESGOTADO | CANCELADO | RESPOSTA_INVALIDA | CONTEXTO_LONGO"""

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(f"{codigo}: {mensagem}")
        self.codigo = codigo
        self.mensagem = mensagem


@dataclass
class RespostaModelo:
    conteudo: str
    tool_calls: List[dict]
    finish_reason: Optional[str]
    uso: Dict[str, int] = field(default_factory=dict)
    ttft_s: Optional[float] = None       # tempo até o 1º pedaço com conteúdo ou chamada
    duracao_s: float = 0.0


class ClienteVLLM:
    def __init__(self, url: str, modelo: str, chave: str = "", *, max_tokens: int = 1024,
                 temperatura: float = 0.0, timeout_conexao_s: float = 5.0, timeout_ocioso_s: float = 60.0):
        self.url = url.rstrip("/")
        self.modelo = modelo
        self._chave = chave
        self.max_tokens = max_tokens
        self.temperatura = temperatura
        self.timeout_conexao_s = timeout_conexao_s
        self.timeout_ocioso_s = timeout_ocioso_s

    @classmethod
    def da_config(cls, cfg) -> "ClienteVLLM":
        return cls(cfg.vllm_url, cfg.modelo, cfg.vllm_chave, max_tokens=cfg.max_tokens, temperatura=cfg.temperatura,
                   timeout_conexao_s=cfg.timeout_conexao_s, timeout_ocioso_s=cfg.timeout_ocioso_s)

    # ------------------------------------------------------------------
    def _cabecalhos(self) -> dict:
        cab = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self._chave:
            cab["Authorization"] = "Bearer " + self._chave
        return cab

    def _abrir(self, caminho: str, corpo: Optional[dict], timeout: float):
        dados = None if corpo is None else json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url + caminho, data=dados, headers=self._cabecalhos())
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            detalhe = e.read(800).decode("utf-8", "replace")
            if e.code == 400 and ("maximum context length" in detalhe or "input_tokens" in detalhe):
                raise ErroModelo("CONTEXTO_LONGO", f"HTTP 400 em {caminho}: contexto acima do limite do modelo")
            cod = "INDISPONIVEL" if e.code in (404, 429) or e.code >= 500 else "RESPOSTA_INVALIDA"
            raise ErroModelo(cod, f"HTTP {e.code} em {caminho}: {detalhe}")
        except (socket.timeout, TimeoutError):
            raise ErroModelo("TEMPO_ESGOTADO", f"sem resposta do vLLM em {timeout:.0f}s")
        except (urllib.error.URLError, OSError) as e:
            raise ErroModelo("INDISPONIVEL", f"falha de conexão com o vLLM: {getattr(e, 'reason', e)}")

    def modelos(self) -> List[dict]:
        with self._abrir("/models", None, self.timeout_conexao_s + 5) as r:
            try:
                return json.load(r).get("data", [])
            except (json.JSONDecodeError, AttributeError):
                raise ErroModelo("RESPOSTA_INVALIDA", "/models não devolveu JSON")

    def saude(self) -> dict:
        """{'pronto': bool, 'modelo': ..., 'parent': ..., 'motivo': ...}; nunca levanta."""
        try:
            ids = {m.get("id"): m for m in self.modelos()}
        except ErroModelo as e:
            return {"pronto": False, "modelo": self.modelo, "motivo": e.codigo, "detalhe": e.mensagem}
        if self.modelo not in ids:
            return {"pronto": False, "modelo": self.modelo, "motivo": "MODELO_AUSENTE",
                    "detalhe": f"modelos servidos: {sorted(ids)}"}
        return {"pronto": True, "modelo": self.modelo, "parent": ids[self.modelo].get("parent")}

    # ------------------------------------------------------------------
    def completar(self, mensagens: List[dict], tools: list, *, tool_choice: str = "auto",
                  ao_texto: Optional[Callable[[str], None]] = None,
                  ao_tool: Optional[Callable[[], None]] = None,
                  cancelado: Optional[Callable[[], bool]] = None,
                  prazo: Optional[float] = None,
                  cache_salt: Optional[str] = None) -> RespostaModelo:
        corpo = {
            "model": self.modelo, "messages": mensagens, "tools": tools, "tool_choice": tool_choice,
            "temperature": self.temperatura, "max_tokens": self.max_tokens, "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if cache_salt:
            corpo["cache_salt"] = cache_salt  # partição do prefix cache por tenant (PLANO §3.3.6)
        t0 = time.monotonic()

        def restante() -> float:
            return float("inf") if prazo is None else prazo - time.monotonic()

        if restante() <= 0:
            raise ErroModelo("TEMPO_ESGOTADO", "prazo da pergunta esgotado antes de chamar o modelo")
        resp = self._abrir("/chat/completions", corpo, min(self.timeout_conexao_s + self.timeout_ocioso_s, restante()))
        conteudo: List[str] = []
        chamadas: Dict[int, dict] = {}
        finish, uso, ttft = None, {}, None
        try:
            while True:
                if cancelado is not None and cancelado():
                    raise ErroModelo("CANCELADO", "pergunta cancelada")
                r = restante()
                if r <= 0:
                    raise ErroModelo("TEMPO_ESGOTADO", "prazo da pergunta esgotado durante a geração")
                _ajustar_timeout(resp, min(self.timeout_ocioso_s, r))
                try:
                    linha = resp.readline()
                except (socket.timeout, TimeoutError):
                    raise ErroModelo("TEMPO_ESGOTADO", f"vLLM ficou {min(self.timeout_ocioso_s, r):.0f}s sem enviar dados")
                except OSError as e:
                    raise ErroModelo("INDISPONIVEL", f"conexão com o vLLM caiu: {e}")
                if not linha:
                    break  # fim do corpo sem [DONE]
                linha = linha.strip()
                if not linha.startswith(b"data:"):
                    continue
                dado = linha[5:].strip()
                if dado == b"[DONE]":
                    break
                try:
                    ev = json.loads(dado)
                except json.JSONDecodeError:
                    raise ErroModelo("RESPOSTA_INVALIDA", f"pedaço SSE não é JSON: {dado[:200]!r}")
                if ev.get("usage"):
                    uso = {k: v for k, v in ev["usage"].items() if isinstance(v, int)}
                if "error" in ev or ev.get("object") == "error":
                    raise ErroModelo("INDISPONIVEL", f"erro do vLLM: {str(ev.get('error') or ev)[:300]}")
                for ch in ev.get("choices") or []:
                    delta = ch.get("delta") or {}
                    texto = delta.get("content")
                    if texto:
                        if ttft is None:
                            ttft = time.monotonic() - t0
                        conteudo.append(texto)
                        if ao_texto is not None:
                            ao_texto(texto)
                    for tc in delta.get("tool_calls") or []:
                        if ttft is None:
                            ttft = time.monotonic() - t0
                        if not chamadas and ao_tool is not None:
                            ao_tool()
                        i = tc.get("index", 0)
                        atual = chamadas.setdefault(i, {"id": None, "type": "function",
                                                        "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            atual["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            atual["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            atual["function"]["arguments"] += fn["arguments"]
                    if ch.get("finish_reason"):
                        finish = ch["finish_reason"]
        finally:
            resp.close()
        tcs, vistos = [], set()
        for i in sorted(chamadas):
            c = chamadas[i]
            # callId do protocolo: ^[A-Za-z0-9_.:-]{1,64}$ e único no pedido.
            if not c["id"] or not _RE_CALL_ID.fullmatch(c["id"]) or c["id"] in vistos:
                c["id"] = f"call-{uuid.uuid4().hex[:24]}"
            vistos.add(c["id"])
            tcs.append(c)
        return RespostaModelo("".join(conteudo), tcs, finish, uso, ttft, time.monotonic() - t0)


def _ajustar_timeout(resp, segundos: float) -> None:
    """Muda o timeout do socket da resposta em andamento (urllib não expõe isso)."""
    try:
        sock = resp.fp.raw._sock  # http.client.HTTPResponse -> SocketIO -> socket
    except AttributeError:
        return
    try:
        sock.settimeout(max(0.05, segundos))
    except OSError:
        pass
