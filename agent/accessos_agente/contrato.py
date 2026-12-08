"""Contrato com o modelo: ferramentas e prompt de sistema exatamente como no treino.

O prompt é preenchido com as mesmas convenções de training/dataset/generate.py e
eval/run_eval.py (formato de {{agora}}, texto de {{timezone}}, "Nome (Papel)" em
{{usuario}}). Qualquer diferença aqui é uma diferença em relação ao que o LoRA viu.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

DIAS_SEMANA = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
ARQUIVOS = ("tools.json", "tool_results.schema.json", "system_prompt.md")
MAX_FERRAMENTAS_PEDIDO = 32


class ErroContrato(Exception):
    pass


def _parse_agora(agora: str) -> datetime:
    try:
        d = datetime.fromisoformat(agora.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ErroContrato(f"'agora' inválido: {agora!r} (use ISO-8601 com fuso, ex. 2026-11-26T15:40:00-03:00)")
    if d.tzinfo is None:
        raise ErroContrato(f"'agora' sem fuso: {agora!r}")
    return d


def texto_agora(agora: str) -> str:
    """'quinta-feira, 26/11/2026 15:40 (2026-11-26T15:40:00-03:00)' (formato do dataset).

    O instante é exibido no fuso em que veio: o backend manda no fuso do site."""
    d = _parse_agora(agora).replace(microsecond=0)
    return f"{DIAS_SEMANA[d.weekday()]}, {d.strftime('%d/%m/%Y %H:%M')} ({d.isoformat()})"


def _limpar(texto: str, maximo: int) -> str:
    """Remove quebras e caracteres de controle de valores que entram no prompt de sistema."""
    t = "".join(" " if (c in "\r\n\t" or ord(c) < 32 or ord(c) == 127) else c for c in str(texto or ""))
    t = " ".join(t.split())
    return t[:maximo]


def texto_fuso(timezone_iana: str, agora: str) -> str:
    """'America/Sao_Paulo (UTC-03:00)': nome IANA + deslocamento tirado de `agora` (§3.7.1)."""
    off = _parse_agora(agora).utcoffset()
    minutos = int(off.total_seconds() // 60)
    sinal = "+" if minutos >= 0 else "-"
    minutos = abs(minutos)
    nome = _limpar(timezone_iana, 60) or "America/Sao_Paulo"
    return f"{nome} (UTC{sinal}{minutos // 60:02d}:{minutos % 60:02d})"


@dataclass(frozen=True)
class ContextoSessao:
    """Dados da sessão que o backend já validou (nunca do PWA direto)."""

    agora: str                       # ISO-8601 com o deslocamento do fuso do site
    site: str                        # nome do site ativo
    usuario_nome: str
    usuario_papel: str
    timezone: str = "America/Sao_Paulo"   # IANA

    def usuario(self) -> str:
        return f"{_limpar(self.usuario_nome, 80)} ({_limpar(self.usuario_papel, 60)})"


@dataclass(frozen=True)
class Contrato:
    tools: list
    nomes: frozenset
    prompt_modelo: str
    versao: str        # sha256 curto dos três arquivos de shared/
    sha256: Dict[str, str]  # sha256 completo de cada arquivo (hello do protocolo, §1.1)

    @classmethod
    def carregar(cls, shared_dir: Path) -> "Contrato":
        shared_dir = Path(shared_dir)
        h = hashlib.sha256()
        por_arquivo: Dict[str, str] = {}
        for nome in ARQUIVOS:
            p = shared_dir / nome
            if not p.is_file():
                raise ErroContrato(f"arquivo do contrato ausente: {p}")
            dados = p.read_bytes()
            por_arquivo[nome] = hashlib.sha256(dados).hexdigest()
            h.update(nome.encode() + b"\0" + dados + b"\0")
        try:
            tools = json.loads((shared_dir / "tools.json").read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ErroContrato(f"tools.json inválido: {e}")
        nomes = frozenset(t["function"]["name"] for t in tools)
        prompt = (shared_dir / "system_prompt.md").read_text(encoding="utf-8")
        for ph in ("{{agora}}", "{{timezone}}", "{{site}}", "{{usuario}}"):
            if ph not in prompt:
                raise ErroContrato(f"system_prompt.md sem o placeholder {ph}")
        return cls(tools=tools, nomes=nomes, prompt_modelo=prompt, versao=h.hexdigest()[:16], sha256=por_arquivo)

    def prompt_sistema(self, ctx: ContextoSessao) -> str:
        valores = {
            "{{agora}}": texto_agora(ctx.agora),
            "{{timezone}}": texto_fuso(ctx.timezone, ctx.agora),
            "{{site}}": _limpar(ctx.site, 120),
            "{{usuario}}": ctx.usuario(),
        }
        p = self.prompt_modelo
        for k, v in valores.items():
            p = p.replace(k, v)
        return p

    def tools_para(self, nomes: Optional[Iterable[str]]) -> list:
        """Schemas das ferramentas pedidas, sempre na ordem de tools.json (PROTOCOLO §3.10).
        Sem lista (None), todas: é o caminho compatível com backend que não manda `ferramentas`."""
        if nomes is None:
            return self.tools
        pedidas = set(nomes)
        return [t for t in self.tools if t["function"]["name"] in pedidas]

    def ferramentas_do_pedido(self, valor) -> Optional[List[str]]:
        """`assistant:pergunta.ferramentas` (§3.10) em ordem canônica, ou None (= todas) quando ausente ou
        inválido: não é lista, vazia, mais de 32 nomes ou algum nome fora de tools.json. Nunca recusa o pedido."""
        if not isinstance(valor, list) or not valor or len(valor) > MAX_FERRAMENTAS_PEDIDO:
            return None
        if any(not isinstance(n, str) or n not in self.nomes for n in valor):
            return None
        pedidas = set(valor)
        return [t["function"]["name"] for t in self.tools if t["function"]["name"] in pedidas]

    def nomes_ferramentas(self) -> List[str]:
        return sorted(self.nomes)

    def hashes_hello(self) -> Dict[str, str]:
        return {"tools_sha256": self.sha256["tools.json"],
                "results_sha256": self.sha256["tool_results.schema.json"],
                "prompt_sha256": self.sha256["system_prompt.md"]}


def contrato_padrao(shared_dir: Optional[Path] = None) -> Contrato:
    from .config import RAIZ_REPO
    return Contrato.carregar(shared_dir or RAIZ_REPO / "shared")
