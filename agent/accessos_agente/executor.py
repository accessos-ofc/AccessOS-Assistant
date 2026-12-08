"""Interface de execução de ferramentas e o executor do backend simulado.

Em produção quem executa as ferramentas é o backend do AccessOS, com a
identidade do dono do pedido (docs/PROTOCOLO_AGENTE.md §3.6 e §4). O agente manda
os argumentos **como o modelo escreveu** (string JSON crua): não interpreta, não
corrige e não valida; o backend faz o parse e a validação contra shared/tools.json
e devolve `PARAMETRO_INVALIDO` no próprio resultado quando for o caso.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

from .config import RAIZ_REPO

log = logging.getLogger("accessos_agente")


class ErroExecutor(Exception):
    """Recusa ou falha que encerra o pedido (não é erro de negócio, que volta como resultado {erro}).

    codigo: LIMITE_FERRAMENTAS | PEDIDO_DESCONHECIDO | CALL_ID_REPETIDO | PAYLOAD_INVALIDO |
            CANCELADO | DESCONECTADO | FALHA_INTERNA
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


# ----------------------------------------------------------------------
# Ferramentas locais (PROTOCOLO_AGENTE.md §3.9; docs/rodada4/design-ajuda.md §7.2)
# ----------------------------------------------------------------------

FERRAMENTAS_LOCAIS = frozenset({"consultar_ajuda"})

Relator = Callable[[ChamadaFerramenta, dict, List[str]], None]


class ExecutorComLocais:
    """Executa as ferramentas locais no agente e repassa as demais ao executor remoto.

    O lote é percorrido **na ordem** e cortado em trechos contínuos: cada trecho remoto vai inteiro
    para `remoto.executar_lote`; cada chamada local roda na hora e é relatada com
    `relatar(chamada, resultado, links_ajuda)` (`assistant:tool:local`) antes de o lote seguir.
    Assim o histórico do backend, que fica na ordem de chegada, repete a ordem do modelo.

    Chamadas locais contam no limite do pedido: em produção quem conta é o backend (o `relatar`
    levanta ErroExecutor com o código do ack); sem `relatar` (eval, CLI), conta aqui, junto com as
    chamadas remotas registradas em `remoto.chamadas` quando o executor remoto as expõe.
    """

    def __init__(self, remoto: ExecutorDeFerramentas, ctx_ajuda, relatar: Optional[Relator] = None, *,
                 corpus=None, parametros: Optional[Dict[str, Any]] = None, max_chamadas: int = 6,
                 max_argumentos_bytes: Optional[int] = None):
        from .ajuda import ferramenta as _ajuda  # import tardio: o núcleo continua leve

        self._ajuda = _ajuda
        self.remoto = remoto
        self.ctx_ajuda = ctx_ajuda
        self.relatar = relatar
        self.corpus = corpus
        self.parametros = parametros or {}
        self.max_chamadas = max_chamadas
        self.max_argumentos_bytes = max_argumentos_bytes
        self.locais: List[ChamadaFerramenta] = []
        self._remotas = 0

    def _contagem(self) -> int:
        registro = getattr(self.remoto, "chamadas", None)
        if isinstance(registro, list):
            return len(registro)
        return self._remotas + len(self.locais)

    def executar_local(self, c: ChamadaFerramenta) -> dict:
        from .ajuda.links import links_do_resultado

        limite = min(self.max_chamadas, getattr(self.remoto, "max_chamadas", self.max_chamadas))
        if self.relatar is None and self._contagem() >= limite:
            raise ErroExecutor("LIMITE_FERRAMENTAS", f"mais de {limite} chamadas no pedido")
        if self.max_argumentos_bytes is not None and len(c.argumentos.encode("utf-8")) > self.max_argumentos_bytes:
            # Como no tool:call (transporte): o backend recusaria o relato; o modelo recebe o erro.
            return resultado_erro(c.nome, "PARAMETRO_INVALIDO",
                                  "Chamada inválida: ferramenta desconhecida ou argumentos grandes demais.")
        t0 = time.monotonic()
        resultado = self._ajuda.executar(c.argumentos, self.ctx_ajuda, self.corpus, self.parametros)
        links = links_do_resultado(resultado, self.corpus, self.ctx_ajuda.base_url)
        log.info("ferramenta local %s -> %s em %.3fs (%s item(ns))", c.nome,
                 (resultado.get("erro") or {}).get("codigo", "OK"), time.monotonic() - t0,
                 len(resultado.get("itens") or []))
        if self.relatar is not None:
            self.relatar(c, resultado, links)
        self.locais.append(c)
        registro = getattr(self.remoto, "chamadas", None)
        if self.relatar is None and isinstance(registro, list):
            registro.append(c)
        return resultado

    def executar_lote(self, chamadas: List[ChamadaFerramenta], timeout_s: float) -> List[dict]:
        prazo = time.monotonic() + timeout_s
        saida: List[dict] = []
        trecho: List[ChamadaFerramenta] = []

        def remotos() -> None:
            if trecho:
                restante = max(0.01, prazo - time.monotonic())
                res = self.remoto.executar_lote(list(trecho), restante)
                if len(res) != len(trecho):
                    raise ErroExecutor("FALHA_INTERNA", "executor remoto devolveu número errado de resultados")
                self._remotas += len(trecho)
                saida.extend(res)
                trecho.clear()

        for c in chamadas:
            if c.nome in FERRAMENTAS_LOCAIS:
                remotos()
                saida.append(self.executar_local(c))
            else:
                trecho.append(c)
        remotos()
        return saida

    def escolher_link_ajuda(self, texto_final: str, resultados: List[dict]) -> Optional[str]:
        from .ajuda.links import escolher_link_ajuda

        return escolher_link_ajuda(texto_final, resultados, self.corpus, self.ctx_ajuda.base_url)

    def rotulos_inventados(self, texto_final: str, resultados: List[dict]) -> int:
        from .ajuda.links import rotulos_inventados

        return rotulos_inventados(texto_final, resultados)


def com_ajuda(remoto: ExecutorDeFerramentas, shared_dir, contrato, ctx_ajuda, relatar: Optional[Relator] = None,
              max_chamadas: int = 6, max_argumentos_bytes: Optional[int] = None) -> ExecutorComLocais:
    """`ExecutorComLocais` com o corpus de `<shared_dir>/ajuda` (carregado uma vez por processo).

    Corpus ausente ou com hash divergente: a ajuda responde INDISPONIVEL (o motivo vai para o log)."""
    from pathlib import Path

    from .ajuda.corpus import carregar_corpus

    corpus, motivo = carregar_corpus(Path(shared_dir) / "ajuda")
    if motivo:
        log.error("ajuda indisponível: %s", motivo)
    parametros = next((t["function"]["parameters"] for t in contrato.tools
                       if t["function"]["name"] == "consultar_ajuda"), {})
    return ExecutorComLocais(remoto, ctx_ajuda, relatar, corpus=corpus, parametros=parametros,
                             max_chamadas=max_chamadas, max_argumentos_bytes=max_argumentos_bytes)
