"""Porta de `neutralizarMarcadores` (AccessOS-backend src/module/assistant/assistant-prompt-guard.ts).

O modelo lê o resultado de uma ferramenta local (`consultar_ajuda`) no mesmo turno, antes de o
backend vê-lo. Por isso o agente aplica aqui a mesma troca que o backend aplica aos resultados
remotos: `<` → `‹` e `>` → `›` só nos marcadores do chat template, sem mudar mais nada.
"""

from __future__ import annotations

import re
from typing import Any

# Tokens especiais no formato `<|nome|>` (Qwen: im_start, im_end, endoftext…).
_TOKEN_ESPECIAL = re.compile(r"<\|[^<>|\s]{1,64}\|>")
# Tags do template de ferramentas e de raciocínio.
_TAG_TEMPLATE = re.compile(r"<\s*/?\s*(?:tool_call|tool_response|tools|think|function|parameter)\b[^<>]{0,64}>",
                           re.I)
_MAX_PROFUNDIDADE = 32


def _trocar(m: "re.Match[str]") -> str:
    s = m.group(0)
    return f"‹{s[1:-1]}›"


def neutralizar_marcadores(texto: str) -> str:
    if "<" not in texto:
        return texto
    return _TAG_TEMPLATE.sub(_trocar, _TOKEN_ESPECIAL.sub(_trocar, texto))


def neutralizar_resultado(valor: Any, profundidade: int = 0) -> Any:
    """Aplica a troca a todo texto (valores, nunca chaves); números, booleanos e None passam intactos."""
    if isinstance(valor, str):
        return neutralizar_marcadores(valor)
    if profundidade >= _MAX_PROFUNDIDADE or valor is None or isinstance(valor, (bool, int, float)):
        return valor
    if isinstance(valor, list):
        return [neutralizar_resultado(v, profundidade + 1) for v in valor]
    if isinstance(valor, dict):
        return {k: neutralizar_resultado(v, profundidade + 1) for k, v in valor.items()}
    return valor
