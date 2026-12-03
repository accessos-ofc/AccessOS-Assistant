"""Servidor HTTP mínimo (http.server) para o backend simulado.

Escuta só em 127.0.0.1. Rotas:

- GET  /saude                -> {"ok": true, "agora": "...", "mundo": {...estatísticas}}
- GET  /ferramentas          -> conteúdo de shared/tools.json
- POST /executar             -> corpo {"ferramenta": "...", "argumentos": {...} | "json", "usuario": "operador",
                                       "agora": "ISO opcional"}; resposta: resultado da ferramenta
- POST /ferramentas/<nome>   -> corpo {"argumentos": ..., "usuario": ...} (atalho)

Serve para testar o agente (agent/) de ponta a ponta sem o AccessOS real.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .ferramentas import backend_padrao, carregar_tools
from .mundo import mundo_padrao


class _Handler(BaseHTTPRequestHandler):
    server_version = "AccessOSMock/1"

    def _responder(self, codigo: int, corpo) -> None:
        dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(dados)))
        self.end_headers()
        self.wfile.write(dados)

    def log_message(self, fmt, *args):  # silencioso por padrão
        if getattr(self.server, "verboso", False):
            super().log_message(fmt, *args)

    def do_GET(self):
        if self.path == "/saude":
            m = mundo_padrao()
            self._responder(200, {"ok": True, "agora": m.agora.isoformat(), "mundo": m.estatisticas()})
        elif self.path == "/ferramentas":
            self._responder(200, carregar_tools())
        else:
            self._responder(404, {"erro": "rota não encontrada"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            corpo = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._responder(400, {"erro": "corpo não é JSON"})
            return
        if self.path == "/executar":
            nome = corpo.get("ferramenta")
        elif self.path.startswith("/ferramentas/"):
            nome = self.path.split("/", 2)[2]
        else:
            self._responder(404, {"erro": "rota não encontrada"})
            return
        res = backend_padrao().executar(nome, corpo.get("argumentos"), corpo.get("usuario"), corpo.get("agora"))
        self._responder(200, res)


def servir(porta: int = 8100, verboso: bool = False) -> None:
    backend_padrao()  # constrói o mundo antes de aceitar conexões
    srv = ThreadingHTTPServer(("127.0.0.1", porta), _Handler)
    srv.verboso = verboso
    print(f"backend simulado em http://127.0.0.1:{porta} (Ctrl+C para parar)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
