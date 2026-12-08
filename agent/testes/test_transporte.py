"""Testes do transporte (docs/PROTOCOLO_AGENTE.md) com backend falso (Socket.IO) e vLLM falso (SSE).

Precisa do venv-agente (python-socketio):
    cd agent && /srv/dados/accessos-assistant/venvs/venv-agente/bin/python -m unittest testes.test_transporte -v
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from accessos_agente.config import Config  # noqa: E402
from accessos_agente.contrato import contrato_padrao  # noqa: E402
from accessos_agente.transporte import Agente  # noqa: E402
from backend_falso import RECURSOS_BACKEND, WIKI_BASE, BackendFalso  # noqa: E402
from test_nucleo import NOMES_TOOLS, VLLMFalso, ev_texto, ev_tool, ev_fim, lote, resp_texto, resp_tool  # noqa: E402

TOKEN = "t" * 40
PERGUNTA = [{"role": "user", "content": "Quantas vezes a placa RVK3B17 passou hoje?"}]


class Base(unittest.IsolatedAsyncioTestCase):
    concorrencia = 4
    max_chamadas = 6
    atraso = 0.0
    recursos_backend = RECURSOS_BACKEND

    async def asyncSetUp(self):
        self.v = VLLMFalso()
        self.b = BackendFalso(TOKEN, max_chamadas=self.max_chamadas, atraso_ferramenta_s=self.atraso,
                              recursos=self.recursos_backend)
        await self.b.__aenter__()
        self.cfg = Config(vllm_url=self.v.url, modelo="lora-teste", backend_url=self.b.url, agente_token=TOKEN,
                          concorrencia=self.concorrencia, heartbeat_s=0.2, saude_modelo_s=0.5,
                          timeout_ocioso_s=3.0, timeout_ferramenta_s=20.0)
        self.agente = None
        self.tarefa = None

    async def iniciar(self, **mudar):
        cfg = dataclasses.replace(self.cfg, **mudar)
        self.agente = Agente(cfg, contrato_padrao())
        self.tarefa = asyncio.get_running_loop().create_task(self.agente.rodar())
        await asyncio.wait_for(self.b.agente_pronto.wait(), 10)
        await asyncio.wait_for(self.agente.pronto.wait(), 10)

    async def asyncTearDown(self):
        if self.agente is not None:
            self.agente.parar()
            try:
                await asyncio.wait_for(self.tarefa, 5)
            except asyncio.TimeoutError:
                pass
        await self.b.__aexit__()
        self.v.fechar()


class TestSessao(Base):
    async def test_hello_e_heartbeat(self):
        await self.iniciar()
        h = self.b.hello
        self.assertEqual(h["modelo"], "lora-teste")
        self.assertEqual(h["max_concorrencia"], 4)
        self.assertEqual(h["contrato"]["tools_sha256"], self.b.contrato["tools_sha256"])
        self.assertEqual(len(h["contrato"]["prompt_sha256"]), 64)
        await asyncio.sleep(1.2)
        self.assertTrue(self.b.heartbeats)
        self.assertEqual(set(self.b.heartbeats[-1]), {"em_andamento", "modelo_ok"})
        self.assertTrue(self.b.heartbeats[-1]["modelo_ok"])
        self.assertEqual(self.b.origens, [None])  # o agente não manda Origin

    async def test_contrato_divergente_para_o_agente(self):
        self.b.contrato = {"tools_sha256": "0" * 64, "results_sha256": "0" * 64}
        self.agente = Agente(self.cfg, contrato_padrao())
        self.tarefa = asyncio.get_running_loop().create_task(self.agente.rodar())
        codigo = await asyncio.wait_for(self.tarefa, 10)
        self.assertEqual(codigo, 3)
        self.assertIn("CONTRATO_DIVERGENTE", self.agente.fatal)

    async def test_token_errado_nao_conecta_e_tenta_de_novo(self):
        self.agente = Agente(dataclasses.replace(self.cfg, agente_token="x" * 40), contrato_padrao())
        self.tarefa = asyncio.get_running_loop().create_task(self.agente.rodar())
        await asyncio.sleep(3.5)
        self.assertGreaterEqual(self.b.recusas_conexao.count("token"), 2)
        self.assertFalse(self.b.agente_pronto.is_set())
        self.assertFalse(self.tarefa.done())

    async def test_reconexao_refaz_hello(self):
        await self.iniciar()
        porta = self.b.porta
        await self.b.__aexit__()
        self.b = BackendFalso(TOKEN, porta=porta)
        await self.b.__aenter__()
        await asyncio.wait_for(self.b.agente_pronto.wait(), 40)
        self.assertIsNotNone(self.b.hello)


class TestPedido(Base):
    async def test_caminho_feliz(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("contar_passagens", {"placa": "RVK3B17"}),
                          resp_texto("Foram 2 passagens da placa RVK3B17. Fonte: Logs de acesso, hoje.")]
        r = await self.b.perguntar(PERGUNTA, particao_cache="ab" * 16)
        self.assertIsNone(r.erro, r.erro)
        self.assertEqual(r.resposta["texto"], "Foram 2 passagens da placa RVK3B17. Fonte: Logs de acesso, hoje.")
        self.assertEqual(r.resposta["fontes"], ["Logs de acesso"])
        self.assertEqual(r.resposta["fontes_agente"], ["Logs de acesso"])
        self.assertIsNotNone(r.resposta["link_tela"])
        self.assertEqual(r.chamadas[0]["argumentos"], '{"placa": "RVK3B17"}')
        self.assertEqual(r.seq_erros, 0)
        self.assertEqual(r.texto_deltas, r.resposta["texto"])
        self.assertEqual([d["seq"] for d in r.deltas], list(range(1, len(r.deltas) + 1)))
        self.assertLess(len(r.deltas), 10)  # agrupados (~40 caracteres / 100 ms)
        sistema = self.v.pedidos[0]["messages"][0]["content"]
        self.assertIn("America/Sao_Paulo (UTC-03:00)", sistema)
        self.assertEqual(self.v.pedidos[0]["cache_salt"], "ab" * 16)
        await asyncio.sleep(0.3)  # o agente libera o pedido logo depois do ack da resposta
        self.assertEqual(self.agente.pedidos, {})

    async def test_descartar_texto_de_passo_com_ferramenta(self):
        await self.iniciar()
        self.v.roteiro = [[ev_texto("Vou consultar os alarmes agora mesmo, um instante.")] + resp_tool("alarmes", {}),
                          resp_texto("Há alarmes ativos.")]
        r = await self.b.perguntar([{"role": "user", "content": "alarmes ativos?"}])
        self.assertIsNone(r.erro)
        self.assertTrue(any(d.get("descartar") and d["texto"] == "" for d in r.deltas))
        self.assertEqual(r.texto_deltas, "Há alarmes ativos.")
        self.assertEqual(r.seq_erros, 0)

    async def test_erro_do_modelo_vira_assistant_erro(self):
        await self.iniciar(vllm_url="http://127.0.0.1:9/v1", timeout_conexao_s=0.5)
        r = await self.b.perguntar(PERGUNTA)
        self.assertEqual(r.erro["codigo"], "MODELO_INDISPONIVEL")

    async def test_payload_invalido(self):
        await self.iniciar()
        ack = await self.b.sio.call("assistant:pergunta", {"requestId": "x"}, to=self.b.agente_sid,
                                    namespace="/assistant", timeout=5)
        self.assertEqual(ack, {"aceito": False, "motivo": "PAYLOAD_INVALIDO"})

    async def test_historico_e_link_fora_do_emitido(self):
        await self.iniciar()
        self.v.roteiro = [resp_texto("ok")]
        hist = [{"role": "user", "content": "antes"}, {"role": "assistant", "content": "resposta antes"}]
        r = await self.b.perguntar(hist + PERGUNTA)
        self.assertIsNone(r.erro)
        self.assertEqual([m["role"] for m in self.v.pedidos[0]["messages"]], ["system", "user", "assistant", "user"])
        self.assertIsNone(r.resposta["link_tela"])
        self.assertEqual(r.resposta["fontes"], [])


class TestLimites(Base):
    max_chamadas = 1

    async def test_limite_ferramentas(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("alarmes", {}, "a"), resp_tool("alarmes", {}, "b"), resp_texto("x")]
        r = await self.b.perguntar(PERGUNTA)
        self.assertEqual(r.erro["codigo"], "LIMITE_FERRAMENTAS")


class TestConcorrencia(Base):
    concorrencia = 1

    async def test_ocupado(self):
        await self.iniciar()
        self.v.roteiro = [("dormir", 1.5, resp_texto("primeira resposta")), resp_texto("segunda")]
        t1 = asyncio.get_running_loop().create_task(self.b.perguntar(PERGUNTA))
        await asyncio.sleep(0.3)
        r2 = await self.b.perguntar(PERGUNTA)
        self.assertEqual(r2.erro["ack"], {"aceito": False, "motivo": "OCUPADO"})
        r1 = await t1
        self.assertIsNone(r1.erro)


class TestFerramentaLenta(Base):
    atraso = 2.0

    async def test_cancelar_no_meio(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("alarmes", {}), resp_texto("nunca")]
        t = asyncio.get_running_loop().create_task(self.b.perguntar(PERGUNTA, request_id="c" * 32))
        await asyncio.sleep(0.7)
        await self.b.cancelar("c" * 32)
        r = await t
        self.assertEqual(r.erro["codigo"], "CANCELADO")
        await asyncio.sleep(2.5)
        self.assertEqual(self.agente.pedidos, {})
        self.assertEqual(len(self.v.pedidos), 1)  # o modelo não foi chamado de novo

    async def test_timeout_da_ferramenta_vira_resultado(self):
        await self.iniciar(timeout_ferramenta_s=0.5)
        self.v.roteiro = [resp_tool("alarmes", {}), resp_texto("A consulta demorou demais.")]
        r = await self.b.perguntar(PERGUNTA)
        self.assertIsNone(r.erro)
        tool = [m for m in self.v.pedidos[1]["messages"] if m["role"] == "tool"][0]
        self.assertIn('"TEMPO_ESGOTADO"', tool["content"])

    async def test_prazo_do_backend(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("alarmes", {}), resp_texto("tarde")]
        t0 = time.monotonic()
        r = await self.b.perguntar(PERGUNTA, prazo_s=1.0)
        self.assertEqual(r.erro["codigo"], "TEMPO_ESGOTADO")
        self.assertLess(time.monotonic() - t0, 2.0)
        await asyncio.sleep(2.0)
        self.assertEqual(self.agente.pedidos, {})


MENU = [{"rota": "/porteiro/dashboard", "grupo": "Operação", "grupo_tipo": "grupo", "item": "Dashboard"},
        {"rota": "/porteiro/planta", "grupo": "Monitorar", "grupo_tipo": "grupo", "item": "Planta baixa"},
        {"rota": "/porteiro/historico", "grupo": "Monitorar", "grupo_tipo": "grupo", "item": "Logs de acesso"}]
AJUDA = {"rota": "/porteiro/dashboard", "layout": "desktop", "menu": MENU}
PLANTA = {"pergunta": "onde fica a planta baixa"}


def nomes_tools(pedido):
    return [t["function"]["name"] for t in pedido["tools"]]


class TestRecursos(Base):
    async def test_hello_declara_recursos_e_corpus(self):
        await self.iniciar()
        h = self.b.hello
        self.assertEqual(h["recursos"], ["ferramentas", "ajuda"])
        m = json.loads((Path(__file__).resolve().parents[2] / "shared/ajuda/MANIFESTO.json").read_text("utf-8"))
        self.assertEqual(h["ajuda"], {"sha256": m["sha256_corpus"], "wikia_ref": m["wikia_ref"]})
        self.assertEqual(self.agente.recursos, frozenset({"ferramentas", "ajuda"}))
        self.assertEqual(self.agente.ajuda_base_url, WIKI_BASE)
        self.assertEqual(self.agente.ajuda_dominio, "acessos.teste")

    async def test_lista_de_ferramentas_do_pedido(self):
        await self.iniciar()
        self.v.roteiro = [resp_texto("ok"), resp_texto("ok")]
        r = await self.b.perguntar(PERGUNTA, ferramentas=["consultar_ajuda", "contar_passagens", "resolver_entidade"])
        self.assertIsNone(r.erro)
        self.assertEqual(r.pergunta["ferramentas"], ["consultar_ajuda", "contar_passagens", "resolver_entidade"])
        self.assertEqual(nomes_tools(self.v.pedidos[0]), ["resolver_entidade", "contar_passagens", "consultar_ajuda"])
        r = await self.b.perguntar(PERGUNTA, ferramentas=["contar_passagens", "nao_existe"])  # inválida = todas
        self.assertIsNone(r.erro)
        self.assertEqual(nomes_tools(self.v.pedidos[1]), NOMES_TOOLS)

    async def test_ajuda_local_relatada_com_link(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("consultar_ajuda", PLANTA),
                          resp_texto("Fica em **Monitorar → Planta baixa**. Fonte: Wiki do AccessOS.")]
        r = await self.b.perguntar([{"role": "user", "content": "não acho a planta baixa"}], ajuda=AJUDA)
        self.assertIsNone(r.erro, r.erro)
        self.assertEqual(len(r.locais), 1)
        local = r.locais[0]
        self.assertTrue(local["schema_ok"])
        self.assertEqual(local["argumentos"], json.dumps(PLANTA))
        self.assertEqual(local["resultado"]["itens"][0]["menu"], "Monitorar → Planta baixa")
        self.assertEqual(local["links_ajuda"][0], WIKI_BASE + "/operacao/pwa#menu")
        self.assertEqual(r.recusas_local, [])
        self.assertEqual(r.resposta["link_ajuda"], WIKI_BASE + "/operacao/pwa#menu")
        self.assertEqual(r.resposta["link_tela"], "/porteiro/planta")
        self.assertEqual(r.resposta["fontes"], ["Wiki do AccessOS"])
        tool = [m for m in self.v.pedidos[1]["messages"] if m["role"] == "tool"][0]
        self.assertIn("Monitorar → Planta baixa", tool["content"])

    async def test_lote_misto_chega_ao_backend_na_ordem_do_modelo(self):
        await self.iniciar()
        self.v.roteiro = [lote(("contar_passagens", {"placa": "RVK3B17"}, "a"), ("consultar_ajuda", PLANTA, "b"),
                               ("alarmes", {}, "c")), resp_texto("ok")]
        r = await self.b.perguntar(PERGUNTA, ajuda=AJUDA)
        self.assertIsNone(r.erro, r.erro)
        self.assertEqual([c["callId"] for c in r.chamadas], ["a", "b", "c"])
        self.assertEqual([c.get("local", False) for c in r.chamadas], [False, True, False])
        # O último link de ferramenta de dados vale; o cartão de tela da ajuda (/porteiro/planta) não sobrepõe.
        self.assertTrue(r.resposta["link_agente"].startswith("/porteiro/alarmes"), r.resposta)

    async def test_tela_fora_do_menu_sem_link(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("consultar_ajuda", {"pergunta": "cadastrar veículo com TAG"}),
                          resp_texto("A tela Veículos não aparece no seu menu neste site.")]
        r = await self.b.perguntar([{"role": "user", "content": "como cadastro carro com tag?"}], ajuda=AJUDA)
        self.assertIsNone(r.erro, r.erro)
        itens = r.locais[0]["resultado"]["itens"]
        self.assertTrue(itens and not any(i["disponivel"] for i in itens if "veiculo" in i["id"]))
        self.assertIsNone(r.resposta["link_tela"])

    async def test_ajuda_invalida_vale_como_ausente(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("consultar_ajuda", PLANTA), resp_texto("ok")]
        ruim = {"rota": "/porteiro/dashboard", "layout": "tablet", "menu": "x"}
        r = await self.b.perguntar(PERGUNTA, ajuda=ruim)
        self.assertIsNone(r.erro, r.erro)
        self.assertTrue(r.locais[0]["resultado"]["itens"][0]["disponivel"])

    async def test_sem_resultado_link_da_home(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("consultar_ajuda", {"pergunta": "mudar tema escuro"}), resp_texto("Não encontrei.")]
        r = await self.b.perguntar(PERGUNTA, ajuda=AJUDA)
        self.assertEqual(r.resposta["link_ajuda"], WIKI_BASE + "/")


class TestLimiteComLocais(Base):
    max_chamadas = 2

    async def test_backend_conta_as_locais(self):
        await self.iniciar()
        self.v.roteiro = [resp_tool("consultar_ajuda", PLANTA, "a"), resp_tool("alarmes", {}, "b"),
                          resp_tool("consultar_ajuda", PLANTA, "c"), resp_texto("x")]
        r = await self.b.perguntar(PERGUNTA, ajuda=AJUDA)
        self.assertEqual(r.erro["codigo"], "LIMITE_FERRAMENTAS")
        self.assertEqual(r.recusas_local, ["LIMITE_FERRAMENTAS"])


class TestSemRecursos(Base):
    recursos_backend = None

    async def test_backend_sem_recursos_compativel(self):
        await self.iniciar()
        self.assertEqual(self.agente.recursos, frozenset())
        self.v.roteiro = [resp_tool("consultar_ajuda", PLANTA), resp_texto("Não consegui consultar a ajuda.")]
        r = await self.b.perguntar(PERGUNTA, ferramentas=["alarmes"], ajuda=AJUDA)
        self.assertIsNone(r.erro, r.erro)
        self.assertNotIn("ferramentas", r.pergunta)
        self.assertNotIn("ajuda", r.pergunta)
        self.assertEqual(nomes_tools(self.v.pedidos[0]), NOMES_TOOLS)
        # Sem o recurso, a local vai como tool:call e o backend responde "Ferramenta local.".
        self.assertEqual(r.chamadas[0]["resultado"]["erro"]["mensagem"], "Ferramenta local.")
        self.assertFalse(r.resposta["tem_link_ajuda"])
        self.assertEqual(r.locais, [])


if __name__ == "__main__":
    unittest.main()
