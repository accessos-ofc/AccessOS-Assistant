"""Interface de execução de ferramentas e o executor do backend simulado.

Em produção quem executa as ferramentas é o backend do AccessOS, com a
identidade do dono do pedido (docs/PROTOCOLO_AGENTE.md §3.6 e §4). O agente manda
os argumentos **como o modelo escreveu** (string JSON crua): não interpreta, não
corrige e não valida; o backend faz o parse e a validação contra shared/tools.json
e devolve `PARAMETRO_INVALIDO` no próprio resultado quando for o caso.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from typing import List, Optional, Protocol, runtime_checkable

from .config import RAIZ_REPO


class ErroExecutor(Exception):
    """Recusa ou falha que encerra o pedido (não é erro de negócio, que volta como resultado {erro}).

    codigo: LIMITE_FERRAMENTAS | PEDIDO_DESCONHECIDO | CALL_ID_REPETIDO | PAYLOAD_INVALIDO |
            CANCELADO | DESCONECTADO
    """

    def __init__(self, codigo: str, mensagem: str = ""):
        super().__init__(f"{codigo}: {mensagem}")
        self.codigo = codigo
        self.mensagem = mensagem


@dataclass(frozen=True)
class ChamadaFerramenta:
    call_id: str
    nome: str
    argumentos: str          # function.arguments exatamente como veio do modelo


@runtime_checkable
class ExecutorDeFerramentas(Protocol):
    def executar_lote(self, chamadas: List[ChamadaFerramenta], timeout_s: float) -> List[dict]:
        """Executa as chamadas de um passo (podem rodar em paralelo) e devolve os resultados NA ORDEM
        de `chamadas`, cada um no formato de shared/tool_results.schema.json, inclusive
        `{ferramenta, erro: {codigo, mensagem}}`. Chamada que não responder em `timeout_s` volta como
        resultado TEMPO_ESGOTADO. Levanta ErroExecutor quando o pedido precisa terminar."""
        ...


def resultado_erro(nome: str, codigo: str, mensagem: str) -> dict:
    return {"ferramenta": nome, "erro": {"codigo": codigo, "mensagem": mensagem}}


MSG_TEMPO_FERRAMENTA = "A consulta demorou demais e foi interrompida."


class ExecutorSimulado:
    """Executa no backend simulado de eval/mock_backend (mesmo mundo do eval).

    Como o backend real: recebe a string crua, faz o parse e valida contra tools.json."""

    _trava = threading.Lock()

    def __init__(self, usuario: str = "operador", agora: Optional[str] = None, validar_saida: bool = False,
                 max_chamadas: int = 6):
        eval_dir = str(RAIZ_REPO / "eval")
        if eval_dir not in sys.path:
            sys.path.insert(0, eval_dir)
        from mock_backend import backend_padrao  # noqa: E402  (import tardio: só nos testes)

        with self._trava:
            self.backend = backend_padrao()
        self.usuario = usuario
        self.agora = agora
        self.validar_saida = validar_saida
        self.max_chamadas = max_chamadas
        self.chamadas: List[ChamadaFerramenta] = []

    def executar_lote(self, chamadas: List[ChamadaFerramenta], timeout_s: float) -> List[dict]:
        out = []
        for c in chamadas:
            if len(self.chamadas) >= self.max_chamadas:
                raise ErroExecutor("LIMITE_FERRAMENTAS", f"mais de {self.max_chamadas} chamadas no pedido")
            self.chamadas.append(c)
            out.append(self.backend.executar(c.nome, c.argumentos, self.usuario, self.agora,
                                             validar_saida=self.validar_saida))
        return out
