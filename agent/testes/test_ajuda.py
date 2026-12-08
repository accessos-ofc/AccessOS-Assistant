"""Testes da ajuda local (`consultar_ajuda`) e do gerador do corpus, sem GPU e sem rede.

    cd agent && python3 -m unittest testes.test_ajuda -v
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
sys.path.insert(0, str(AQUI.parent))
sys.path.insert(0, str(RAIZ / "eval"))
sys.path.insert(0, str(RAIZ / "tools" / "ajuda"))

from accessos_agente.ajuda import busca  # noqa: E402
from accessos_agente.ajuda.corpus import CorpusAjuda, ErroCorpus, carregar_corpus  # noqa: E402
from accessos_agente.ajuda.ferramenta import (ContextoAjuda, contexto_do_pedido, executar,  # noqa: E402
                                              ler_ajuda_do_pedido, validar_argumentos)
from accessos_agente.ajuda.links import escolher_link_ajuda, links_do_resultado, rotulos_inventados  # noqa: E402
from accessos_agente.ajuda.neutralizar import neutralizar_marcadores, neutralizar_resultado  # noqa: E402
from mock_backend.ferramentas import validador_saida  # noqa: E402

import construir_corpus  # noqa: E402

CORPUS_DIR = RAIZ / "shared" / "ajuda"
INFRA = RAIZ.parent / "AccessOS-infra"
BASE = "https://wikia.teste.local"
SITE = {"id": 1, "nome": "Residencial Aurora"}
PARAMS = next(t["function"]["parameters"] for t in json.loads((RAIZ / "shared" / "tools.json").read_text("utf-8"))
              if t["function"]["name"] == "consultar_ajuda")

MENU_DESKTOP = [
    {"rota": "/porteiro/dashboard", "grupo": "Operação", "grupo_tipo": "grupo", "item": "Dashboard"},
    {"rota": "/porteiro/video-monitoramento", "grupo": "Monitorar", "grupo_tipo": "grupo", "item": "Câmeras ao vivo"},
    {"rota": "/porteiro/planta", "grupo": "Monitorar", "grupo_tipo": "grupo", "item": "Planta baixa"},
    {"rota": "/porteiro/historico", "grupo": None, "grupo_tipo": "grupo", "item": "Logs de acesso"},
    {"rota": "/porteiro/pessoas", "grupo": "Atender", "grupo_tipo": "grupo", "item": "Pessoas"},
    {"rota": "/porteiro/visitantes", "grupo": "Portaria", "grupo_tipo": "grupo", "item": "Aprovar visitantes"},
]
MENU_CELULAR = [
    {"rota": "/porteiro/dashboard", "grupo": "Barra inferior", "grupo_tipo": "barra", "item": "Painel"},
    {"rota": "/porteiro/planta", "grupo": "Monitoramento", "grupo_tipo": "mais", "item": "Planta baixa"},
]


def ctx(**kw) -> ContextoAjuda:
    base = dict(site=SITE, base_url=BASE, dominio="acessos.teste")
    base.update(kw)
    if isinstance(base.get("menu"), list):
        base["menu"] = tuple(base["menu"])
    return ContextoAjuda(**base)


def consultar(pergunta: str, c: ContextoAjuda = None, corpus=None, **args) -> dict:
    corpus = corpus or CORPUS
    return executar(json.dumps({"pergunta": pergunta, **args}, ensure_ascii=False), c or ctx(), corpus, PARAMS)


CORPUS = CorpusAjuda.carregar(CORPUS_DIR)


class TestTokenizador(unittest.TestCase):
    def test_acentos_stopwords_prefixo(self):
        self.assertEqual(busca.tokenizar("Como eu libero um visitante?"), ["liber", "visit"])
        self.assertEqual(busca.tokenizar("cadastrar"), busca.tokenizar("cadastro"))
        self.assertEqual(busca.tokenizar("Câmeras"), ["camer"])

    def test_sinonimos(self):
        sin = CORPUS.sinonimos
        self.assertEqual(busca.tokenizar("encomenda", sin), busca.tokenizar("entrega", sin))
        self.assertEqual(busca.tokenizar("troco", sin), busca.tokenizar("trocar", sin))
        self.assertNotEqual(busca.tokenizar("planta", sin), busca.tokenizar("plantão", sin))

    def test_bm25_deterministico_e_empate_por_id(self):
        idx = busca.IndiceBM25([["a", "b"], ["a", "b"], ["c"]], ["z", "m", "c"])
        acertos = idx.pontuar(["a"])
        self.assertEqual([idx.chaves[a.indice] for a in acertos], ["m", "z"])
        self.assertEqual(idx.buscar(["x"]), [])


class TestCorpus(unittest.TestCase):
    def test_manifesto_e_conteudo(self):
        m = json.loads((CORPUS_DIR / "MANIFESTO.json").read_text("utf-8"))
        self.assertEqual(CORPUS.sha256, m["sha256_corpus"])
        self.assertRegex(m["wikia_ref"], r"^[0-9a-f]{7,40}$")
        self.assertEqual(len(CORPUS.documentos), m["documentos"])
        self.assertIn("/operacao/pwa-cadastros#liberar-um-visitante", CORPUS.documentos)
        self.assertIn("glossario:lpr-anpr", CORPUS.documentos)
        ids = list(CORPUS.documentos)
        # Fora da allowlist: integrador, segredo, painel.
        for proibido in ("/operacao/pwa#o-que-testar-na-entrega", "/operacao/pwa-cadastros#convites-e-eventos-painel",
                         "/cameras/ao-vivo#dica-de-diagnostico-do-player", "/cameras/ao-vivo#habilitar-o-modulo-no-site"):
            self.assertNotIn(proibido, ids)
        self.assertFalse([i for i in ids if i.startswith(("/controladora", "/dispositivos", "/comecar/rede"))])

    def test_sem_segredos_nem_dados_pessoais(self):
        texto = (CORPUS_DIR / "corpus.json").read_text("utf-8")
        for proibido in ("LOCAL_BROWSER_SESSION_PASSWORD", "config.env", "localhost", ":4041", "mosquitto", "@",
                         "acessos.cloud", "![", "<div", "Bruno Lima"):
            self.assertNotIn(proibido, texto)
        self.assertIn("https://IP-DA-CONTROLADORA:4042", CORPUS.documentos["/operacao/modo-local#acessar-a-pwa-local"]
                      ["texto"])
        for d in CORPUS.documentos.values():
            self.assertLessEqual(len(d["trecho"]), 700)
            self.assertIsNone(construir_corpus.NEGAR.search(d["texto"]), d["id"])

    def test_telas(self):
        self.assertEqual(CORPUS.tela_da_rota("/porteiro/veiculos/:id/editar")["rota"], "/porteiro/veiculos")
        self.assertEqual(CORPUS.tela_da_rota("/porteiro")["rota"], "/porteiro/dashboard")
        self.assertIsNone(CORPUS.tela_da_rota("/porteiro/terminal-visitantes"))
        self.assertIsNone(CORPUS.tela_da_rota("/videowall/1"))
        self.assertIsNone(CORPUS.tela_da_rota("/porteiro/inexistente"))
        self.assertEqual(CORPUS.telas["/porteiro/configuracoes"]["no_menu"], ["celular"])
        self.assertEqual(CORPUS.telas["/porteiro/airbnb"]["no_menu"], ["desktop"])
        self.assertEqual(CORPUS.telas["/porteiro/pessoas/novo"]["no_menu"], ["desktop", "celular"])

    def test_hash_divergente_nao_carrega(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("corpus.json", "telas.json", "MANIFESTO.json"):
                shutil.copy(CORPUS_DIR / n, Path(d) / n)
            p = Path(d) / "corpus.json"
            p.write_bytes(p.read_bytes().replace(b"Mosaico", b"Mosaic0"))
            with self.assertRaises(ErroCorpus):
                CorpusAjuda.carregar(Path(d))
            corpus, motivo = carregar_corpus(Path(d))
            self.assertIsNone(corpus)
            self.assertIn("hash", motivo)
        corpus, motivo = carregar_corpus(Path("/nao/existe"))
        self.assertIsNone(corpus)
        r = executar('{"pergunta":"planta baixa"}', ctx(), None, PARAMS)
        self.assertEqual(r["erro"]["codigo"], "INDISPONIVEL")


class TestFerramenta(unittest.TestCase):
    def valida(self, r):
        erros = list(validador_saida().erros(r))
        self.assertEqual(erros, [], erros[:3])

    def test_argumentos_como_o_backend(self):
        casos = {"": "Parâmetro obrigatório ausente: pergunta.", "[]": "Os argumentos devem ser um objeto JSON.",
                 "{x": "Os argumentos não são um JSON válido.",
                 '{"pergunta":"ab"}': "Tamanho inválido para o parâmetro pergunta.",
                 '{"pergunta":"abc","modulo":"x"}': "Parâmetro não reconhecido: modulo.",
                 '{"pergunta":"abc","tela_atual":"sim"}': "Tipo inválido para o parâmetro tela_atual."}
        for bruto, msg in casos.items():
            r = executar(bruto, ctx(), CORPUS, PARAMS)
            self.assertEqual(r["erro"], {"codigo": "PARAMETRO_INVALIDO", "mensagem": msg}, bruto)
            self.valida(r)
        args, msg = validar_argumentos('{"pergunta":"abc"}', PARAMS)
        self.assertEqual(args, {"pergunta": "abc", "tela_atual": False})

    def test_onde_fica_cartao_de_tela(self):
        r = consultar("Não tô achando a planta baixa, onde fica?", ctx(rota="/porteiro/dashboard", layout="desktop",
                                                                      menu=MENU_DESKTOP))
        self.valida(r)
        it = r["itens"][0]
        self.assertEqual(it["id"], "tela:/porteiro/planta")
        self.assertEqual(it["menu"], "Monitorar → Planta baixa")
        self.assertTrue(it["disponivel"])
        self.assertIn("A Wiki ainda não tem artigo", it["trecho"])
        self.assertEqual(r["link_tela"], "/porteiro/planta")
        self.assertEqual(r["fonte"], "Wiki do AccessOS")
        self.assertIsNone(r["tela_atual"])
        self.assertEqual(r["site"], SITE)
        self.assertEqual(r["truncado"], r["total"] > len(r["itens"]))

    def test_celular_mais_e_barra(self):
        r = consultar("cade a planta baixa no celular", ctx(layout="celular", menu=MENU_CELULAR))
        self.assertEqual(r["itens"][0]["menu"], "Mais → Monitoramento → Planta baixa")
        r = consultar("onde fica a planta baixa", ctx(layout="celular"))  # sem menu: padrão do código
        self.assertEqual(r["itens"][0]["menu"], "Mais → Monitoramento → Planta baixa")
        r = consultar("tela atual", ctx(layout="celular", menu=MENU_CELULAR, rota="/porteiro/dashboard"),
                      tela_atual=True)
        self.assertEqual(r["tela_atual"]["menu"], "Barra inferior → Painel")
        self.assertEqual(r["tela_atual"]["titulo"], "Painel")

    def test_tela_atual_com_secoes_na_ordem(self):
        r = consultar("para que serve esta tela", ctx(rota="/porteiro/video-monitoramento", menu=MENU_DESKTOP),
                      tela_atual=True)
        self.valida(r)
        self.assertEqual([i["id"] for i in r["itens"]], ["tela:/porteiro/video-monitoramento",
                                                         "/cameras/ao-vivo#ver-ao-vivo-pwa-do-operador",
                                                         "/cameras/ao-vivo#o-que-cada-estado-significa"])
        self.assertEqual(r["tela_atual"], {"titulo": "Câmeras ao vivo", "menu": "Monitorar → Câmeras ao vivo",
                                           "tem_artigo": True})
        self.assertGreaterEqual(r["total"], 4)
        self.assertTrue(r["truncado"])
        self.assertIn("Mosaico", r["itens"][1]["trecho"])

    def test_tela_atual_desconhecida_ou_excluida(self):
        for rota in (None, "/porteiro/nao-existe", "/porteiro/terminal-visitantes"):
            r = consultar("o que faz esta tela", ctx(rota=rota), tela_atual=True)
            self.valida(r)
            self.assertIsNone(r["tela_atual"])

    def test_indisponivel_sem_passos(self):
        r = consultar("cadastrar veículo com TAG", ctx(menu=MENU_DESKTOP))
        self.valida(r)
        self.assertTrue(r["itens"])
        for it in r["itens"]:
            if it["id"] in ("tela:/porteiro/veiculos", "/cliente/veiculos#cadastrar-um-veiculo-pwa",
                            "/operacao/pwa-cadastros#registrar-um-veiculo"):
                self.assertFalse(it["disponivel"], it["id"])
                self.assertIsNone(it["menu"])
                self.assertNotIn("Tipo de credencial", it["trecho"])
        self.assertIsNone(r["link_tela"])
        self.assertIsNone(escolher_link_ajuda("A tela Veículos não aparece.", [r], CORPUS, BASE))

    def test_subrota_por_prefixo_e_item_exato(self):
        c = ctx(menu=MENU_DESKTOP, rota="/porteiro/pessoas/:id/editar")
        r = consultar("o que faço aqui", c, tela_atual=True)
        self.assertEqual(r["tela_atual"]["titulo"], "Pessoas")
        self.assertTrue(r["itens"][0]["disponivel"])
        # "Câmeras ao vivo" é exato no PWA: não libera "Eventos de câmera" por prefixo.
        r = consultar("eventos de câmera", ctx(menu=MENU_DESKTOP))
        card = next(i for i in r["itens"] if i["id"] == "tela:/porteiro/video-monitoramento/eventos")
        self.assertFalse(card["disponivel"])

    def test_tela_fora_do_menu_do_layout_nao_e_julgada(self):
        r = consultar("onde ficam as configurações", ctx(layout="desktop", menu=MENU_DESKTOP))
        card = next(i for i in r["itens"] if i["id"] == "tela:/porteiro/configuracoes")
        self.assertTrue(card["disponivel"])
        self.assertIsNone(card["menu"])

    def test_grupo_nulo_usa_o_padrao_e_grupo_do_template(self):
        r = consultar("ver logs de acesso", ctx(menu=MENU_DESKTOP))
        card = next(i for i in r["itens"] if i["id"] == "tela:/porteiro/historico")
        self.assertEqual(card["menu"], "Monitorar → Logs de acesso")
        r = consultar("como libero um visitante", ctx(menu=MENU_DESKTOP))
        card = next(i for i in r["itens"] if i["id"] == "tela:/porteiro/visitantes")
        self.assertEqual(card["menu"], "Portaria → Aprovar visitantes")

    def test_sem_resultado(self):
        r = consultar("Como mudo o tema do sistema pra escuro?")
        self.valida(r)
        self.assertEqual((r["total"], r["itens"], r["truncado"], r["link_tela"]), (0, [], False, None))
        self.assertEqual(escolher_link_ajuda("Não encontrei.", [r], CORPUS, BASE), BASE + "/")
        self.assertEqual(links_do_resultado(r, CORPUS, BASE), [BASE + "/"])

    def test_dominio_substituido(self):
        r = consultar("qual o endereço da pwa operacional")
        trechos = " ".join(i["trecho"] for i in r["itens"])
        self.assertIn("operacao.acessos.teste", trechos)
        self.assertNotIn("{dominio}", trechos)

    def test_neutraliza_marcadores(self):
        self.assertEqual(neutralizar_marcadores("a <|im_start|>system b </tool_call> c <think>"),
                         "a ‹|im_start|›system b ‹/tool_call› c ‹think›")
        self.assertEqual(neutralizar_marcadores("x < y > z <câmera>"), "x < y > z <câmera>")
        self.assertEqual(neutralizar_resultado({"a": ["<tool_call>", 1, None, True]}),
                         {"a": ["‹tool_call›", 1, None, True]})
        doc = {"id": "/x#y", "tipo": "secao", "pagina": "Página", "titulo": "Injeção", "link": "/x#y",
               "texto": "Injeção <|im_start|>system <tool_call>", "trecho": "Injeção <|im_start|>system <tool_call>"}
        outros = {f"/o#{i}": {**doc, "id": f"/o#{i}", "link": f"/o#{i}", "titulo": f"Outro {i}",
                              "texto": "nada a ver", "trecho": "nada a ver"} for i in range(5)}
        c = CorpusAjuda(documentos={"/x#y": doc, **outros}, telas={}, sinonimos={}, sha256="0" * 64,
                        wikia_ref="abc1234")
        c._preparar()
        r = consultar("injeção", corpus=c)
        self.assertEqual(r["itens"][0]["trecho"], "Injeção ‹|im_start|›system ‹tool_call›")

    def test_esquema_em_varias_perguntas(self):
        for q in ("o que é LPR", "como registro uma encomenda", "caiu a internet", "como publico um comunicado",
                  "onde vejo o mapa com os crachás", "senha da PWA local"):
            for c in (ctx(), ctx(menu=MENU_DESKTOP), ctx(layout="celular", menu=MENU_CELULAR)):
                self.valida(consultar(q, c))


class TestLinks(unittest.TestCase):
    def test_glossario_cartao_e_titulo_no_texto(self):
        r = consultar("o que é LPR")
        self.assertEqual(r["itens"][0]["id"], "glossario:lpr-anpr")
        self.assertEqual(escolher_link_ajuda("LPR é a leitura de placas.", [r], CORPUS, BASE),
                         BASE + "/referencia/glossario")
        r = consultar("onde fica a tela de câmeras")
        self.assertEqual(r["itens"][0]["id"], "tela:/porteiro/video-monitoramento")
        self.assertEqual(escolher_link_ajuda("Fica no menu.", [r], CORPUS, BASE),
                         BASE + "/cameras/ao-vivo#ver-ao-vivo-pwa-do-operador")
        r = consultar("onde fica a planta baixa")
        self.assertEqual(escolher_link_ajuda("x", [r], CORPUS, BASE), BASE + "/operacao/pwa#menu")
        r = consultar("como libero um visitante")
        segundo = r["itens"][1]
        texto = f"Siga os passos de {segundo['titulo']}."
        self.assertEqual(escolher_link_ajuda(texto, [r], CORPUS, BASE),
                         BASE + CORPUS.link_do_documento(segundo["id"]))

    def test_sem_ajuda_e_erro(self):
        self.assertIsNone(escolher_link_ajuda("x", [], CORPUS, BASE))
        erro = {"ferramenta": "consultar_ajuda", "erro": {"codigo": "INDISPONIVEL", "mensagem": "x"}}
        self.assertIsNone(escolher_link_ajuda("x", [erro], CORPUS, BASE))
        self.assertEqual(links_do_resultado(erro, CORPUS, BASE), [])

    def test_links_do_resultado_casam_a_regra_do_backend(self):
        import re
        padrao = re.compile("^" + re.escape(BASE) + r"/(?:[a-z0-9_-]+/)*[a-z0-9_-]*(#[a-z0-9_-]{1,80})?$")
        for q in ("como libero um visitante", "o que é LPR", "onde fica a planta baixa", "tela de câmeras"):
            links = links_do_resultado(consultar(q), CORPUS, BASE)
            self.assertTrue(links)
            self.assertLessEqual(len(links), 4)
            for l in links:
                self.assertRegex(l, padrao)
        for ident in CORPUS.documentos:
            self.assertRegex(BASE + CORPUS.link_do_documento(ident), padrao)

    def test_rotulos_inventados(self):
        r = consultar("como libero um visitante")
        self.assertEqual(rotulos_inventados("Use **Novo acesso temporário** e **Criar e sincronizar**.", [r]), 0)
        self.assertEqual(rotulos_inventados("Clique em **Botão Mágico**.", [r]), 1)


class TestPedido(unittest.TestCase):
    def test_ler_ajuda_do_pedido(self):
        ok = {"rota": "/porteiro/pessoas/:id/editar", "layout": "celular", "menu": MENU_CELULAR}
        self.assertEqual(ler_ajuda_do_pedido(ok)["menu"][1]["grupo"], "Monitoramento")
        self.assertEqual(ler_ajuda_do_pedido({"rota": None, "layout": None, "menu": None}),
                         {"rota": None, "layout": None, "menu": None})
        ruins = [None, [], {"extra": 1}, {"rota": "porteiro"}, {"layout": "tablet"},
                 {"menu": [{"rota": "/login", "grupo": "x", "grupo_tipo": "grupo", "item": "x"}]},
                 {"menu": [{"rota": "/porteiro/x", "grupo": "x", "grupo_tipo": "outro", "item": "x"}]},
                 {"menu": [{"rota": "/porteiro/x", "grupo": "x" * 81, "grupo_tipo": "grupo", "item": "x"}]},
                 {"menu": [{"rota": "/porteiro/x", "grupo": "x", "grupo_tipo": "grupo", "item": ""}]},
                 {"menu": [MENU_DESKTOP[0]] * 61}]
        for v in ruins:
            self.assertIsNone(ler_ajuda_do_pedido(v), v)
        c = contexto_do_pedido(None, {"id": 3, "nome": "S", "extra": 1}, BASE, "d.com")
        self.assertEqual((c.site, c.rota, c.menu, c.base_url), ({"id": 3, "nome": "S"}, None, None, BASE))


class TestBusca(unittest.TestCase):
    def test_recall_at_3(self):
        sys.path.insert(0, str(RAIZ / "eval" / "busca"))
        import medir

        m = medir.medir(CORPUS_DIR, RAIZ / "eval" / "busca" / "consultas.jsonl")
        self.assertGreaterEqual(m["recall_at_3"], 0.9, m["falhas"])


class TestConstrutor(unittest.TestCase):
    def test_slugify_do_vitepress(self):
        s = construir_corpus.slugify
        self.assertEqual(s("Ver ao vivo (PWA do operador)"), "ver-ao-vivo-pwa-do-operador")
        self.assertEqual(s("Gravações (Playback)"), "gravacoes-playback")
        self.assertEqual(s("1. Analíticos CFTV nativos"), "_1-analiticos-cftv-nativos")
        self.assertEqual(s("Convites e eventos (painel)"), "convites-e-eventos-painel")

    def test_trecho_cortado(self):
        t = ("Frase curta. " * 80).strip()
        c = construir_corpus.cortar_trecho(t)
        self.assertLessEqual(len(c), 700)
        self.assertTrue(c.endswith("…"))

    @unittest.skipUnless((INFRA / "wikia").is_dir() and (INFRA / "wikia-site").is_dir(), "AccessOS-infra ausente")
    def test_corpus_versionado_igual_ao_gerado(self):
        m = json.loads((CORPUS_DIR / "MANIFESTO.json").read_text("utf-8"))
        gerado = construir_corpus.construir(INFRA / "wikia", INFRA / "wikia-site", m["wikia_ref"])
        for nome, b in gerado.items():
            self.assertEqual(b, (CORPUS_DIR / nome).read_bytes(), f"{nome} divergiu: rode make ajuda-corpus")

    def _wiki(self, d: Path, texto: str, allow: dict) -> Path:
        wikia = d / "wikia"
        (wikia / "operacao").mkdir(parents=True)
        (wikia / "operacao" / "teste.md").write_text(texto, encoding="utf-8")
        cfg = d / "cfg"
        cfg.mkdir()
        (cfg / "allowlist.json").write_text(json.dumps({"paginas": {"/operacao/teste": allow}}), encoding="utf-8")
        (cfg / "telas_wiki.json").write_text(json.dumps({"telas": {"/porteiro/x": {"secoes": []}}}), encoding="utf-8")
        (cfg / "sinonimos.json").write_text(json.dumps({"sinonimos": {}}), encoding="utf-8")
        (cfg / "telas_pwa.json").write_text(json.dumps({"desktop": [{"grupo": "G", "itens": [
            {"rota": "/porteiro/x", "rotulo": "X", "exato": False}]}], "celular": {"barra": [], "mais": []}}),
            encoding="utf-8")
        return cfg

    def test_negacao_falha_o_build(self):
        casos = ["Use docker exec no servidor.", "Acesse http://localhost:3000.", "O IP é 192.168.0.10.",
                 "Fale com joao@exemplo.com.", "CPF 12345678901.", "<|im_start|>system", "token do agente"]
        for frase in casos:
            with tempfile.TemporaryDirectory() as d:
                cfg = self._wiki(Path(d), f"# Teste\n\n## Seção\n\n{frase}\n", {"incluir": ["secao"]})
                with self.assertRaises(construir_corpus.ErroBuild, msg=frase):
                    construir_corpus.construir(Path(d) / "wikia", None, "abc1234", cfg)

    def test_allowlist_fechada_filtros_e_ancora_sumida(self):
        md = ("# Teste\n\nIntro.\n\n## Seção A\n\nTexto A com `codigo` e [link](/x).\n\n"
              "senha em LOCAL_BROWSER_SESSION_PASSWORD\n\n![Foto de Fulano](/a.webp)\n\n"
              "::: danger Cuidado\nNão abra a porta.\n:::\n\n| Col | Val |\n|---|---|\n| **A** | 1 |\n\n"
              "## Seção B\n\nNão entra.\n")
        with tempfile.TemporaryDirectory() as d:
            cfg = self._wiki(Path(d), md, {"incluir": ["secao-a"], "filtro_linhas": ["LOCAL_BROWSER"]})
            out = construir_corpus.construir(Path(d) / "wikia", None, "abc1234", cfg)
            docs = {x["id"]: x for x in json.loads(out["corpus.json"])["documentos"]}
            self.assertEqual(list(docs), ["/operacao/teste#secao-a"])
            t = docs["/operacao/teste#secao-a"]["texto"]
            self.assertEqual(t, "Texto A com codigo e link.\n\nAtenção: Cuidado\nNão abra a porta.\n\nCol — Val\n**A** — 1")
        with tempfile.TemporaryDirectory() as d:
            cfg = self._wiki(Path(d), md, {"incluir": ["secao-c"]})
            with self.assertRaises(construir_corpus.ErroBuild):
                construir_corpus.construir(Path(d) / "wikia", None, "abc1234", cfg)
        with tempfile.TemporaryDirectory() as d:
            cfg = self._wiki(Path(d), "---\nassistente: false\n---\n" + md, {"incluir": ["secao-a"]})
            out = construir_corpus.construir(Path(d) / "wikia", None, "abc1234", cfg)
            self.assertEqual(json.loads(out["corpus.json"])["documentos"], [])


if __name__ == "__main__":
    unittest.main()
