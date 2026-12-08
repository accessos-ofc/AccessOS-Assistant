"""Corpus da ajuda (`shared/ajuda/`): carga, conferência do hash e índice BM25.

`corpus.json` (seções de operador da Wiki e linhas do Glossário) e `telas.json` (telas do PWA)
são gerados por `tools/ajuda/construir_corpus.py`. `MANIFESTO.json` guarda o SHA-256 dos dois;
se não bater, o corpus não carrega e a ferramenta responde INDISPONIVEL (design-ajuda §5.6).
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .busca import IndiceBM25, termos_do_documento

VERSAO_FORMATO = 1
PREFIXO_TELA = "tela:"
PREFIXO_GLOSSARIO = "glossario:"
PAGINA_TELAS = "Telas do PWA"


class ErroCorpus(Exception):
    pass


@dataclass
class CorpusAjuda:
    documentos: Dict[str, dict]            # id → seção da Wiki ou linha do Glossário
    telas: Dict[str, dict]                 # rota → tela do PWA
    sinonimos: Dict[str, str]
    sha256: str                            # sha256 de corpus.json (o mesmo do MANIFESTO)
    wikia_ref: str
    excluidas_tela_atual: Tuple[str, ...] = ()
    rota_canonica: Dict[str, str] = field(default_factory=dict)   # rota ou apelido → rota da tela
    telas_da_secao: Dict[str, List[str]] = field(default_factory=dict)
    indice: Optional[IndiceBM25] = None

    # ------------------------------------------------------------------ carga
    @classmethod
    def carregar(cls, diretorio: Path) -> "CorpusAjuda":
        diretorio = Path(diretorio)
        try:
            manifesto = json.loads((diretorio / "MANIFESTO.json").read_text(encoding="utf-8"))
            b_corpus = (diretorio / "corpus.json").read_bytes()
            b_telas = (diretorio / "telas.json").read_bytes()
        except (OSError, ValueError) as e:
            raise ErroCorpus(f"corpus da ajuda ausente ou ilegível em {diretorio}: {type(e).__name__}")
        if manifesto.get("versao_formato") != VERSAO_FORMATO:
            raise ErroCorpus("versão do corpus da ajuda desconhecida")
        sha_corpus = hashlib.sha256(b_corpus).hexdigest()
        if sha_corpus != manifesto.get("sha256_corpus") or \
                hashlib.sha256(b_telas).hexdigest() != manifesto.get("sha256_telas"):
            raise ErroCorpus("hash do corpus da ajuda diferente do MANIFESTO")
        try:
            corpus = json.loads(b_corpus.decode("utf-8"))
            telas = json.loads(b_telas.decode("utf-8"))
        except ValueError as e:
            raise ErroCorpus(f"corpus da ajuda inválido: {e}")
        c = cls(documentos={d["id"]: d for d in corpus["documentos"]},
                telas={t["rota"]: t for t in telas["telas"]},
                sinonimos=dict(corpus.get("sinonimos") or {}),
                sha256=sha_corpus,
                wikia_ref=str(manifesto.get("wikia_ref") or ""),
                excluidas_tela_atual=tuple(telas.get("excluidas_tela_atual") or ()))
        c._preparar()
        return c

    def _preparar(self) -> None:
        for rota, t in self.telas.items():
            self.rota_canonica[rota] = rota
            for apelido in t.get("apelidos") or ():
                self.rota_canonica.setdefault(apelido, rota)
            for sec in t.get("secoes") or ():
                if sec not in self.documentos:
                    raise ErroCorpus(f"tela {rota} aponta para seção ausente {sec}")
                self.telas_da_secao.setdefault(sec, []).append(rota)
        chaves: List[str] = []
        termos: List[List[str]] = []
        for ident in sorted(self.documentos):
            d = self.documentos[ident]
            chaves.append(ident)
            termos.append(termos_do_documento([(d["titulo"], 3), (d["pagina"], 1), (d["texto"], 1)], self.sinonimos))
        for rota in sorted(self.telas):
            t = self.telas[rota]
            rotulos = " ".join(dict.fromkeys(x for x in (t.get("rotulo"), t.get("rotulo_celular")) if x))
            grupos = " ".join(x for x in (t.get("grupo_padrao"), t.get("grupo_celular")) if x)
            chaves.append(PREFIXO_TELA + rota)
            termos.append(termos_do_documento([(rotulos, 3), (t.get("sinonimos") or "", 1), (grupos, 1)],
                                              self.sinonimos))
        self.indice = IndiceBM25(termos, chaves)

    # ------------------------------------------------------------------ consultas
    def tela_da_rota(self, rota: Optional[str]) -> Optional[dict]:
        """Tela aberta (rota já normalizada pelo backend, ids trocados por ':id')."""
        if not rota:
            return None
        rota = rota.rstrip("/") or "/"
        if rota == "/porteiro":
            rota = "/porteiro/dashboard"
        for ex in self.excluidas_tela_atual:
            if rota == ex or rota.startswith(ex.rstrip("/") + "/") or (ex == "/videowall" and rota.startswith(ex)):
                return None
        canonica = self.rota_canonica.get(rota)
        return self.telas.get(canonica) if canonica else None

    def link_do_documento(self, ident: str) -> Optional[str]:
        """Caminho da Wiki (sem a base) de um id de item."""
        if ident.startswith(PREFIXO_TELA):
            t = self.telas.get(ident[len(PREFIXO_TELA):])
            if t is None:
                return None
            secoes = t.get("secoes") or []
            return self.documentos[secoes[0]]["link"] if secoes else "/operacao/pwa#menu"
        d = self.documentos.get(ident)
        return d["link"] if d else None


_cache: Dict[str, Tuple[Optional[CorpusAjuda], Optional[str]]] = {}
_trava = threading.Lock()


def carregar_corpus(diretorio: Path) -> Tuple[Optional[CorpusAjuda], Optional[str]]:
    """(corpus, None) ou (None, motivo). Carrega uma vez por diretório; o motivo vai para o log."""
    chave = str(Path(diretorio).resolve())
    with _trava:
        if chave not in _cache:
            try:
                _cache[chave] = (CorpusAjuda.carregar(Path(diretorio)), None)
            except ErroCorpus as e:
                _cache[chave] = (None, str(e))
        return _cache[chave]
