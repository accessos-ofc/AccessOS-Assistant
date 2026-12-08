#!/usr/bin/env python3
"""Gera o corpus da ajuda do assistente (`consultar_ajuda`) a partir da Wiki pública.

Entradas (só leitura):
  --wikia   AccessOS-infra/wikia            (markdown da Wiki)
  --site    AccessOS-infra/wikia-site       (Wiki já compilada: confere cada âncora)
  tools/ajuda/allowlist.json                 (seções de operador; lista fechada)
  tools/ajuda/telas_wiki.json                (tela do PWA → seções, sinônimos, apelidos)
  tools/ajuda/sinonimos.json                 (sinônimos da busca)
  tools/ajuda/telas_pwa.json                 (menu do PWA, gerado por extrair_telas.mjs)

Saídas (versionadas, determinísticas: chaves e documentos ordenados, sem data):
  shared/ajuda/corpus.json, shared/ajuda/telas.json e shared/ajuda/MANIFESTO.json.

Barreiras (falham o build, nunca descartam em silêncio):
  - página ou âncora da allowlist que sumiu da Wiki;
  - varredura de negação (senhas, tokens, IPs, portas, docker, marcadores do chat template);
  - CPF/telefone (11+ dígitos seguidos), `@` e e-mail;
  - âncora que não existe no HTML compilado (`--site`);
  - seção citada em telas_wiki.json que não está no corpus; rota de telas_wiki.json fora do menu.

Uso:
  python3 tools/ajuda/construir_corpus.py --wikia ../AccessOS-infra/wikia --site ../AccessOS-infra/wikia-site
  python3 tools/ajuda/construir_corpus.py ... --verificar     # compara com shared/ajuda/ sem escrever

Só biblioteca padrão. Desenho: docs/rodada4/design-ajuda.md §5 e §6.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional, Tuple

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
SAIDA_PADRAO = RAIZ / "shared" / "ajuda"
INFRA_PADRAO = RAIZ.parent / "AccessOS-infra"

MAX_TRECHO = 700
MAX_TITULO = 80
MAX_PAGINA = 80
VERSAO_FORMATO = 1

# ---------------------------------------------------------------------------
# Slug igual ao padrão do VitePress (config.mts não muda markdown.anchor; nenhuma página usa {#id}).
# Conferido contra wikia-site: os 219 H2/H3 e os 261 ids do índice de busca (design-ajuda §5.5).
# ---------------------------------------------------------------------------
_R_ESPECIAL = re.compile(r"[\s~`!@#$%^&*()\-_+=\[\]{}|\\;:\"'“”‘’<>,.?/]+")


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = re.sub(r"[̀-ͯ]", "", s)
    s = re.sub(r"[\u0000-\u001f]", "", s)
    s = _R_ESPECIAL.sub("-", s)
    s = re.sub(r"-{2,}", "-", s)
    s = re.sub(r"^-+|-+$", "", s)
    s = re.sub(r"^(\d)", r"_\1", s)
    return s.lower()


def texto_do_titulo(h: str) -> str:
    """Título como o VitePress gera o id: código, negrito e links reduzidos ao texto."""
    h = re.sub(r"`([^`]*)`", r"\1", h)
    h = re.sub(r"\*\*([^*]*)\*\*", r"\1", h)
    h = re.sub(r"\*([^*]*)\*", r"\1", h)
    h = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h)
    return html.unescape(h).strip()


# ---------------------------------------------------------------------------
# Varredura de negação (design-ajuda §5.4). Roda no texto já limpo, depois dos filtros da allowlist.
# ---------------------------------------------------------------------------
NEGAR = re.compile(
    r"PASSWORD|senha d[ao] (controladora|dispositivo|c[aâ]mera|gateway)|mosquitto|docker (exec|run|compose)"
    r"|rtsp://|token|\b\d{1,3}(\.\d{1,3}){3}\b|config\.env|localhost|127\.0\.0\.1"
    r"|(?<!IP-DA-CONTROLADORA):40\d\d\b|BEGIN [A-Z ]*KEY|apikey|secret"
    r"|<\||\|>|<tool_call>|</?think>|<function=",
    re.I,
)
DADO_PESSOAL = re.compile(r"\d{11,}|@|[A-Za-z0-9._%+-]+\s*(\[at\]|\(at\))\s*[A-Za-z0-9.-]+")


class ErroBuild(Exception):
    pass


# ---------------------------------------------------------------------------
# Leitura da Wiki
# ---------------------------------------------------------------------------

def caminho_da_pagina(md: Path, wikia: Path) -> str:
    rel = md.relative_to(wikia).as_posix()[:-3]
    if rel == "index":
        return "/"
    if rel.endswith("/index"):
        return "/" + rel[: -len("index")]
    return "/" + rel


def frontmatter_exclui(linhas: List[str]) -> Tuple[bool, List[str]]:
    """`assistente: false` no frontmatter tira a página (só exclui; nunca inclui)."""
    if not linhas or linhas[0].strip() != "---":
        return False, linhas
    for i in range(1, len(linhas)):
        if linhas[i].strip() == "---":
            cabeca = linhas[1:i]
            exclui = any(re.match(r"^\s*assistente\s*:\s*false\s*$", l, re.I) for l in cabeca)
            return exclui, linhas[i + 1:]
    return False, linhas


def secoes_da_pagina(linhas: List[str]) -> List[dict]:
    """Corta em H1/H2/H3 fora de bloco de código. Âncoras repetidas ganham -1, -2... (como o VitePress)."""
    secoes: List[dict] = []
    vistos: Dict[str, int] = {}
    atual: Optional[dict] = None
    codigo = False
    h1 = None
    h2 = None
    for linha in linhas:
        if linha.lstrip().startswith("```"):
            codigo = not codigo
        m = None if codigo else re.match(r"^(#{1,3}) (.+?)\s*#*\s*$", linha.rstrip("\n"))
        if m:
            nivel = len(m.group(1))
            titulo = texto_do_titulo(m.group(2))
            slug = slugify(titulo)
            if slug in vistos:
                vistos[slug] += 1
                slug = f"{slug}-{vistos[slug]}"
            else:
                vistos[slug] = 0
            if nivel == 1:
                h1, h2 = titulo, None
            elif nivel == 2:
                h2 = titulo
            atual = {"nivel": nivel, "slug": "" if nivel == 1 else slug, "titulo": titulo, "h1": h1,
                     "h2": h2 if nivel == 3 else None, "linhas": []}
            secoes.append(atual)
            continue
        if atual is not None:
            atual["linhas"].append(linha.rstrip("\n"))
    return secoes


def limpar(linhas: List[str], regra: dict) -> str:
    filtro_linhas = [re.compile(p) for p in regra.get("filtro_linhas", [])]
    blocos_ok = [re.compile(p) for p in regra.get("blocos_codigo_permitidos", [])]
    saida: List[str] = []
    bloco: Optional[List[str]] = None
    for linha in linhas:
        if linha.lstrip().startswith("```"):
            if bloco is None:
                bloco = []
            else:
                conteudo = [l.strip() for l in bloco if l.strip()]
                if conteudo and blocos_ok and all(any(r.search(l) for r in blocos_ok) for l in conteudo):
                    saida.extend(conteudo)
                bloco = None
            continue
        if bloco is not None:
            bloco.append(linha)
            continue
        if any(r.search(linha) for r in filtro_linhas):
            continue
        s = linha.strip()
        if re.match(r"^!\[", s) or re.match(r"^</?div\b", s):
            continue
        m = re.match(r"^:::\s*(\w+)?\s*(.*)$", s)
        if m:
            tipo, titulo = (m.group(1) or "").lower(), m.group(2).strip()
            if titulo:
                saida.append(("Dica: " if tipo in ("tip", "info") else "Atenção: ") + titulo)
            continue
        if re.match(r"^\|[\s:|-]+\|$", s):
            continue
        if s.startswith("|"):
            celulas = [c.strip() for c in s.strip("|").split("|")]
            linha = " — ".join(c for c in celulas if c)
        else:
            linha = linha.rstrip()
        linha = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", linha)
        linha = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", linha)
        linha = linha.replace("`", "")
        linha = re.sub(r"^(\s*)#{4,6} ", r"\1", linha)
        saida.append(html.unescape(linha))
    if bloco is not None:
        raise ErroBuild("bloco de código sem fechamento")
    texto = "\n".join(saida)
    texto = re.sub(r"[ \t]+\n", "\n", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto).strip()
    for p in regra.get("filtro_frases", []):
        texto = re.sub(p, "", texto)
    # Domínio dos apps: o agente troca {dominio} pelo valor do ambiente (design-ajuda §5.3).
    texto = texto.replace("acessos.cloud", "{dominio}")
    return texto


def cortar_trecho(texto: str, maximo: int = MAX_TRECHO) -> str:
    if len(texto) <= maximo:
        return texto
    limite = maximo - 1
    corte = texto.rfind("\n", 0, limite)
    frase = max(texto.rfind(". ", 0, limite), texto.rfind("; ", 0, limite))
    if frase > corte:
        corte = frase + 1
    if corte < maximo // 2:
        corte = texto.rfind(" ", 0, limite)
    if corte <= 0:
        corte = limite
    return texto[:corte].rstrip() + "…"


def documentos_da_wiki(wikia: Path, allowlist: dict) -> List[dict]:
    paginas = allowlist["paginas"]
    encontradas = set()
    docs: List[dict] = []
    for md in sorted(wikia.rglob("*.md")):
        if "node_modules" in md.parts or ".vitepress" in md.parts:
            continue
        caminho = caminho_da_pagina(md, wikia)
        regra = paginas.get(caminho)
        if regra is None:
            continue
        exclui, linhas = frontmatter_exclui(md.read_text(encoding="utf-8").splitlines())
        encontradas.add(caminho)
        if exclui:
            continue
        secoes = secoes_da_pagina(linhas)
        if not secoes or secoes[0]["nivel"] != 1:
            raise ErroBuild(f"{caminho}: página sem H1 no início")
        pagina = secoes[0]["titulo"]
        incluir = list(regra["incluir"])
        slugs = {s["slug"] for s in secoes}
        faltando = [a for a in incluir if a not in slugs]
        if faltando:
            raise ErroBuild(f"{caminho}: âncora(s) da allowlist não existem mais na Wiki: {faltando}")
        for s in secoes:
            if s["slug"] not in incluir:
                continue
            texto = limpar(s["linhas"], regra)
            if regra.get("glossario"):
                docs.extend(_linhas_do_glossario(caminho, pagina, texto))
                continue
            if not texto:
                raise ErroBuild(f"{caminho}#{s['slug']}: seção vazia depois da limpeza")
            ident = caminho + (f"#{s['slug']}" if s["slug"] else "")
            docs.append({"id": ident, "tipo": "secao", "pagina": pagina, "titulo": s["titulo"], "link": ident,
                         "texto": texto, "trecho": cortar_trecho(texto)})
    sumidas = sorted(set(paginas) - encontradas)
    if sumidas:
        raise ErroBuild(f"página(s) da allowlist não existem mais na Wiki: {sumidas}")
    return docs


def _linhas_do_glossario(caminho: str, pagina: str, texto: str) -> List[dict]:
    """Uma linha da tabela = um documento `glossario:<termo>`; o link é a página (sem âncora por linha)."""
    docs = []
    vistos = set()
    for linha in texto.splitlines():
        if " — " not in linha:
            continue
        termo, significado = linha.split(" — ", 1)
        termo = termo.replace("**", "").strip()
        if termo.lower() == "termo":
            continue
        ident = "glossario:" + slugify(termo)
        if ident in vistos:
            raise ErroBuild(f"termo repetido no glossário: {termo}")
        vistos.add(ident)
        corpo = f"{termo}: {significado.strip()}"
        docs.append({"id": ident, "tipo": "glossario", "pagina": pagina, "titulo": termo, "link": caminho,
                     "texto": corpo, "trecho": cortar_trecho(corpo)})
    if not docs:
        raise ErroBuild(f"{caminho}: glossário sem linhas")
    return docs


def varrer(docs: List[dict]) -> None:
    for d in docs:
        alvo = "\n".join([d["titulo"], d["pagina"], d["texto"]])
        m = NEGAR.search(alvo)
        if m:
            raise ErroBuild(f"varredura de negação: {d['id']} contém {m.group(0)!r}")
        m = DADO_PESSOAL.search(alvo)
        if m:
            raise ErroBuild(f"possível dado pessoal em {d['id']}: {m.group(0)!r}")
        if len(d["titulo"]) > MAX_TITULO or len(d["pagina"]) > MAX_PAGINA or len(d["id"]) > 120:
            raise ErroBuild(f"{d['id']}: título, página ou id grande demais para o schema")
        if len(d["trecho"]) > MAX_TRECHO:
            raise ErroBuild(f"{d['id']}: trecho com mais de {MAX_TRECHO} caracteres")


def conferir_ancoras(docs: List[dict], site: Path) -> None:
    """Cada link do corpus precisa existir na Wiki compilada (arquivo e id da âncora)."""
    cache: Dict[Path, set] = {}
    for d in docs:
        caminho, _, ancora = d["link"].partition("#")
        arq = site / (caminho.strip("/") + "/index.html" if caminho.endswith("/") else caminho.strip("/") + ".html")
        if caminho == "/":
            arq = site / "index.html"
        if not arq.is_file():
            raise ErroBuild(f"{d['id']}: página compilada ausente em {arq}")
        if ancora:
            if arq not in cache:
                cache[arq] = set(re.findall(r'\bid="([^"]+)"', arq.read_text(encoding="utf-8")))
            if ancora not in cache[arq]:
                raise ErroBuild(f"{d['id']}: âncora #{ancora} não existe em {arq.name}")


# ---------------------------------------------------------------------------
# Telas do PWA
# ---------------------------------------------------------------------------

def montar_telas(telas_pwa: dict, telas_wiki: dict, ids_corpus: set) -> dict:
    """Uma entrada por rota que aparece em algum menu (desktop ou celular)."""
    por_rota: Dict[str, dict] = {}

    def entrada(rota: str) -> dict:
        return por_rota.setdefault(rota, {"rota": rota, "rotulo": None, "grupo_padrao": None, "rotulo_celular": None,
                                          "grupo_celular": None, "grupo_tipo_celular": None, "exato": False})

    for g in telas_pwa["desktop"]:
        for i in g["itens"]:
            e = entrada(i["rota"])
            if e["rotulo"] is None:
                e.update(rotulo=i["rotulo"], grupo_padrao=g["grupo"], exato=bool(i["exato"]))
    for i in telas_pwa["celular"]["barra"]:
        e = entrada(i["rota"])
        if e["rotulo_celular"] is None:
            e.update(rotulo_celular=i["rotulo"], grupo_celular="Barra inferior", grupo_tipo_celular="barra")
    for g in telas_pwa["celular"]["mais"]:
        for i in g["itens"]:
            e = entrada(i["rota"])
            if e["rotulo_celular"] is None:
                e.update(rotulo_celular=i["rotulo"], grupo_celular=g["grupo"], grupo_tipo_celular="mais")

    def no_menu(rota: str, layout_rotas: List[Tuple[str, bool]]) -> bool:
        return any(rota == r or (not exato and rota.startswith(r + "/")) for r, exato in layout_rotas)

    desktop = [(i["rota"], bool(i["exato"])) for g in telas_pwa["desktop"] for i in g["itens"]]
    celular = [(i["rota"], bool(i["exato"])) for i in telas_pwa["celular"]["barra"]] + \
              [(i["rota"], bool(i["exato"])) for g in telas_pwa["celular"]["mais"] for i in g["itens"]]

    mapa = telas_wiki["telas"]
    sem_mapa = sorted(set(por_rota) - set(mapa))
    if sem_mapa:
        raise ErroBuild(f"rota(s) do menu do PWA sem entrada em telas_wiki.json: {sem_mapa}")
    fora = sorted(set(mapa) - set(por_rota))
    if fora:
        raise ErroBuild(f"rota(s) de telas_wiki.json que não estão no menu do PWA: {fora}")

    telas = []
    for rota in sorted(por_rota):
        e = dict(por_rota[rota])
        if e["rotulo"] is None:
            e["rotulo"] = e["rotulo_celular"]
        m = mapa[rota]
        for sec in m.get("secoes", []):
            if sec not in ids_corpus:
                raise ErroBuild(f"{rota}: seção {sec} não está no corpus")
        e["secoes"] = list(m.get("secoes", []))
        e["sinonimos"] = m.get("sinonimos", "")
        e["apelidos"] = sorted(m.get("apelidos", []))
        e["no_menu"] = [l for l, rotas in (("desktop", desktop), ("celular", celular)) if no_menu(rota, rotas)]
        for campo in ("rotulo", "rotulo_celular"):
            if e[campo] is not None and len(e[campo]) > 48:
                raise ErroBuild(f"{rota}: {campo} grande demais")
        telas.append(e)
    return {"versao_formato": VERSAO_FORMATO, "excluidas_tela_atual": sorted(telas_wiki.get("excluidas_tela_atual", [])),
            "telas": telas}


# ---------------------------------------------------------------------------
# Saída
# ---------------------------------------------------------------------------

def serializar(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")


def ultimo_commit(diretorio: Path, caminho: Optional[str] = None) -> Optional[str]:
    cmd = ["git", "-C", str(diretorio), "log", "-1", "--format=%H"]
    if caminho:
        cmd += ["--", caminho]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    ref = r.stdout.strip()
    return ref if re.fullmatch(r"[0-9a-f]{7,40}", ref) else None


def construir(wikia: Path, site: Optional[Path], ref: Optional[str], config_dir: Path = AQUI) -> Dict[str, bytes]:
    allowlist = json.loads((config_dir / "allowlist.json").read_text(encoding="utf-8"))
    telas_wiki = json.loads((config_dir / "telas_wiki.json").read_text(encoding="utf-8"))
    sinonimos = json.loads((config_dir / "sinonimos.json").read_text(encoding="utf-8"))["sinonimos"]
    telas_pwa = json.loads((config_dir / "telas_pwa.json").read_text(encoding="utf-8"))

    docs = documentos_da_wiki(wikia, allowlist)
    ids = [d["id"] for d in docs]
    if len(ids) != len(set(ids)):
        raise ErroBuild("id repetido no corpus")
    varrer(docs)
    if site is not None:
        conferir_ancoras(docs, site)
    docs.sort(key=lambda d: d["id"])
    telas = montar_telas(telas_pwa, telas_wiki, set(ids))

    corpus = {"versao_formato": VERSAO_FORMATO, "sinonimos": dict(sorted(sinonimos.items())), "documentos": docs}
    b_corpus = serializar(corpus)
    b_telas = serializar(telas)
    wikia_ref = ref or ultimo_commit(wikia.parent, wikia.name) or "0000000"
    manifesto = {
        "versao_formato": VERSAO_FORMATO,
        "wikia_ref": wikia_ref,
        "pwa_ref": telas_pwa.get("pwa_ref"),
        "sha256_corpus": hashlib.sha256(b_corpus).hexdigest(),
        "sha256_telas": hashlib.sha256(b_telas).hexdigest(),
        "documentos": len(docs),
        "telas": len(telas["telas"]),
        "gerado_por": "tools/ajuda/construir_corpus.py",
    }
    return {"corpus.json": b_corpus, "telas.json": b_telas, "MANIFESTO.json": serializar(manifesto)}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--wikia", type=Path, default=INFRA_PADRAO / "wikia")
    ap.add_argument("--site", type=Path, default=INFRA_PADRAO / "wikia-site",
                    help="Wiki compilada para conferir as âncoras ('' para pular)")
    ap.add_argument("--ref", default=None, help="commit da Wiki (padrão: último commit que mexeu em wikia/)")
    ap.add_argument("--saida", type=Path, default=SAIDA_PADRAO)
    ap.add_argument("--verificar", action="store_true", help="não escreve; falha se shared/ajuda/ divergir")
    a = ap.parse_args(argv)
    site = a.site if str(a.site) else None
    try:
        arquivos = construir(a.wikia, site, a.ref)
    except ErroBuild as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1
    if a.verificar:
        divergentes = [n for n, b in arquivos.items() if not (a.saida / n).is_file() or (a.saida / n).read_bytes() != b]
        if divergentes:
            print(f"ERRO: {', '.join(divergentes)} divergem da Wiki; rode sem --verificar e revise o diff.",
                  file=sys.stderr)
            return 1
        print("corpus da ajuda igual ao gerado")
        return 0
    a.saida.mkdir(parents=True, exist_ok=True)
    for nome, b in arquivos.items():
        (a.saida / nome).write_bytes(b)
    m = json.loads(arquivos["MANIFESTO.json"])
    print(f"{m['documentos']} documentos, {m['telas']} telas, corpus {len(arquivos['corpus.json'])} bytes, "
          f"wikia {m['wikia_ref'][:7]}, sha256 {m['sha256_corpus'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
