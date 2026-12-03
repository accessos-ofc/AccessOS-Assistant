"""Validador mínimo de JSON Schema (draft 2020-12), só com a biblioteca padrão.

Cobre exatamente as palavras-chave usadas em shared/tools.json e
shared/tool_results.schema.json: $ref local (#/$defs/...), type (inclusive
lista de tipos), enum, const, properties, required, additionalProperties,
unevaluatedProperties (versão simplificada: propriedades declaradas no próprio
schema e nos membros de allOf), items, minItems, maxItems, minLength,
maxLength, pattern, format (date-time, date, uuid), minimum, maximum, allOf,
anyOf e oneOf.

Não é um validador completo: serve para o backend simulado da avaliação
rejeitar argumentos fora do contrato (como o backend real faria) e conferir
que os próprios retornos seguem shared/tool_results.schema.json, sem depender
de pacotes externos. Cópia própria de training/dataset/schema_mini.py para
que eval/ não dependa do código de treino.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Iterator

_RE_DATA_HORA = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"
)
_RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _checa_formato(fmt: str, valor: str) -> bool:
    if fmt == "date-time":
        if not _RE_DATA_HORA.match(valor):
            return False
        try:
            datetime.fromisoformat(valor.replace("Z", "+00:00"))
        except ValueError:
            return False
        return True
    if fmt == "date":
        if not _RE_DATA.match(valor):
            return False
        try:
            date.fromisoformat(valor)
        except ValueError:
            return False
        return True
    if fmt == "uuid":
        return bool(_RE_UUID.match(valor))
    # Formatos desconhecidos são aceitos (mesmo comportamento do draft 2020-12).
    return True


def _tipo_ok(tipo: str, valor: Any) -> bool:
    if tipo == "null":
        return valor is None
    if tipo == "boolean":
        return isinstance(valor, bool)
    if tipo == "integer":
        return isinstance(valor, int) and not isinstance(valor, bool)
    if tipo == "number":
        return isinstance(valor, (int, float)) and not isinstance(valor, bool)
    if tipo == "string":
        return isinstance(valor, str)
    if tipo == "array":
        return isinstance(valor, list)
    if tipo == "object":
        return isinstance(valor, dict)
    raise ValueError(f"tipo de JSON Schema não suportado: {tipo}")


class Validador:
    """Valida instâncias contra um schema raiz (com $defs)."""

    def __init__(self, raiz: dict):
        self.raiz = raiz

    # ------------------------------------------------------------------ $ref
    def _resolve(self, ref: str) -> dict:
        if not ref.startswith("#/"):
            raise ValueError(f"$ref não local não suportado: {ref}")
        no: Any = self.raiz
        for parte in ref[2:].split("/"):
            no = no[parte]
        return no

    def _props_avaliadas(self, schema: dict) -> set:
        nomes = set(schema.get("properties", {}).keys())
        for sub in schema.get("allOf", []):
            if "$ref" in sub:
                sub = self._resolve(sub["$ref"])
            nomes |= self._props_avaliadas(sub)
        return nomes

    # --------------------------------------------------------------- público
    def erros(self, valor: Any, schema: dict | None = None, caminho: str = "$") -> Iterator[str]:
        if schema is None:
            schema = self.raiz
        if schema is True or schema == {}:
            return
        if schema is False:
            yield f"{caminho}: nenhum valor é permitido"
            return

        if "$ref" in schema:
            yield from self.erros(valor, self._resolve(schema["$ref"]), caminho)

        if "type" in schema:
            tipos = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not any(_tipo_ok(t, valor) for t in tipos):
                yield f"{caminho}: tipo inválido (esperado {tipos}, veio {type(valor).__name__})"
                return

        if "enum" in schema and valor not in schema["enum"]:
            yield f"{caminho}: valor {valor!r} fora do enum {schema['enum']}"
        if "const" in schema and valor != schema["const"]:
            yield f"{caminho}: valor {valor!r} diferente de const {schema['const']!r}"

        if isinstance(valor, str):
            if "minLength" in schema and len(valor) < schema["minLength"]:
                yield f"{caminho}: texto menor que minLength={schema['minLength']}"
            if "maxLength" in schema and len(valor) > schema["maxLength"]:
                yield f"{caminho}: texto maior que maxLength={schema['maxLength']}"
            if "pattern" in schema and not re.search(schema["pattern"], valor):
                yield f"{caminho}: {valor!r} não casa com pattern {schema['pattern']}"
            if "format" in schema and not _checa_formato(schema["format"], valor):
                yield f"{caminho}: {valor!r} não está no formato {schema['format']}"

        if isinstance(valor, (int, float)) and not isinstance(valor, bool):
            if "minimum" in schema and valor < schema["minimum"]:
                yield f"{caminho}: {valor} < minimum {schema['minimum']}"
            if "maximum" in schema and valor > schema["maximum"]:
                yield f"{caminho}: {valor} > maximum {schema['maximum']}"

        if isinstance(valor, list):
            if "minItems" in schema and len(valor) < schema["minItems"]:
                yield f"{caminho}: menos itens que minItems={schema['minItems']}"
            if "maxItems" in schema and len(valor) > schema["maxItems"]:
                yield f"{caminho}: mais itens que maxItems={schema['maxItems']}"
            if "items" in schema:
                for i, item in enumerate(valor):
                    yield from self.erros(item, schema["items"], f"{caminho}[{i}]")

        if isinstance(valor, dict):
            props = schema.get("properties", {})
            for nome in schema.get("required", []):
                if nome not in valor:
                    yield f"{caminho}: campo obrigatório ausente '{nome}'"
            for nome, sub in props.items():
                if nome in valor:
                    yield from self.erros(valor[nome], sub, f"{caminho}.{nome}")
            adicional = schema.get("additionalProperties", True)
            if adicional is not True:
                for nome in valor:
                    if nome in props:
                        continue
                    if adicional is False:
                        yield f"{caminho}: campo não permitido '{nome}'"
                    else:
                        yield from self.erros(valor[nome], adicional, f"{caminho}.{nome}")
            if schema.get("unevaluatedProperties", True) is False:
                avaliadas = self._props_avaliadas(schema)
                for nome in valor:
                    if nome not in avaliadas:
                        yield f"{caminho}: campo não avaliado/permitido '{nome}'"

        for sub in schema.get("allOf", []):
            yield from self.erros(valor, sub, caminho)
        if "anyOf" in schema:
            if not any(not list(self.erros(valor, s, caminho)) for s in schema["anyOf"]):
                yield f"{caminho}: não casa com nenhuma alternativa de anyOf"
        if "oneOf" in schema:
            n = sum(1 for s in schema["oneOf"] if not list(self.erros(valor, s, caminho)))
            if n != 1:
                yield f"{caminho}: casa com {n} alternativas de oneOf (esperado 1)"

    def valido(self, valor: Any, schema: dict | None = None) -> bool:
        return not any(True for _ in self.erros(valor, schema))


def validador_de_ferramentas(tools: list) -> dict:
    """Devolve {nome_da_ferramenta: Validador} a partir do conteúdo de tools.json."""
    saida = {}
    for t in tools:
        fn = t["function"]
        saida[fn["name"]] = Validador(fn["parameters"])
    return saida
