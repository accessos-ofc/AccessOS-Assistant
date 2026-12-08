"""`consultar_ajuda`: executada no agente sobre o corpus da Wiki (docs/rodada4/design-ajuda.md §7.1).

Entrada: os argumentos crus do modelo e o `ContextoAjuda` do pedido (tela aberta, layout e o
menu que o PWA mostra a este usuário neste site, já saneado pelo backend). Saída: um resultado no
formato `resultado_consultar_ajuda` de `shared/tool_results.schema.json`, ou o formato `erro`.

- Disponibilidade: tela fora do menu do pedido sai com `disponivel: false`, `menu: null` e sem
  passos; seção ligada só a telas indisponíveis também. Sem menu, tudo sai disponível.
- `tela_atual=true`: o cartão da tela aberta e as seções dela vêm primeiro, depois a busca.
- `{dominio}` vira o domínio dos apps; toda string passa por `neutralizar_marcadores`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .busca import tokenizar
from .corpus import PAGINA_TELAS, PREFIXO_TELA, CorpusAjuda
from .neutralizar import neutralizar_resultado

NOME = "consultar_ajuda"
FONTE = "Wiki do AccessOS"
MAX_ITENS = 3
MAX_TOTAL = 20
MAX_MENU = 60
MSG_INDISPONIVEL = "O serviço de consulta está indisponível no momento."
SETA = " → "

_RE_ROTA = re.compile(r"^/[A-Za-z0-9/_:.-]{0,199}$")
_RE_ROTA_MENU = re.compile(r"^/(porteiro|admin)/[a-z0-9/_-]{1,80}$")
_GRUPO_TIPOS = ("grupo", "mais", "barra")


@dataclass(frozen=True)
class ContextoAjuda:
    """Contexto do pedido para a ajuda. `menu` = entradas {rota, grupo, grupo_tipo, item} ou None."""

    site: Dict[str, Any]
    rota: Optional[str] = None
    layout: Optional[str] = None                  # "desktop" | "celular" | None
    menu: Optional[Tuple[Dict[str, Any], ...]] = None
    base_url: str = "https://wikia.acessos.cloud"
    dominio: str = "acessos.cloud"
    extras: Dict[str, Any] = field(default_factory=dict)


def ler_ajuda_do_pedido(valor: Any) -> Optional[Dict[str, Any]]:
    """`assistant:pergunta.ajuda` saneado, ou None se ausente ou inválido (inválido vale como ausente)."""
    if not isinstance(valor, dict) or set(valor) - {"rota", "layout", "menu"}:
        return None
    rota = valor.get("rota")
    if rota is not None and (not isinstance(rota, str) or not _RE_ROTA.fullmatch(rota)):
        return None
    layout = valor.get("layout")
    if layout not in (None, "desktop", "celular"):
        return None
    menu = valor.get("menu")
    if menu is not None:
        if not isinstance(menu, list) or len(menu) > MAX_MENU:
            return None
        limpo = []
        for e in menu:
            if not isinstance(e, dict) or set(e) - {"rota", "grupo", "grupo_tipo", "item"}:
                return None
            if not isinstance(e.get("rota"), str) or not _RE_ROTA_MENU.fullmatch(e["rota"]):
                return None
            grupo = e.get("grupo")
            if grupo is not None and (not isinstance(grupo, str) or len(grupo) > 80):
                return None
            if e.get("grupo_tipo") not in _GRUPO_TIPOS:
                return None
            item = e.get("item")
            if not isinstance(item, str) or not 1 <= len(item) <= 48:
                return None
            limpo.append({"rota": e["rota"], "grupo": grupo or None, "grupo_tipo": e["grupo_tipo"], "item": item})
        menu = limpo
    return {"rota": rota, "layout": layout, "menu": menu}


def contexto_do_pedido(ajuda: Optional[Dict[str, Any]], site: Dict[str, Any], base_url: str,
                       dominio: str) -> ContextoAjuda:
    a = ajuda or {}
    menu = a.get("menu")
    return ContextoAjuda(site={"id": site["id"], "nome": site["nome"]}, rota=a.get("rota"), layout=a.get("layout"),
                         menu=tuple(menu) if menu is not None else None, base_url=base_url, dominio=dominio)


# ---------------------------------------------------------------------------
# Validação dos argumentos (mesmas mensagens do backend, assistant-tool-validator.ts)
# ---------------------------------------------------------------------------

def _tipo_ok(tipo: Any, valor: Any) -> bool:
    tipos = tipo if isinstance(tipo, list) else [tipo]
    for t in tipos:
        if t == "string" and isinstance(valor, str):
            return True
        if t == "boolean" and isinstance(valor, bool):
            return True
        if t == "integer" and isinstance(valor, int) and not isinstance(valor, bool):
            return True
        if t == "number" and isinstance(valor, (int, float)) and not isinstance(valor, bool):
            return True
        if t == "null" and valor is None:
            return True
        if t == "object" and isinstance(valor, dict):
            return True
        if t == "array" and isinstance(valor, list):
            return True
    return False


def validar_argumentos(bruto: str, parametros: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """(argumentos com defaults, None) ou (None, mensagem do backend). Cobre o subconjunto do schema
    usado por consultar_ajuda (tipos simples, tamanhos, enum, required, additionalProperties)."""
    try:
        args = {} if not (bruto or "").strip() else json.loads(bruto)
    except ValueError:
        return None, "Os argumentos não são um JSON válido."
    if not isinstance(args, dict):
        return None, "Os argumentos devem ser um objeto JSON."
    props: Dict[str, Any] = parametros.get("properties") or {}
    for nome in parametros.get("required") or []:
        if nome not in args:
            return None, f"Parâmetro obrigatório ausente: {nome}."
    if parametros.get("additionalProperties") is False:
        for nome in args:
            if nome not in props:
                return None, f"Parâmetro não reconhecido: {nome}."
    for nome, esquema in props.items():
        if nome not in args:
            continue
        v = args[nome]
        if "type" in esquema and not _tipo_ok(esquema["type"], v):
            return None, f"Tipo inválido para o parâmetro {nome}."
        if "enum" in esquema and v not in esquema["enum"]:
            return None, f"Valor não permitido para o parâmetro {nome}."
        if isinstance(v, str):
            if len(v) < esquema.get("minLength", 0) or len(v) > esquema.get("maxLength", 10 ** 9):
                return None, f"Tamanho inválido para o parâmetro {nome}."
    saida = dict(args)
    for nome, esquema in props.items():
        if nome not in saida and "default" in esquema:
            saida[nome] = esquema["default"]
    return saida, None


def erro(codigo: str, mensagem: str) -> dict:
    return {"ferramenta": NOME, "erro": {"codigo": codigo, "mensagem": mensagem}}


# ---------------------------------------------------------------------------
# Menu e disponibilidade
# ---------------------------------------------------------------------------

def _layout(ctx: ContextoAjuda) -> str:
    return ctx.layout or "desktop"


def caminho_padrao(tela: dict, layout: str) -> Optional[str]:
    """Caminho do menu pelo código do PWA (sem o menu do pedido)."""
    if layout == "celular" and tela.get("rotulo_celular"):
        if tela.get("grupo_tipo_celular") == "barra":
            return f"Barra inferior{SETA}{tela['rotulo_celular']}"
        return f"Mais{SETA}{tela['grupo_celular']}{SETA}{tela['rotulo_celular']}"
    if tela.get("grupo_padrao"):
        return f"{tela['grupo_padrao']}{SETA}{tela['rotulo']}"
    return None


def _caminho_da_entrada(e: Dict[str, Any], tela: Optional[dict], layout: str) -> str:
    grupo = e.get("grupo")
    if not grupo and tela is not None:
        grupo = tela.get("grupo_celular") if layout == "celular" else tela.get("grupo_padrao")
    item = e["item"]
    if layout == "celular" and e.get("grupo_tipo") == "barra":
        return f"Barra inferior{SETA}{item}"
    if layout == "celular" and e.get("grupo_tipo") == "mais":
        return f"Mais{SETA}{grupo}{SETA}{item}" if grupo else f"Mais{SETA}{item}"
    return f"{grupo}{SETA}{item}" if grupo else item


def _corta(s: Optional[str], n: int) -> Optional[str]:
    if s is None:
        return None
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


@dataclass(frozen=True)
class SituacaoTela:
    disponivel: bool
    menu: Optional[str]
    rotulo: str


def situacao_da_tela(corpus: CorpusAjuda, rota: str, ctx: ContextoAjuda) -> SituacaoTela:
    """Disponibilidade e caminho do menu de uma tela para este usuário (design-ajuda §7.1)."""
    tela = corpus.telas[rota]
    layout = _layout(ctx)
    rotulo_layout = (tela.get("rotulo_celular") if layout == "celular" else tela.get("rotulo")) or tela["rotulo"]
    if ctx.menu is None:
        return SituacaoTela(True, caminho_padrao(tela, layout), rotulo_layout)
    entrada = None
    for e in ctx.menu:                       # 1º: rota igual
        if e["rota"] == rota:
            entrada = e
            break
    if entrada is None:                      # 2º: tela filha de um item que não é "exato" (prefixo)
        candidatos = [e for e in ctx.menu if rota.startswith(e["rota"] + "/")
                      and not (corpus.telas.get(e["rota"]) or {}).get("exato")]
        if candidatos:
            entrada = max(candidatos, key=lambda e: len(e["rota"]))
    if entrada is not None:
        pai = corpus.telas.get(entrada["rota"])
        rotulo = entrada["item"] if entrada["rota"] == rota else rotulo_layout
        caminho = _caminho_da_entrada(entrada, pai, layout)
        if entrada["rota"] != rota:
            caminho = f"{caminho}{SETA}{rotulo_layout}" if rotulo_layout != entrada["item"] else caminho
        return SituacaoTela(True, caminho, rotulo)
    if layout not in (tela.get("no_menu") or []):
        # O menu deste layout nunca tem a tela (ex.: Configurações no computador): não julgar.
        return SituacaoTela(True, None, rotulo_layout)
    return SituacaoTela(False, None, rotulo_layout)


# ---------------------------------------------------------------------------
# Itens
# ---------------------------------------------------------------------------

def _texto_do_cartao(corpus: CorpusAjuda, tela: dict, sit: SituacaoTela, ctx: ContextoAjuda) -> str:
    rotulo = sit.rotulo
    if not sit.disponivel:
        return f"Tela {rotulo}. Não aparece no menu deste usuário neste site."
    layout = _layout(ctx)
    partes = [f"Tela {rotulo}."]
    desk = sit.menu if (layout == "desktop" and sit.menu) else caminho_padrao(tela, "desktop")
    cel = sit.menu if (layout == "celular" and sit.menu) else (
        caminho_padrao(tela, "celular") if tela.get("rotulo_celular") else None)
    if desk:
        partes.append(f"No computador: {desk}.")
    if cel:
        partes.append(f"No celular: {cel}.")
    secoes = tela.get("secoes") or []
    if secoes:
        partes.append(f"Artigo na Wiki: {corpus.documentos[secoes[0]]['titulo']}.")
    else:
        partes.append("A Wiki ainda não tem artigo sobre esta tela.")
    return " ".join(partes)


def _item_cartao(corpus: CorpusAjuda, rota: str, ctx: ContextoAjuda) -> Tuple[dict, SituacaoTela]:
    tela = corpus.telas[rota]
    sit = situacao_da_tela(corpus, rota, ctx)
    item = {"id": PREFIXO_TELA + rota, "titulo": _corta(sit.rotulo, 80), "pagina": PAGINA_TELAS,
            "menu": _corta(sit.menu, 120) if sit.disponivel else None, "disponivel": sit.disponivel,
            "trecho": _corta(_texto_do_cartao(corpus, tela, sit, ctx), 700)}
    return item, sit


MSG_SECAO_INDISPONIVEL = "Seção sobre uma tela que não aparece no menu deste usuário neste site."


def _item_secao(corpus: CorpusAjuda, ident: str, ctx: ContextoAjuda) -> dict:
    d = corpus.documentos[ident]
    telas = corpus.telas_da_secao.get(ident) or []
    disponivel = True
    if telas and ctx.menu is not None:
        disponivel = any(situacao_da_tela(corpus, r, ctx).disponivel for r in telas)
    trecho = d["trecho"].replace("{dominio}", ctx.dominio) if disponivel else MSG_SECAO_INDISPONIVEL
    return {"id": ident, "titulo": _corta(d["titulo"], 80), "pagina": _corta(d["pagina"], 80), "menu": None,
            "disponivel": disponivel, "trecho": _corta(trecho, 700)}


def _item(corpus: CorpusAjuda, ident: str, ctx: ContextoAjuda) -> dict:
    if ident.startswith(PREFIXO_TELA):
        return _item_cartao(corpus, ident[len(PREFIXO_TELA):], ctx)[0]
    return _item_secao(corpus, ident, ctx)


def executar(argumentos_brutos: str, ctx: ContextoAjuda, corpus: Optional[CorpusAjuda],
             parametros: Dict[str, Any]) -> dict:
    """Resultado de consultar_ajuda (sempre um dict do contrato, nunca exceção)."""
    args, msg = validar_argumentos(argumentos_brutos, parametros)
    if args is None:
        return erro("PARAMETRO_INVALIDO", msg or "Parâmetro inválido.")
    if corpus is None or corpus.indice is None:
        return erro("INDISPONIVEL", MSG_INDISPONIVEL)

    forcados: List[str] = []
    tela_atual = None
    if args.get("tela_atual") is True:
        tela = corpus.tela_da_rota(ctx.rota)
        if tela is not None:
            cartao, sit = _item_cartao(corpus, tela["rota"], ctx)
            forcados = [cartao["id"]] + list(tela.get("secoes") or [])
            tela_atual = {"titulo": _corta(sit.rotulo, 60), "menu": _corta(sit.menu, 120) if sit.disponivel else None,
                          "tem_artigo": bool(tela.get("secoes"))}

    acertos = corpus.indice.buscar(tokenizar(args["pergunta"], corpus.sinonimos))
    ordem = list(dict.fromkeys(forcados + [corpus.indice.chaves[a.indice] for a in acertos]))
    total = min(len(ordem), MAX_TOTAL)
    itens = [_item(corpus, ident, ctx) for ident in ordem[:MAX_ITENS]]
    link_tela = None
    for it in itens:
        if it["id"].startswith(PREFIXO_TELA + "/porteiro/") and it["disponivel"]:
            link_tela = it["id"][len(PREFIXO_TELA):]
            break
    resultado = {"ferramenta": NOME, "fonte": FONTE, "site": {"id": ctx.site["id"], "nome": ctx.site["nome"]},
                 "periodo": None, "total": total, "itens": itens, "truncado": total > len(itens),
                 "link_tela": link_tela, "tela_atual": tela_atual}
    return neutralizar_resultado(resultado)
