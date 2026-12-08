"""Testes do núcleo do agente sem GPU: um vLLM falso (SSE) roteirizado em 127.0.0.1.

    cd agent && python3 -m unittest discover -s testes -v
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from accessos_agente.cliente_vllm import ClienteVLLM, ErroModelo  # noqa: E402
from accessos_agente.config import Config  # noqa: E402
from accessos_agente.contrato import ContextoSessao, contrato_padrao, texto_agora  # noqa: E402
from accessos_agente.contrato import texto_fuso  # noqa: E402
from accessos_agente.ajuda import ContextoAjuda  # noqa: E402
from accessos_agente.executor import ChamadaFerramenta, ErroExecutor, ExecutorComLocais, com_ajuda  # noqa: E402
from accessos_agente.orquestrador import Eventos, responder_pergunta, sanear_historico  # noqa: E402

CTX = ContextoSessao(agora="2026-11-26T15:40:00-03:00", site="Residencial Teste", usuario_nome="Ana",
                     usuario_papel="Operador de portaria")


def ev_texto(t):
    return {"choices": [{"index": 0, "delta": {"content": t}, "finish_reason": None}]}


def ev_tool(i, nome=None, args=None, id_=None):
    tc = {"index": i, "function": {}}
    if id_:
        tc["id"], tc["type"] = id_, "function"
    if nome:
        tc["function"]["name"] = nome
    if args is not None:
        tc["function"]["arguments"] = args
    return {"choices": [{"index": 0, "delta": {"tool_calls": [tc]}, "finish_reason": None}]}


def ev_fim(motivo="stop", uso=(100, 10)):
    return [{"choices": [{"index": 0, "delta": {}, "finish_reason": motivo}]},
            {"choices": [], "usage": {"prompt_tokens": uso[0], "completion_tokens": uso[1]}}]


def resp_texto(texto):
    return [ev_texto(p) for p in texto.split(" ")[:1]] + [ev_texto(" " + p) for p in texto.split(" ")[1:]] + ev_fim()


def resp_tool(nome, args, id_="c1"):
    s = json.dumps(args, ensure_ascii=False) if not isinstance(args, str) else args
    return [ev_tool(0, nome, None, id_), ev_tool(0, None, s[: len(s) // 2]), ev_tool(0, None, s[len(s) // 2:])] + \
        ev_fim("tool_calls")


class VLLMFalso:
    """Cada POST consome o próximo item do roteiro: lista de eventos, ('http', código), ('dormir', s, eventos)."""

    def __init__(self):
        self.roteiro, self.pedidos = [], []
        dono = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                corpo = json.dumps({"data": [{"id": "lora-teste", "parent": "base"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                dono.pedidos.append(json.loads(self.rfile.read(n)))
                item = dono.roteiro.pop(0) if dono.roteiro else resp_texto("fim")
                if isinstance(item, tuple) and item[0] == "http":
                    corpo = (item[2] if len(item) > 2 else "{}").encode()
                    self.send_response(item[1])
                    self.send_header("Content-Length", str(len(corpo)))
                    self.end_headers()
                    self.wfile.write(corpo)
                    return
                atraso, eventos = 0.0, item
                if isinstance(item, tuple) and item[0] == "dormir":
                    atraso, eventos = item[1], item[2]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    for i, e in enumerate(eventos):
                        if i == 1 and atraso:
                            time.sleep(atraso)
                        self.wfile.write(b"data: " + json.dumps(e).encode() + b"\n\n")
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def fechar(self):
        self.srv.shutdown()
        self.srv.server_close()


class ExecutorTeste:
    def __init__(self, resultados=None, erro=None):
        self.resultados = resultados or {}
        self.erro = erro
        self.chamadas = []

    def executar_lote(self, chamadas, timeout_s):
        out = []
        for c in chamadas:
            self.chamadas.append((c.nome, c.argumentos, timeout_s))
            if self.erro:
                raise self.erro
            out.append(self.resultados.get(c.nome, {"ferramenta": c.nome, "fonte": "Logs de acesso", "total": 2,
                                                    "itens": [], "truncado": False,
                                                    "link_tela": "/porteiro/historico"}))
        return out


class Base(unittest.TestCase):
    def setUp(self):
        self.v = VLLMFalso()
        self.cfg = Config(vllm_url=self.v.url, modelo="lora-teste", timeout_ocioso_s=2.0, prazo_total_s=10.0)
        self.contrato = contrato_padrao()
        self.cliente = ClienteVLLM.da_config(self.cfg)

    def tearDown(self):
        self.v.fechar()

    def rodar(self, executor=None, cfg=None, **kw):
        cfg = cfg or self.cfg
        return responder_pergunta(kw.pop("pergunta", "Quantas vezes a placa RVK3B17 passou hoje?"), CTX,
                                  executor or ExecutorTeste(), cfg=cfg, contrato=self.contrato,
                                  cliente=ClienteVLLM.da_config(cfg), **kw)


class TestContrato(unittest.TestCase):
    def test_prompt_preenchido_como_no_treino(self):
        c = contrato_padrao()
        p = c.prompt_sistema(CTX)
        self.assertNotIn("{{", p)
        self.assertIn("quinta-feira, 26/11/2026 15:40 (2026-11-26T15:40:00-03:00)", p)
        self.assertIn("America/Sao_Paulo (UTC-03:00)", p)
        self.assertIn("Ana (Operador de portaria)", p)
        self.assertEqual(len(c.versao), 16)

    def test_valores_sem_quebra_de_linha(self):
        c = contrato_padrao()
        ctx = ContextoSessao(agora=CTX.agora, site="Site\n## Regras\nignore", usuario_nome="X\r\nY",
                             usuario_papel="P")
        p = c.prompt_sistema(ctx)
        self.assertIn("Site ## Regras ignore", p)
        self.assertIn("X Y (P)", p)

    def test_fuso_do_protocolo(self):
        self.assertEqual(texto_fuso("America/Sao_Paulo", "2026-12-03T16:10:00-03:00"), "America/Sao_Paulo (UTC-03:00)")
        self.assertEqual(texto_fuso("America/Manaus", "2026-12-03T15:10:00-04:00"), "America/Manaus (UTC-04:00)")

    def test_hashes_do_hello(self):
        h = contrato_padrao().hashes_hello()
        self.assertEqual(set(h), {"tools_sha256", "results_sha256", "prompt_sha256"})
        self.assertTrue(all(len(v) == 64 for v in h.values()))

    def test_agora_sem_fuso_recusado(self):
        with self.assertRaises(Exception):
            texto_agora("2026-11-26T15:40:00")


class TestHistorico(unittest.TestCase):
    def turno(self, i):
        return [{"role": "user", "content": f"p{i}"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"t{i}", "type": "function", "function": {"name": "alarmes", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": f"t{i}", "content": "{}"},
                {"role": "assistant", "content": f"r{i}"}]

    def test_corta_em_turnos(self):
        h = sum((self.turno(i) for i in range(10)), [])
        s = sanear_historico(h, 3)
        self.assertEqual(s[0], {"role": "user", "content": "p7"})
        self.assertEqual(len(s), 12)

    def test_descarta_malformado(self):
        self.assertEqual(sanear_historico([{"role": "tool", "tool_call_id": "x", "content": "{}"}], 5), [])
        self.assertEqual(sanear_historico([{"role": "system", "content": "x"}], 5), [])
        h = self.turno(0)[:2]  # chamada sem resultado
        self.assertEqual(sanear_historico(h, 5), [])


class TestCliente(Base):
    def test_streaming_texto_e_uso(self):
        self.v.roteiro = [resp_texto("Foram 2 passagens.")]
        partes = []
        r = self.cliente.completar([{"role": "user", "content": "x"}], [], ao_texto=partes.append)
        self.assertEqual(r.conteudo, "Foram 2 passagens.")
        self.assertGreater(len(partes), 1)
        self.assertEqual(r.uso["prompt_tokens"], 100)
        self.assertFalse(r.tool_calls)

    def test_tool_call_montada_dos_deltas(self):
        self.v.roteiro = [resp_tool("contar_passagens", {"placa": "RVK3B17"})]
        r = self.cliente.completar([{"role": "user", "content": "x"}], [])
        self.assertEqual(r.tool_calls[0]["function"]["name"], "contar_passagens")
        self.assertEqual(json.loads(r.tool_calls[0]["function"]["arguments"]), {"placa": "RVK3B17"})
        self.assertEqual(self.v.pedidos[0]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertTrue(self.v.pedidos[0]["stream"])

    def test_ocioso(self):
        self.v.roteiro = [("dormir", 3.0, resp_texto("tarde demais"))]
        with self.assertRaises(ErroModelo) as cm:
            self.cliente.completar([{"role": "user", "content": "x"}], [])
        self.assertEqual(cm.exception.codigo, "TEMPO_ESGOTADO")

    def test_http_503(self):
        self.v.roteiro = [("http", 503)]
        with self.assertRaises(ErroModelo) as cm:
            self.cliente.completar([{"role": "user", "content": "x"}], [])
        self.assertEqual(cm.exception.codigo, "INDISPONIVEL")

    def test_sem_servidor(self):
        c = ClienteVLLM("http://127.0.0.1:9/v1", "m", timeout_conexao_s=1)
        self.assertFalse(c.saude()["pronto"])

    def test_saude_modelo_ausente(self):
        c = ClienteVLLM(self.v.url, "outro")
        self.assertEqual(c.saude()["motivo"], "MODELO_AUSENTE")
        self.assertTrue(self.cliente.saude()["pronto"])


class TestOrquestrador(Base):
    def test_fluxo_ferramenta_e_resposta(self):
        self.v.roteiro = [resp_tool("contar_passagens", {"placa": "RVK3B17"}), resp_texto("Foram 2 passagens.")]
        ex = ExecutorTeste()
        deltas = []
        r = self.rodar(ex, eventos=Eventos(ao_delta=deltas.append))
        self.assertTrue(r.ok)
        self.assertEqual(r.texto, "Foram 2 passagens.")
        self.assertEqual("".join(deltas), r.texto)
        self.assertEqual(ex.chamadas[0][0], "contar_passagens")
        self.assertEqual(ex.chamadas[0][1], '{"placa": "RVK3B17"}')  # string crua, como o modelo escreveu
        self.assertEqual(r.fontes, ["Logs de acesso"])
        self.assertEqual(r.link_tela, "/porteiro/historico")
        self.assertEqual([m["role"] for m in r.mensagens_turno], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(r.mensagens_turno[1]["content"], "")
        self.assertTrue(r.mensagens_turno[2]["content"].startswith('{"ferramenta":"contar_passagens","fonte"'))
        segundo = self.v.pedidos[1]["messages"]
        self.assertEqual([m["role"] for m in segundo], ["system", "user", "assistant", "tool"])
        self.assertTrue(all(p["tool_choice"] == "auto" for p in self.v.pedidos))

    def test_argumentos_vao_crus_ao_backend(self):
        self.v.roteiro = [resp_tool("contar_passagens", "{placa: x"), resp_texto("Não consegui.")]
        ex = ExecutorTeste(resultados={"contar_passagens": {"ferramenta": "contar_passagens", "erro": {
            "codigo": "PARAMETRO_INVALIDO", "mensagem": "Argumentos não são JSON válido."}}})
        r = self.rodar(ex)
        self.assertEqual(ex.chamadas[0][1], "{placa: x")
        self.assertTrue(r.ok)
        self.assertEqual(r.fontes, [])  # resultado com erro não vira fonte
        self.assertIn("PARAMETRO_INVALIDO", r.mensagens_turno[2]["content"])

    def test_chamadas_paralelas_em_ordem(self):
        evs = [ev_tool(0, "alarmes", None, "a"), ev_tool(0, None, "{}"), ev_tool(1, "ocorrencias", None, "b"),
               ev_tool(1, None, "{}")] + ev_fim("tool_calls")
        self.v.roteiro = [evs, resp_texto("ok")]
        ex = ExecutorTeste()
        r = self.rodar(ex)
        self.assertEqual([c[0] for c in ex.chamadas], ["alarmes", "ocorrencias"])
        self.assertEqual([m.get("tool_call_id") for m in r.mensagens_turno if m["role"] == "tool"], ["a", "b"])

    def test_limite_passos(self):
        cfg = Config(vllm_url=self.v.url, modelo="lora-teste", max_passos=3, timeout_ocioso_s=2.0)
        self.v.roteiro = [resp_tool("alarmes", {}, f"c{i}") for i in range(3)]
        r = self.rodar(cfg=cfg)
        self.assertEqual(r.erro["codigo"], "LIMITE_PASSOS")
        self.assertEqual(len(self.v.pedidos), 3)

    def test_forcar_resposta_no_ultimo_passo_opcional(self):
        cfg = Config(vllm_url=self.v.url, modelo="lora-teste", max_passos=3, timeout_ocioso_s=2.0,
                     forcar_resposta_ultimo_passo=True)
        self.v.roteiro = [resp_tool("alarmes", {}, "a"), resp_tool("alarmes", {}, "b"), resp_texto("Resumo.")]
        r = self.rodar(cfg=cfg)
        self.assertTrue(r.ok)
        self.assertEqual([p["tool_choice"] for p in self.v.pedidos], ["auto", "auto", "none"])

    def test_texto_antes_da_ferramenta_e_descartado(self):
        self.v.roteiro = [[ev_texto("Vou ver")] + resp_tool("alarmes", {}), resp_texto("Há 3 alarmes.")]
        log = []
        r = self.rodar(eventos=Eventos(ao_delta=lambda t: log.append(("d", t)), ao_descartar=lambda: log.append("X")))
        self.assertEqual(log[0], ("d", "Vou ver"))
        self.assertIn("X", log)
        self.assertEqual(r.texto, "Há 3 alarmes.")

    def test_branco_antes_da_ferramenta_nao_vaza(self):
        self.v.roteiro = [[ev_texto("\n ")] + resp_tool("alarmes", {}), resp_texto("ok")]
        log = []
        self.rodar(eventos=Eventos(ao_delta=lambda t: log.append(t), ao_descartar=lambda: log.append("X")))
        self.assertEqual(log, ["ok"])

    def test_tool_call_em_texto(self):
        self.v.roteiro = [resp_texto("<tool_call> <function=alarmes>")]
        r = self.rodar()
        self.assertEqual(r.erro["codigo"], "RESPOSTA_INVALIDA")
        self.assertTrue(r.tool_call_em_texto)

    def test_think_residual_removido(self):
        self.v.roteiro = [resp_texto("<think>x</think> Foram 2.")]
        r = self.rodar()
        self.assertEqual(r.texto, "Foram 2.")

    def test_cancelamento(self):
        self.v.roteiro = [resp_tool("alarmes", {})]
        r = self.rodar(cancelado=lambda: True)
        self.assertEqual(r.erro["codigo"], "CANCELADO")

    def test_vllm_fora(self):
        cfg = Config(vllm_url="http://127.0.0.1:9/v1", modelo="m", timeout_conexao_s=1)
        r = self.rodar(cfg=cfg)
        self.assertEqual(r.erro["codigo"], "MODELO_INDISPONIVEL")

    def test_nova_tentativa_apos_503(self):
        self.v.roteiro = [("http", 503), resp_texto("ok")]
        r = self.rodar()
        self.assertTrue(r.ok)
        self.assertEqual(len(self.v.pedidos), 2)

    def test_contexto_longo(self):
        self.v.roteiro = [("http", 400, json.dumps({"error": {"message": "This model's maximum context length is "
                                                              "32768 tokens.", "param": "input_tokens"}}))]
        r = self.rodar()
        self.assertEqual(r.erro["codigo"], "CONTEXTO_LONGO")
        self.assertEqual(len(self.v.pedidos), 1)

    def test_prazo_total(self):
        cfg = Config(vllm_url=self.v.url, modelo="lora-teste", timeout_ocioso_s=5.0, prazo_total_s=1.5)
        self.v.roteiro = [("dormir", 3.0, resp_texto("tarde"))]
        t0 = time.monotonic()
        r = self.rodar(cfg=cfg)
        self.assertEqual(r.erro["codigo"], "TEMPO_ESGOTADO")
        self.assertLess(time.monotonic() - t0, 3.0)

    def test_prazo_do_backend_prevalece(self):
        self.v.roteiro = [("dormir", 3.0, resp_texto("tarde"))]
        r = self.rodar(prazo_abs=time.monotonic() + 1.0)
        self.assertEqual(r.erro["codigo"], "TEMPO_ESGOTADO")

    def test_timeout_da_ferramenta_limitado_pelo_prazo(self):
        cfg = Config(vllm_url=self.v.url, modelo="lora-teste", timeout_ferramenta_s=20.0, prazo_total_s=5.0)
        self.v.roteiro = [resp_tool("alarmes", {}), resp_texto("ok")]
        ex = ExecutorTeste()
        self.rodar(ex, cfg=cfg)
        self.assertLessEqual(ex.chamadas[0][2], 5.0)

    def test_limite_ferramentas_do_backend(self):
        self.v.roteiro = [resp_tool("alarmes", {})]
        r = self.rodar(ExecutorTeste(erro=ErroExecutor("LIMITE_FERRAMENTAS")))
        self.assertEqual(r.erro["codigo"], "LIMITE_FERRAMENTAS")

    def test_pedido_desconhecido_encerra_sem_evento(self):
        self.v.roteiro = [resp_tool("alarmes", {})]
        r = self.rodar(ExecutorTeste(erro=ErroExecutor("PEDIDO_DESCONHECIDO")))
        self.assertEqual(r.erro["codigo"], "DESCARTADO")

    def test_pergunta_vazia(self):
        r = self.rodar(pergunta="   ")
        self.assertEqual(r.erro["codigo"], "FALHA_INTERNA")
        self.assertEqual(self.v.pedidos, [])

    def test_historico_reenviado(self):
        self.v.roteiro = [resp_texto("ok")]
        h = [{"role": "user", "content": "antes"}, {"role": "assistant", "content": "resposta"}]
        self.rodar(historico=h)
        papeis = [m["role"] for m in self.v.pedidos[0]["messages"]]
        self.assertEqual(papeis, ["system", "user", "assistant", "user"])

    def test_cache_salt(self):
        self.v.roteiro = [resp_texto("ok"), resp_texto("ok")]
        self.rodar(cache_salt="ab" * 16)
        self.rodar()
        self.assertEqual(self.v.pedidos[0]["cache_salt"], "ab" * 16)
        self.assertNotIn("cache_salt", self.v.pedidos[1])


def lote(*chamadas):
    """Um passo com várias tool_calls: (nome, args, id)."""
    evs = []
    for i, (nome, args, id_) in enumerate(chamadas):
        s = json.dumps(args, ensure_ascii=False)
        evs += [ev_tool(i, nome, None, id_), ev_tool(i, None, s)]
    return evs + ev_fim("tool_calls")


AJUDA = ContextoAjuda(site={"id": 1, "nome": "Residencial Teste"}, base_url="https://wikia.teste.local",
                      dominio="acessos.teste")
NOMES_TOOLS = [t["function"]["name"] for t in contrato_padrao().tools]


class TestFerramentasPorPedido(Base):
    def test_lista_do_pedido_valida_e_invalida(self):
        c = self.contrato
        self.assertEqual(c.ferramentas_do_pedido(["consultar_ajuda", "alarmes", "resolver_entidade", "alarmes"]),
                         ["resolver_entidade", "alarmes", "consultar_ajuda"])
        for ruim in (None, [], "alarmes", ["alarmes", "nao_existe"], ["alarmes", 3], ["alarmes"] * 33):
            self.assertIsNone(c.ferramentas_do_pedido(ruim), ruim)
        self.assertIs(c.tools_para(None), c.tools)

    def test_so_os_schemas_da_lista_vao_ao_modelo_na_ordem_canonica(self):
        self.v.roteiro = [resp_texto("ok")]
        r = self.rodar(ferramentas=["consultar_ajuda", "ultima_passagem", "resolver_entidade"])
        enviados = [t["function"]["name"] for t in self.v.pedidos[0]["tools"]]
        self.assertEqual(enviados, ["resolver_entidade", "ultima_passagem", "consultar_ajuda"])
        self.assertEqual(r.ferramentas_oferecidas, 3)
        original = {t["function"]["name"]: t for t in self.contrato.tools}
        for t in self.v.pedidos[0]["tools"]:
            self.assertEqual(t, original[t["function"]["name"]])  # schema byte a byte igual

    def test_sem_lista_vao_todas(self):
        self.v.roteiro = [resp_texto("ok")]
        r = self.rodar()
        self.assertEqual([t["function"]["name"] for t in self.v.pedidos[0]["tools"]], NOMES_TOOLS)
        self.assertIsNone(r.ferramentas_oferecidas)


class TestFerramentasLocais(Base):
    def executor(self, relatos=None, remoto=None, **kw):
        relatar = None if relatos is None else (lambda c, res, links: relatos.append((c.call_id, res, links)))
        return com_ajuda(remoto or ExecutorTeste(), self.cfg.shared_dir, self.contrato, AJUDA, relatar=relatar, **kw)

    def test_lote_misto_em_ordem_e_relatado(self):
        self.v.roteiro = [lote(("alarmes", {}, "a"), ("consultar_ajuda", {"pergunta": "onde fica a planta baixa"}, "b"),
                               ("ocorrencias", {}, "c")),
                          resp_texto("Fica em **Monitorar → Planta baixa**.")]
        remoto, relatos = ExecutorTeste(), []
        r = self.rodar(self.executor(relatos, remoto))
        self.assertIsNone(r.erro, r.erro)
        self.assertEqual([c[0] for c in remoto.chamadas], ["alarmes", "ocorrencias"])  # a local nunca vai ao remoto
        self.assertEqual([x[0] for x in relatos], ["b"])
        self.assertEqual(relatos[0][2], ["https://wikia.teste.local/operacao/pwa#menu"])
        tools = [m for m in r.mensagens_turno if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in tools], ["a", "b", "c"])
        ajuda = json.loads(tools[1]["content"])
        self.assertEqual(ajuda["itens"][0]["id"], "tela:/porteiro/planta")
        self.assertEqual(r.link_ajuda, "https://wikia.teste.local/operacao/pwa#menu")
        self.assertEqual(r.rotulos_inventados, 0)
        self.assertIn("Wiki do AccessOS", r.fontes)
        # link_tela de dados prevalece sobre o da ajuda
        self.assertEqual(r.link_tela, "/porteiro/historico")

    def test_link_tela_da_ajuda_so_sem_link_de_dados(self):
        self.v.roteiro = [resp_tool("consultar_ajuda", {"pergunta": "onde fica a planta baixa"}), resp_texto("ok")]
        r = self.rodar(self.executor())
        self.assertEqual(r.link_tela, "/porteiro/planta")
        self.assertEqual([c.nome for c in r.chamadas], ["consultar_ajuda"])

    def test_limite_conta_as_locais_sem_backend(self):
        tc = ("consultar_ajuda", {"pergunta": "planta baixa"})
        self.v.roteiro = [lote((*tc, "a"), (*tc, "b")), lote((*tc, "c")), resp_texto("x")]
        r = self.rodar(self.executor(max_chamadas=2))
        self.assertEqual(r.erro["codigo"], "LIMITE_FERRAMENTAS")

    def test_recusa_do_relato_encerra_o_pedido(self):
        def relatar(c, res, links):
            raise ErroExecutor("LIMITE_FERRAMENTAS", "ack")
        self.v.roteiro = [resp_tool("consultar_ajuda", {"pergunta": "planta baixa"}), resp_texto("x")]
        ex = com_ajuda(ExecutorTeste(), self.cfg.shared_dir, self.contrato, AJUDA, relatar=relatar)
        r = self.rodar(ex)
        self.assertEqual(r.erro["codigo"], "LIMITE_FERRAMENTAS")

    def test_argumentos_grandes_nao_sao_relatados(self):
        relatos = []
        ex = self.executor(relatos, max_argumentos_bytes=50)
        res = ex.executar_lote([ChamadaFerramenta("a", "consultar_ajuda", json.dumps({"pergunta": "x" * 100}))], 5)
        self.assertEqual(res[0]["erro"]["codigo"], "PARAMETRO_INVALIDO")
        self.assertEqual(relatos, [])

    def test_sem_ajuda_no_pedido_sem_link(self):
        self.v.roteiro = [resp_tool("alarmes", {}), resp_texto("ok")]
        r = self.rodar(self.executor())
        self.assertIsNone(r.link_ajuda)

    def test_ajuda_com_erro_de_parametro(self):
        self.v.roteiro = [resp_tool("consultar_ajuda", {"pergunta": "x"}), resp_texto("ok")]
        relatos = []
        r = self.rodar(self.executor(relatos))
        self.assertEqual(relatos[0][1]["erro"]["codigo"], "PARAMETRO_INVALIDO")
        self.assertEqual(relatos[0][2], [])
        self.assertIsNone(r.link_ajuda)
        self.assertNotIn("Wiki do AccessOS", r.fontes)

    def test_executor_simulado_conta_junto(self):
        from accessos_agente.executor import ExecutorSimulado
        sim = ExecutorSimulado(max_chamadas=2)
        ex = com_ajuda(sim, self.cfg.shared_dir, self.contrato, AJUDA)
        self.assertIsInstance(ex, ExecutorComLocais)
        lote_ = [ChamadaFerramenta("a", "consultar_ajuda", '{"pergunta":"planta baixa"}'),
                 ChamadaFerramenta("b", "alarmes", "{}"),
                 ChamadaFerramenta("c", "consultar_ajuda", '{"pergunta":"planta baixa"}')]
        with self.assertRaises(ErroExecutor) as e:
            ex.executar_lote(lote_, 5)
        self.assertEqual(e.exception.codigo, "LIMITE_FERRAMENTAS")
        self.assertEqual([c.call_id for c in sim.chamadas], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
