"""Ajuda de uso do AccessOS pela Wiki (`consultar_ajuda`), executada no próprio agente.

Desenho: docs/rodada4/design-ajuda.md §7 e PROTOCOLO_AGENTE.md §3.9. Só biblioteca padrão.
"""

from .corpus import CorpusAjuda, ErroCorpus, carregar_corpus
from .ferramenta import NOME, ContextoAjuda, contexto_do_pedido, executar, ler_ajuda_do_pedido
from .links import escolher_link_ajuda, links_do_resultado, rotulos_inventados

__all__ = ["NOME", "ContextoAjuda", "CorpusAjuda", "ErroCorpus", "carregar_corpus", "contexto_do_pedido",
           "escolher_link_ajuda", "executar", "ler_ajuda_do_pedido", "links_do_resultado", "rotulos_inventados"]
