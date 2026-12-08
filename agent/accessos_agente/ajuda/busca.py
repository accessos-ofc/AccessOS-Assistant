"""BM25 da ajuda (só biblioteca padrão; resultado determinístico).

Tokenizador: acentos dobrados (NFKD), minúsculas, `[a-z0-9]+`, stopwords em português, sinônimos
(uma palavra → outra, de `shared/ajuda/corpus.json`) e corte nas 5 primeiras letras, que junta
"libero/liberar" e "cadastro/cadastrar" (design-ajuda §7.1).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

K1 = 1.2
B = 0.75
PREFIXO = 5
LIMIAR_ABSOLUTO = 2.5
LIMIAR_RELATIVO = 0.35

STOPWORDS = frozenset("""
a o e as os ao aos de da do das dos em no na nos nas num numa nesse nessa neste nesta nisso
um uma uns umas para pra pro pros pras por pelo pela pelos pelas com sem que como qual quais
eu meu minha meus minhas me mim se seu sua seus suas ele ela eles elas voce vc voces lhe
ou onde quando porque pq e ja so mais tambem entao ai la aqui ali isso isto esse essa este esta
tela telas sistema app aplicativo pwa accessos
faco faz fazer fazendo consigo consegue conseguir posso pode podemos preciso quero queria
tem ter tenho temos ser sou estou esta estao tou to ta tava foi
cade acho achando achar encontro encontrando encontrar fica ficar
serve servir significa significar quer dizer explica explicar
aberto aberta abri abrindo usar uso funciona funcionar
oi ola ok obrigado obrigada favor ajuda ajudar duvida
""".split())

_RE_PALAVRA = re.compile(r"[a-z0-9]+")


def dobrar(texto: str) -> str:
    s = unicodedata.normalize("NFKD", texto or "").lower()
    return "".join(c for c in s if not unicodedata.combining(c))


def tokenizar(texto: str, sinonimos: Optional[Mapping[str, str]] = None) -> List[str]:
    sin = sinonimos or {}
    saida = []
    for t in _RE_PALAVRA.findall(dobrar(texto)):
        if t in STOPWORDS:
            continue
        t = sin.get(t, t)
        saida.append(t[:PREFIXO])
    return saida


@dataclass(frozen=True)
class Acerto:
    indice: int
    pontos: float


class IndiceBM25:
    """Índice sobre documentos já tokenizados (listas de termos)."""

    def __init__(self, documentos: Sequence[Sequence[str]], chaves: Sequence[str]):
        if len(documentos) != len(chaves):
            raise ValueError("documentos e chaves com tamanhos diferentes")
        self.chaves = list(chaves)
        self.freq = [Counter(d) for d in documentos]
        self.tam = [len(d) for d in documentos]
        self.n = len(documentos)
        self.media = (sum(self.tam) / self.n) if self.n else 0.0
        df: Dict[str, int] = {}
        for c in self.freq:
            for t in c:
                df[t] = df.get(t, 0) + 1
        self.idf = {t: math.log(1 + (self.n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def pontuar(self, termos: Iterable[str]) -> List[Acerto]:
        """Todos os documentos com pontos > 0, do maior para o menor; empate pela chave (id)."""
        termos = [t for t in termos if t in self.idf]
        if not termos or not self.n:
            return []
        pontos: Dict[int, float] = {}
        for t in termos:
            idf = self.idf[t]
            for i, c in enumerate(self.freq):
                f = c.get(t)
                if not f:
                    continue
                norm = K1 * (1 - B + B * self.tam[i] / self.media)
                pontos[i] = pontos.get(i, 0.0) + idf * f * (K1 + 1) / (f + norm)
        return sorted((Acerto(i, p) for i, p in pontos.items()), key=lambda a: (-a.pontos, self.chaves[a.indice]))

    def buscar(self, termos: Iterable[str], limiar_absoluto: float = LIMIAR_ABSOLUTO,
               limiar_relativo: float = LIMIAR_RELATIVO) -> List[Acerto]:
        """Só os relevantes: pontos ≥ limiar absoluto **e** ≥ fração do melhor."""
        todos = self.pontuar(termos)
        if not todos:
            return []
        corte = max(limiar_absoluto, limiar_relativo * todos[0].pontos)
        return [a for a in todos if a.pontos >= corte]


def termos_do_documento(campos: Sequence[Tuple[str, int]], sinonimos: Mapping[str, str]) -> List[str]:
    """Campos com peso: o título conta 3 vezes (design-ajuda §7.1)."""
    out: List[str] = []
    for texto, peso in campos:
        toks = tokenizar(texto, sinonimos)
        for _ in range(peso):
            out.extend(toks)
    return out
