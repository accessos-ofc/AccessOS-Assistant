"""Link da Wiki da resposta (`link_ajuda`) e a métrica de rótulo inventado (design-ajuda §7.1).

O modelo nunca escreve URL: o agente escolhe um link entre os itens **disponíveis** das ajudas do
pedido e o backend só repassa um link que o agente relatou em `assistant:tool:local.links_ajuda`.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Optional

from .busca import dobrar
from .corpus import CorpusAjuda

MAX_LINKS = 4
_RE_NEGRITO = re.compile(r"\*\*([^*\n]{1,80})\*\*")


def _norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", dobrar(s)))


def _url(base: str, caminho: Optional[str]) -> Optional[str]:
    return None if caminho is None else base.rstrip("/") + caminho


def _sucessos(resultados: Iterable[dict]) -> List[dict]:
    return [r for r in resultados if isinstance(r, dict) and "erro" not in r and isinstance(r.get("itens"), list)]


def links_do_resultado(resultado: dict, corpus: Optional[CorpusAjuda], base: str) -> List[str]:
    """Links que este resultado pode gerar em `link_ajuda` (vão no `assistant:tool:local`)."""
    if corpus is None or not isinstance(resultado, dict) or "erro" in resultado:
        return []
    links: List[str] = []
    if resultado.get("total") == 0:
        links.append(base.rstrip("/") + "/")
    for it in resultado.get("itens") or []:
        if not it.get("disponivel"):
            continue
        u = _url(base, corpus.link_do_documento(it.get("id", "")))
        if u and u not in links:
            links.append(u)
    return links[:MAX_LINKS]


def escolher_link_ajuda(texto_final: str, resultados: Iterable[dict], corpus: Optional[CorpusAjuda],
                        base: str) -> Optional[str]:
    """0. ignora itens indisponíveis; 1. o 1º item cujo título aparece no texto; 2. senão o 1º item;
    glossário → /referencia/glossario; cartão de tela → 1ª seção dele (ou /operacao/pwa#menu);
    todas as ajudas com total 0 → home da Wiki; nenhuma ajuda no pedido → None."""
    ok = _sucessos(resultados)
    if not ok or corpus is None:
        return None
    if all(r.get("total") == 0 for r in ok):
        return base.rstrip("/") + "/"
    itens = [it for r in ok for it in r["itens"] if isinstance(it, dict) and it.get("disponivel")]
    if not itens:
        return None
    texto = f" {_norm(texto_final or '')} "
    escolhido = next((it for it in itens if _norm(it.get("titulo", "")) and
                      f" {_norm(it['titulo'])} " in texto), itens[0])
    return _url(base, corpus.link_do_documento(escolhido.get("id", "")))


def rotulos_inventados(texto_final: str, resultados: Iterable[dict]) -> int:
    """Quantos rótulos em negrito da resposta não aparecem em nenhum trecho, menu ou título das ajudas
    do pedido. Só um contador para o log (o pós-filtro que regenera fica para depois, §1)."""
    ok = _sucessos(resultados)
    if not ok:
        return 0
    partes: List[str] = []
    for r in ok:
        ta = r.get("tela_atual") or {}
        partes += [ta.get("titulo") or "", ta.get("menu") or ""]
        for it in r["itens"]:
            partes += [it.get("trecho") or "", it.get("menu") or "", it.get("titulo") or ""]
    fonte = f" {_norm(' '.join(partes))} "
    return sum(1 for m in _RE_NEGRITO.finditer(texto_final or "")
               if _norm(m.group(1)) and f" {_norm(m.group(1))} " not in fonte)
