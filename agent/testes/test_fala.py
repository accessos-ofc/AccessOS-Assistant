"""Testes da fala, fase 3 (docs/PROTOCOLO_AGENTE.md §12): servidor de fala, cliente e transporte.

- enquadramento pcm (`protocolo.py`): tamanhos, zeragem do buffer;
- servidor de fala (unix socket) com o motor falso: `saude` antes e depois do aquecimento,
  permissões, pedido fora do contrato, ocupado, motor com erro ou sem amostras, quadros pares de
  até 32 KiB, teto de áudio e cancelamento no meio do streaming (o motor para em ~1 pedaço);
- cliente: quadros fora do formato, `amostras` divergente, códigos do servidor;
- agente + backend falso + dois servidores de fala: `fala` no hello só com FALA_HABILITADO=1 e um
  `saude` ok, eventos start/chunk/end (1º pedaço ≥ 0,2 s, depois 32 KiB), reserva quando o
  principal está ocupado, fora do ar ou falha antes do 1º pedaço, sem nova tentativa depois dele,
  TEXTO_VAZIO, FALA_INVALIDA, TTS_OCUPADO, TTS_TIMEOUT, corte em 35 s, cancelamento e queda;
- canário: nenhum texto da resposta, texto falável ou áudio aparece em log nenhum.

Não precisa de torch nem dos motores reais. Os testes com o agente precisam do venv-agente
(python-socketio), como test_transporte:
    cd agent && python3 -m unittest testes.test_fala -v
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import shutil
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from accessos_agente.config import Config  # noqa: E402
from accessos_agente.voz import ErroFala, caminho_socket_fala_padrao  # noqa: E402
from accessos_agente.voz.cliente_fala import ClienteFala  # noqa: E402
from accessos_agente.voz.falavel import falavel  # noqa: E402
from accessos_agente.voz.motores import Motor, para_pcm16  # noqa: E402
from accessos_agente.voz.motores.falso import MotorFalso  # noqa: E402
from accessos_agente.voz.protocolo import (ErroQuadro, ler_cabecalho, ler_quadro_pcm, montar,  # noqa: E402
                                           montar_pcm, tamanho_pcm_valido)
from accessos_agente.voz.servidor_fala import ConfigFala, ServidorFala, validar_pedido  # noqa: E402

try:
    import socketio  # noqa: F401
    TEM_SOCKETIO = True
except ImportError:  # pragma: no cover - venv sem python-socketio
    TEM_SOCKETIO = False

# Canário (PLANO §7.2): nada disto pode aparecer em log nenhum.
CANARIO = "CANARIO-7Q2"
PLACA = "ZZZ9Z99"
TEXTO_CANARIO = (f"O visitante {CANARIO} entrou pela Portaria Social às 14:32 com a placa {PLACA}.\n\n"
                 "Fonte: acessos de hoje.")
TEXTO = "Hoje houve 12 acessos na Portaria Social e 2 entregas no bloco B."
SEG = "Teste de fala do servidor."


def _dir_curto() -> str:
    return tempfile.mkdtemp(prefix="fz", dir="/tmp" if os.path.isdir("/tmp") else None)


def _sem_conteudo(tc: unittest.TestCase, cap, extras=()) -> None:
    marcadores = [CANARIO, "7Q2", PLACA, "Portaria Social", "visitante", "zê, zê, zê", *extras]
    marcadores += falavel(TEXTO_CANARIO) + falavel(TEXTO)
    pcm = MotorFalso()._pedaco(64, 4800)  # noqa: SLF001 — um trecho do áudio do motor falso
    marcadores += [repr(pcm[:16])[2:-1], pcm[:16].hex()]
    for r in cap.records:
        msg = r.getMessage() + (logging.Formatter().formatException(r.exc_info) if r.exc_info else "")
        for m in marcadores:
            tc.assertNotIn(m, msg, f"conteúdo no log: {r.name}: {msg[:200]}")


async def _esperar(cond, vezes: int = 200, passo: float = 0.02) -> bool:
    for _ in range(vezes):
        if cond():
            return True
        await asyncio.sleep(passo)
    return cond()


# ---------------------------------------------------------------------------- enquadramento e configuração
class TestProtocoloPcm(unittest.IsolatedAsyncioTestCase):
    def test_tamanhos(self):
        for n in (2, 4, 9600, 32768):
            self.assertTrue(tamanho_pcm_valido(n))
        for n in (0, 1, 3, 32769, 32770, -2, True, 2.0, "2", None):
            self.assertFalse(tamanho_pcm_valido(n), n)
        self.assertEqual(montar_pcm(4), montar({"pcm": 4}))
        with self.assertRaises(ErroQuadro):
            montar_pcm(3)

    async def test_ler_quadro_pcm_e_zeragem(self):
        r = asyncio.StreamReader()
        r.feed_data(b"\x01\x02\x03\x04")
        buf = await ler_quadro_pcm(r, 4)
        self.assertEqual(bytes(buf), b"\x01\x02\x03\x04")
        with self.assertRaises(ErroQuadro):
            await ler_quadro_pcm(asyncio.StreamReader(), 5)
        # Corpo incompleto: exceção e nada fica para trás (o buffer parcial é zerado por ler_corpo).
        r = asyncio.StreamReader()
        r.feed_data(b"\xff" * 10)
        r.feed_eof()
        with self.assertRaises(asyncio.IncompleteReadError):
            await ler_quadro_pcm(r, 32)

    async def test_cabecalho_limite_4096(self):
        r = asyncio.StreamReader()
        r.feed_data((4097).to_bytes(4, "big") + b"{" * 4097)
        with self.assertRaises(ErroQuadro):
            await ler_cabecalho(r, 4096)


class TestConfigFala(unittest.TestCase):
    def test_agente(self):
        c = Config.do_ambiente({"ASSISTANT_DATA_DIR": "/srv/dados/accessos-assistant"})
        self.assertFalse(c.fala_habilitado)  # deploy antigo não muda
        self.assertEqual(c.fala_socket, "/srv/dados/accessos-assistant/run/voz/fala.sock")
        self.assertEqual(c.fala_socket_reserva, "/srv/dados/accessos-assistant/run/voz/fala-reserva.sock")
        self.assertEqual((c.fala_timeout_s, c.fala_simultaneas, c.fala_fila, c.fala_espera_s, c.fala_saude_s,
                          c.fala_max_chars, c.fala_primeiro_audio_s), (40.0, 1, 2, 1.5, 15.0, 450, 3.0))
        c = Config.do_ambiente({"FALA_HABILITADO": "1", "FALA_SOCKET": "/x/a.sock", "FALA_SOCKET_RESERVA": "/x/b.sock",
                                "FALA_TIMEOUT_S": "30", "FALA_FILA": "0", "FALA_ESPERA_S": "0.5",
                                "FALA_MAX_CHARS": "300", "FALA_LEXICO": "/x/lex.json"})
        self.assertTrue(c.fala_habilitado)
        self.assertEqual((c.fala_socket, c.fala_socket_reserva, c.fala_timeout_s, c.fala_fila, c.fala_espera_s,
                          c.fala_max_chars, c.fala_lexico),
                         ("/x/a.sock", "/x/b.sock", 30.0, 0, 0.5, 300, "/x/lex.json"))
        for ruim in ({"FALA_TIMEOUT_S": "45"}, {"FALA_SIMULTANEAS": "3"}, {"FALA_ESPERA_S": "x"}):
            with self.assertRaises(ValueError):
                Config.do_ambiente(ruim)
        self.assertEqual(caminho_socket_fala_padrao({}, "reserva"), "")

    def test_servidor(self):
        env = {"ASSISTANT_DATA_DIR": "/srv/dados/accessos-assistant"}
        p = ConfigFala.do_ambiente(env, "principal")
        r = ConfigFala.do_ambiente(env, "reserva")
        self.assertEqual((p.motor, p.socket, p.fracao_vram, p.simultaneas),
                         ("qwen", "/srv/dados/accessos-assistant/run/voz/fala.sock", 0.30, 1))
        self.assertEqual((r.motor, r.socket, r.pocket_idioma),
                         ("pocket", "/srv/dados/accessos-assistant/run/voz/fala-reserva.sock", "portuguese"))
        self.assertEqual(ConfigFala.do_ambiente({**env, "FALA_MOTOR_RESERVA": "piper"}, "reserva").motor, "piper")
        self.assertEqual(ConfigFala.do_ambiente(env, "reserva", motor="falso").motor, "falso")
        for ruim in ({**env, "FALA_MOTOR_PRINCIPAL": "xtts"}, {}, {"FALA_SOCKET": "rel.sock"},
                     {**env, "FALA_FRACAO_VRAM": "0.95"}, {**env, "FALA_POCKET_IDIOMA": "pt BR"},
                     {**env, "FALA_SERVIDOR_SIMULTANEAS": "2"}):
            with self.assertRaises(ValueError):
                ConfigFala.do_ambiente(ruim, "principal")
        with self.assertRaises(ValueError):
            ConfigFala.do_ambiente(env, "terciario")
        # Duas sínteses ao mesmo tempo só fora do qwen e da pocket (o modelo não aceita).
        with self.assertRaises(ValueError):
            ConfigFala.do_ambiente({**env, "FALA_SERVIDOR_SIMULTANEAS": "2"}, "reserva")
        self.assertEqual(ConfigFala.do_ambiente({**env, "FALA_SERVIDOR_SIMULTANEAS": "2"}, "reserva",
                                                motor="falso").simultaneas, 2)

    def test_validar_pedido(self):
        ok = {"v": 1, "op": "sintetizar", "segmentos": ["Olá."], "idioma": "pt-BR"}
        self.assertEqual(validar_pedido(ok), ["Olá."])
        ruins = [{**ok, "extra": 1}, {**ok, "idioma": "pt-PT"}, {**ok, "segmentos": []},
                 {**ok, "segmentos": ["a"] * 17}, {**ok, "segmentos": ["a" * 401]}, {**ok, "segmentos": ["  "]},
                 {**ok, "segmentos": [""]}, {**ok, "segmentos": "Olá."}, {**ok, "segmentos": [3]}]
        for r in ruins:
            self.assertIsNone(validar_pedido(r), r)

    def test_para_pcm16(self):
        self.assertEqual(para_pcm16(b"\x01\x00"), b"\x01\x00")
        self.assertEqual(para_pcm16([0.0, 1.0, -2.0]), struct.pack("<hhh", 0, 32767, -32767))


# ---------------------------------------------------------------------------- servidor de fala
class MotorPedacos(Motor):
    """Entrega pedaços de tamanhos dados (inclusive ímpares e maiores que 32 KiB)."""
    nome = "teste"

    def __init__(self, tamanhos):
        super().__init__()
        self.tamanhos = tamanhos

    def gerar(self, segmentos, parar):
        for n in self.tamanhos:
            yield b"\x10" * n


class ComServidor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = _dir_curto()
        self.caminho = os.path.join(self.dir, "run", "fala.sock")
        self.motor = MotorFalso(pedacos=3)
        self.srv = None

    async def subir(self, motor=None, aquecido=True, **mudar):
        cfg = ConfigFala(socket=self.caminho, motor="falso", **mudar)
        self.srv = ServidorFala(cfg, motor or self.motor, aquecido=aquecido)
        await self.srv.iniciar()
        return self.srv

    async def asyncTearDown(self):
        self.motor.liberar.set()
        if self.srv is not None:
            await self.srv.encerrar()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def falar(self, segmentos=(SEG,)):
        s = await ClienteFala(self.caminho).abrir(list(segmentos))
        try:
            taxa = await s.iniciar()
            pedacos = []
            while True:
                p = await s.proximo()
                if p is None:
                    return taxa, pedacos
                pedacos.append(bytes(p))
        finally:
            await s.fechar()

    async def trocar(self, bruto: bytes) -> bytes:
        r, w = await asyncio.open_unix_connection(self.caminho)
        w.write(bruto)
        await w.drain()
        resp = await asyncio.wait_for(r.read(), 5)
        w.close()
        return resp


class TestServidorFala(ComServidor):
    async def test_saude_permissoes_e_aquecimento(self):
        await self.subir(aquecido=False)
        c = ClienteFala(self.caminho)
        self.assertIsNone(await c.saude())  # não aquecido = fora do ar para o agente
        self.srv.aquecido = True
        s = await c.saude()
        self.assertEqual((s["ok"], s["aquecido"], s["motor"], s["taxa_hz"], s["device"]),
                         (True, True, "falso", 24000, "cpu"))
        self.assertEqual(stat.S_IMODE(os.stat(self.caminho).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.caminho)).st_mode), 0o700)
        self.assertIsNone(await ClienteFala(self.caminho + ".nao").saude())

    async def test_aquecer_motor_falso(self):
        m = MotorFalso(pedacos=2)
        m.aquecer()
        self.assertTrue(m.aquecido)
        self.assertEqual(m.gerados, 2)

    async def test_sintese_ok(self):
        await self.subir()
        taxa, pedacos = await self.falar(["Primeiro segmento.", "Segundo."])
        self.assertEqual(taxa, 24000)
        self.assertEqual(sum(map(len, pedacos)), 6 * 4800 * 2)  # 3 pedaços por segmento
        self.assertTrue(all(len(p) % 2 == 0 and 2 <= len(p) <= 32768 for p in pedacos))
        self.assertEqual(self.motor.pedidos, [["Primeiro segmento.", "Segundo."]])
        self.assertEqual((self.srv.atendidos, self.srv.em_andamento), (1, 0))

    async def test_quadros_pares_de_ate_32k(self):
        await self.subir(motor=MotorPedacos([3, 40001, 1, 70000]))
        _, pedacos = await self.falar()
        self.assertEqual(sum(map(len, pedacos)), 110004)  # 110005 menos o byte ímpar que sobrou no fim
        self.assertTrue(all(len(p) % 2 == 0 and 2 <= len(p) <= 32768 for p in pedacos))

    async def test_teto_de_audio(self):
        await self.subir(max_audio_s=0.5)
        self.motor.pedacos = 50
        _, pedacos = await self.falar()
        self.assertEqual(sum(map(len, pedacos)), 24000)  # 0,5 s a 24 kHz

    async def test_pedido_fora_do_contrato(self):
        await self.subir()

        def ped(**kw):
            return montar({"v": 1, "op": "sintetizar", "segmentos": [SEG], "idioma": "pt-BR", **kw})

        for bruto in (ped(extra=1), ped(idioma="en"), ped(segmentos=[]), ped(segmentos=["x" * 401]),
                      montar({"v": 2, "op": "saude"}), montar({"v": 1, "op": "apagar"}),
                      montar({"v": 1, "op": "saude", "x": 1})):
            self.assertIn(b"PEDIDO_INVALIDO", await self.trocar(bruto))
        self.assertEqual(await self.trocar((5000).to_bytes(4, "big") + b"{" * 100), b"")  # cabeçalho grande
        self.assertEqual(await self.trocar((5).to_bytes(4, "big") + b"nada!"), b"")      # não é JSON
        self.assertEqual(await self.trocar((2).to_bytes(4, "big") + b"[]"), b"")         # não é objeto
        self.assertEqual(self.motor.pedidos, [])
        with self.assertRaises(ErroFala) as e:  # o cliente traduz PEDIDO_INVALIDO em TTS_INDISPONIVEL
            await self.falar(["   "])
        self.assertEqual(e.exception.codigo, "TTS_INDISPONIVEL")

    async def test_ocupado_sem_fila(self):
        await self.subir()
        self.motor.liberar.clear()
        primeira = asyncio.ensure_future(self.falar())
        self.assertTrue(await _esperar(lambda: self.srv.em_andamento == 1))
        with self.assertRaises(ErroFala) as e:
            await self.falar()
        self.assertEqual(e.exception.codigo, "TTS_OCUPADO")
        self.motor.liberar.set()
        _, pedacos = await primeira
        self.assertTrue(pedacos)

    async def test_erros_do_motor(self):
        await self.subir()
        self.motor.erro_depois = 1
        with self.assertLogs("accessos_agente.voz.fala", level=logging.DEBUG) as cap:
            with self.assertRaises(ErroFala) as e:
                await self.falar()
        self.assertEqual(e.exception.codigo, "TTS_INDISPONIVEL")
        self.assertTrue(any("RuntimeError" in r.getMessage() for r in cap.records))
        self.motor.erro_depois, self.motor.vazio = None, True
        with self.assertRaises(ErroFala) as e:
            await self.falar()
        self.assertEqual(e.exception.codigo, "TEXTO_VAZIO")
        self.motor.vazio = False
        self.assertTrue((await self.falar())[1])  # o servidor continua no ar
        self.assertEqual(self.srv.em_andamento, 0)

    async def test_cliente_fecha_no_meio_e_o_motor_para(self):
        await self.subir()
        self.motor.pedacos, self.motor.atraso_s = 500, 0.02
        s = await ClienteFala(self.caminho).abrir([SEG])
        await s.iniciar()
        for _ in range(3):
            self.assertIsNotNone(await s.proximo())
        t_fecha = time.monotonic()
        await s.fechar()
        self.assertTrue(await _esperar(lambda: self.srv.em_andamento == 0))
        self.assertLess(time.monotonic() - t_fecha, 1.0)
        self.assertEqual(self.motor.interrompidos, 1)
        self.assertLessEqual(self.motor.gerados, 3 + 3)  # para em cerca de um pedaço depois do fechamento
        self.assertEqual(self.srv.abandonados, 1)
        self.assertTrue((await self.falar())[1])  # a vaga voltou

    async def test_log_sem_texto(self):
        await self.subir()
        segs = falavel(TEXTO_CANARIO)
        with self.assertLogs(level=logging.DEBUG) as cap:
            logging.getLogger("accessos_agente.voz.fala").info("marcador do teste")
            await self.falar(segs)
            self.motor.erro_depois = 0
            with self.assertRaises(ErroFala):
                await self.falar(segs)
        _sem_conteudo(self, cap)
        self.assertTrue(any("síntese ok" in r.getMessage() for r in cap.records))


# ---------------------------------------------------------------------------- cliente contra servidor roteirizado
class TestAdaptadoresComBibliotecaFalsa(unittest.TestCase):
    """Os adaptadores qwen e pocket contra bibliotecas falsas com as ASSINATURAS reais
    (faster-qwen3-tts 0.5.x e pocket-tts 4.x): sem torch nem pesos, confere o que cada um
    passa para a biblioteca (caminho da referência, idioma, offline, `stop`)."""

    def setUp(self):
        import types
        self.dir = _dir_curto()
        self.ref = os.path.join(self.dir, "marca.wav")
        self.ref_txt = os.path.join(self.dir, "marca.txt")
        Path(self.ref).write_bytes(b"RIFF")
        Path(self.ref_txt).write_text("Olá, eu sou a assistente.", encoding="utf-8")
        self.modelo = os.path.join(self.dir, "pesos")
        os.mkdir(self.modelo)
        self.chamadas = chamadas = []

        class Inferencia:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        torch = types.ModuleType("torch")
        torch.inference_mode = lambda: Inferencia()
        torch.set_num_threads = lambda n: chamadas.append(("threads", n))
        torch.cuda = types.SimpleNamespace(is_available=lambda: True, device_count=lambda: 1,
                                           set_per_process_memory_fraction=lambda f, d: chamadas.append(("vram", f, d)))

        class FasterQwen3TTS:
            sample_rate = 24000

            @classmethod
            def from_pretrained(cls, model_name, device="cuda", dtype=None, local_files_only=False):
                chamadas.append(("qwen_carga", model_name, device, local_files_only))
                return cls()

            def generate_voice_clone_streaming(self, text, language, ref_audio=None, ref_text="", chunk_size=12,
                                               voice_clone_prompt=None):
                # Como a biblioteca: sf.read(str(ref_audio)) -- só um caminho de arquivo serve.
                if not Path(str(ref_audio)).is_file():
                    raise RuntimeError("Error opening")
                chamadas.append(("qwen_gerar", language, ref_text, chunk_size))
                import numpy as np
                for _ in range(2):
                    yield np.zeros(480, dtype=np.float32), 24000, {"t": 0.1}

        qwen = types.ModuleType("faster_qwen3_tts")
        qwen.FasterQwen3TTS = FasterQwen3TTS

        class Tensor:
            def __init__(self, n):
                self.n = n

            def detach(self):
                return self

            def to(self, _):
                return self

            def float(self):
                return self

            def numpy(self):
                import numpy as np
                return np.zeros(self.n, dtype=np.float32)

        class TTSModel:
            sample_rate = 24000

            @classmethod
            def load_model(cls, language=None, config=None, temp=None):
                chamadas.append(("pocket_carga", language))
                return cls()

            def get_state_for_audio_prompt(self, audio_conditioning, truncate=False):
                # Na pocket-tts uma str pode ser URL: o adaptador manda Path.
                if not isinstance(audio_conditioning, Path):
                    raise TypeError("str vira download")
                return {"voz": True}

            def generate_audio_stream(self, model_state, text_to_generate, max_tokens=50, frames_after_eos=None,
                                      copy_state=True, stop=None):
                chamadas.append(("pocket_gerar", stop is not None))
                for _ in range(3):
                    if stop is not None and stop.is_set():
                        return
                    yield Tensor(240)

        pocket = types.ModuleType("pocket_tts")
        pocket.TTSModel = TTSModel

        class KModel:
            def __init__(self, repo_id=None, config=None, model=None, disable_complex=False):
                chamadas.append(("kokoro_modelo", Path(config).name, Path(model).name))

            def to(self, dev):
                chamadas.append(("kokoro_dev", dev))
                return self

            def eval(self):
                return self

        class KPipeline:
            def __init__(self, lang_code, repo_id=None, model=True, trf=False, en_callable=None, device=None):
                chamadas.append(("kokoro_pipe", lang_code, device))
                # Como o EspeakBackend real do phonemizer: volta o logger para WARNING.
                logging.getLogger("phonemizer").setLevel(logging.WARNING)

            def __call__(self, text, voice=None, speed=1, split_pattern=r"\n+", model=None):
                # Nome solto baixaria a voz do Hub: o adaptador manda o caminho local do .pt.
                if not Path(voice).is_file():
                    raise RuntimeError("voz baixada do Hub")
                chamadas.append(("kokoro_gerar", Path(voice).name, speed))
                for _ in range(2):
                    yield types.SimpleNamespace(audio=Tensor(120))

        kokoro = types.ModuleType("kokoro")
        kokoro.KModel, kokoro.KPipeline = KModel, KPipeline
        Path(self.modelo, "config.json").write_text("{}", encoding="utf-8")
        Path(self.modelo, "kokoro-v1_0.pth").write_bytes(b"x")
        os.mkdir(os.path.join(self.modelo, "voices"))
        Path(self.modelo, "voices", "pf_dora.pt").write_bytes(b"x")
        # soundfile vem junto com a faster-qwen3-tts no venv real: o adaptador não pode ler o WAV
        # e passar o array (a biblioteca só aceita o caminho).
        soundfile = types.ModuleType("soundfile")
        soundfile.read = lambda *a, **k: (__import__("numpy").zeros(10, dtype="float32"), 24000)
        self._antes = {k: sys.modules.get(k) for k in ("torch", "faster_qwen3_tts", "pocket_tts", "soundfile", "kokoro")}
        sys.modules.update(torch=torch, faster_qwen3_tts=qwen, pocket_tts=pocket, soundfile=soundfile, kokoro=kokoro)
        self._cuda = os.environ.get("CUDA_VISIBLE_DEVICES")

    def tearDown(self):
        for k, v in self._antes.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        if self._cuda is None:
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
        else:
            os.environ["CUDA_VISIBLE_DEVICES"] = self._cuda
        shutil.rmtree(self.dir, ignore_errors=True)

    def cfg(self, motor):
        env = {"FALA_SOCKET": os.path.join(self.dir, "f.sock"), "FALA_SOCKET_RESERVA": os.path.join(self.dir, "r.sock"),
               "FALA_REF_AUDIO": self.ref, "FALA_REF_TEXTO": self.ref_txt, "FALA_QWEN_MODELO": self.modelo,
               "FALA_KOKORO_MODELO": self.modelo}
        return ConfigFala.do_ambiente(env, "principal", motor=motor)

    def test_qwen(self):
        from accessos_agente.voz.motores import criar_motor
        os.environ["CUDA_VISIBLE_DEVICES"] = "GPU-12345678-1234-1234-1234-123456789abc"
        m = criar_motor(self.cfg("qwen"))
        m.carregar()
        m.aquecer()
        pcm = b"".join(m.gerar(["Bom dia.", "Tudo certo."], threading.Event()))
        self.assertEqual(len(pcm), 4 * 480 * 2)
        self.assertIn(("vram", 0.30, 0), self.chamadas)
        self.assertIn(("qwen_carga", self.modelo, "cuda", True), self.chamadas)
        self.assertIn(("qwen_gerar", "Portuguese", "Olá, eu sou a assistente.", 8), self.chamadas)
        # Índice em vez de UUID: recusa antes de importar a biblioteca.
        os.environ["CUDA_VISIBLE_DEVICES"] = "1"
        with self.assertRaises(Exception):
            criar_motor(self.cfg("qwen")).carregar()

    def test_pocket(self):
        from accessos_agente.voz.motores import criar_motor
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
        m = criar_motor(self.cfg("pocket"))
        m.carregar()
        parar = threading.Event()
        g = m.gerar(["Bom dia."], parar)
        self.assertEqual(len(next(g)), 480)
        parar.set()
        self.assertEqual(list(g), [])
        self.assertIn(("pocket_carga", "portuguese"), self.chamadas)
        self.assertIn(("pocket_gerar", True), self.chamadas)

    def test_kokoro_cpu_e_gpu(self):
        from accessos_agente.voz.motores import ErroMotor, criar_motor
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
        m = criar_motor(self.cfg("kokoro"))
        m.carregar()
        parar = threading.Event()
        g = m.gerar(["Bom dia.", "Tudo certo."], parar)
        self.assertEqual(len(next(g)), 240)
        parar.set()
        self.assertEqual(list(g), [])
        self.assertIn(("kokoro_modelo", "config.json", "kokoro-v1_0.pth"), self.chamadas)
        self.assertIn(("kokoro_pipe", "p", "cpu"), self.chamadas)
        self.assertIn(("kokoro_gerar", "pf_dora.pt", 1.0), self.chamadas)
        self.assertNotIn("vram", [c[0] for c in self.chamadas])
        # kokoro (CPU) com GPU visível e kokoro_gpu sem UUID: recusa antes de importar a biblioteca.
        os.environ["CUDA_VISIBLE_DEVICES"] = "GPU-12345678-1234-1234-1234-123456789abc"
        with self.assertRaises(ErroMotor):
            criar_motor(self.cfg("kokoro")).carregar()
        mg = criar_motor(self.cfg("kokoro_gpu"))
        mg.carregar()
        self.assertEqual(len(b"".join(mg.gerar(["Bom dia."], threading.Event()))), 2 * 240)
        self.assertIn(("kokoro_dev", "cuda"), self.chamadas)
        self.assertIn(("vram", 0.30, 0), self.chamadas)
        os.environ["CUDA_VISIBLE_DEVICES"] = "1"
        with self.assertRaises(ErroMotor):
            criar_motor(self.cfg("kokoro_gpu")).carregar()

    def test_kokoro_recusas_e_logger(self):
        from accessos_agente.voz.motores import ErroMotor, criar_motor
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
        m = criar_motor(self.cfg("kokoro"))
        m.carregar()
        self.assertEqual(logging.getLogger("phonemizer").level, logging.ERROR)
        for voz in ("../x", "af_heart", "pf_inexistente"):
            self.chamadas.clear()
            c = dataclasses.replace(self.cfg("kokoro"), kokoro_voz=voz)
            with self.assertRaises(ErroMotor) as e:
                criar_motor(c).carregar()
            self.assertNotIn(voz, str(e.exception))
            self.assertFalse([x for x in self.chamadas if x[0] in ("kokoro_modelo", "kokoro_pipe")])
        os.remove(os.path.join(self.modelo, "config.json"))
        with self.assertRaises(ErroMotor):
            criar_motor(self.cfg("kokoro")).carregar()
        Path(self.modelo, "config.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ErroMotor):
            criar_motor(self.cfg("kokoro_gpu")).carregar()  # CUDA_VISIBLE_DEVICES vazio
        env = {"FALA_SOCKET": os.path.join(self.dir, "f.sock"), "FALA_KOKORO_MODELO": self.modelo}
        for v in ("0.1", "3", "abc"):
            with self.assertRaises(ValueError):
                ConfigFala.do_ambiente(dict(env, FALA_KOKORO_VELOCIDADE=v), "principal", motor="kokoro")

    def test_kokoro_config(self):
        env = {"FALA_SOCKET": os.path.join(self.dir, "f.sock"), "FALA_KOKORO_MODELO": self.modelo,
               "FALA_KOKORO_VOZ": "pm_alex", "FALA_KOKORO_VELOCIDADE": "1.1"}
        c = ConfigFala.do_ambiente(env, "principal", motor="kokoro_gpu")
        self.assertEqual((c.motor, c.kokoro_voz, c.kokoro_velocidade), ("kokoro_gpu", "pm_alex", 1.1))
        with self.assertRaises(ValueError):
            ConfigFala.do_ambiente(dict(env, FALA_SERVIDOR_SIMULTANEAS="2"), "principal", motor="kokoro")


class TestClienteFala(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = _dir_curto()
        self.caminho = os.path.join(self.dir, "r.sock")
        self.roteiro = b""

        async def atender(r, w):
            try:
                await ler_cabecalho(r, 4096)  # o pedido; a resposta é o roteiro, qualquer que seja
            except Exception:  # noqa: BLE001
                pass
            w.write(self.roteiro)
            await w.drain()
            w.close()

        self.srv = await asyncio.start_unix_server(atender, path=self.caminho)

    async def asyncTearDown(self):
        self.srv.close()
        await self.srv.wait_closed()
        shutil.rmtree(self.dir, ignore_errors=True)

    async def falar(self):
        s = await ClienteFala(self.caminho).abrir([SEG])
        try:
            await s.iniciar()
            while await s.proximo() is not None:
                pass
        finally:
            await s.fechar()

    async def codigo(self, roteiro: bytes) -> str:
        self.roteiro = roteiro
        with self.assertRaises(ErroFala) as e:
            await self.falar()
        return e.exception.codigo

    async def test_quadros(self):
        cab = montar({"ok": True, "codec": "pcm_s16le", "taxa_hz": 24000})
        pcm = montar({"pcm": 4}) + b"\x00\x01\x02\x03"
        self.roteiro = cab + pcm + montar({"fim": True, "amostras": 2})
        await self.falar()
        casos = {
            cab + pcm + montar({"fim": True, "amostras": 3}): "TTS_INDISPONIVEL",          # amostras divergente
            cab + montar({"fim": True, "amostras": 0}): "TEXTO_VAZIO",
            cab + montar({"pcm": 3}) + b"abc": "TTS_INDISPONIVEL",                         # ímpar
            cab + montar({"pcm": 32770}) + b"\x00" * 32770: "TTS_INDISPONIVEL",            # grande demais
            cab + montar({"pcm": 4, "x": 1}) + b"\x00" * 4: "TTS_INDISPONIVEL",            # campo extra
            cab + pcm[:-1]: "TTS_INDISPONIVEL",                                            # cortado no meio
            montar({"ok": True, "codec": "opus", "taxa_hz": 24000}): "TTS_INDISPONIVEL",
            montar({"ok": True, "codec": "pcm_s16le", "taxa_hz": 8000}): "TTS_INDISPONIVEL",
            montar({"ok": True, "codec": "pcm_s16le", "taxa_hz": 24000, "x": 1}): "TTS_INDISPONIVEL",
            montar({"ok": False, "codigo": "TTS_OCUPADO"}): "TTS_OCUPADO",
            montar({"ok": False, "codigo": "TEXTO_VAZIO"}): "TEXTO_VAZIO",
            montar({"ok": False, "codigo": "PEDIDO_INVALIDO"}): "TTS_INDISPONIVEL",
            cab + pcm + montar({"ok": False, "codigo": "TTS_INDISPONIVEL"}): "TTS_INDISPONIVEL",
            b"": "TTS_INDISPONIVEL",
        }
        for roteiro, esperado in casos.items():
            self.assertEqual(await self.codigo(roteiro), esperado, roteiro[:60])

    async def test_saude(self):
        base = {"ok": True, "aquecido": True, "motor": "qwen", "taxa_hz": 24000, "device": "cuda"}
        self.roteiro = montar(base)
        self.assertIsNotNone(await ClienteFala(self.caminho).saude())
        for ruim in ({"aquecido": False}, {"taxa_hz": 8000}, {"motor": "Qwen 3"}, {"device": "rocm"}, {"ok": False}):
            self.roteiro = montar({**base, **ruim})
            self.assertIsNone(await ClienteFala(self.caminho).saude(), ruim)

    async def test_socket_ausente(self):
        with self.assertRaises(ErroFala) as e:
            await ClienteFala(self.caminho + ".nao").abrir([SEG])
        self.assertEqual(e.exception.codigo, "TTS_INDISPONIVEL")


# ---------------------------------------------------------------------------- agente + backend falso
if TEM_SOCKETIO:
    from test_transporte import Base

    class BaseFala(Base):
        subir_principal = True
        subir_reserva = True
        fala_habilitado = True

        async def asyncSetUp(self):
            await super().asyncSetUp()
            self.dir = _dir_curto()
            self.sock_p = os.path.join(self.dir, "run", "fala.sock")
            self.sock_r = os.path.join(self.dir, "run", "fala-reserva.sock")
            self.motor_p = MotorFalso(pedacos=4)
            self.motor_r = MotorFalso(pedacos=4)
            self.srv_p = self.srv_r = None
            if self.subir_principal:
                await self.subir("principal")
            if self.subir_reserva:
                await self.subir("reserva")
            self.cfg = dataclasses.replace(self.cfg, fala_habilitado=self.fala_habilitado, fala_socket=self.sock_p,
                                           fala_socket_reserva=self.sock_r, fala_saude_s=0.2, fala_espera_s=0.3,
                                           fala_primeiro_audio_s=1.0, fala_timeout_s=8.0)

        async def subir(self, papel: str):
            if papel == "principal":
                self.srv_p = ServidorFala(ConfigFala(papel=papel, socket=self.sock_p, motor="falso"), self.motor_p)
                await self.srv_p.iniciar()
            else:
                self.srv_r = ServidorFala(ConfigFala(papel=papel, socket=self.sock_r, motor="falso"), self.motor_r)
                await self.srv_r.iniciar()

        async def derrubar(self, papel: str):
            srv = self.srv_p if papel == "principal" else self.srv_r
            if srv is not None:
                await srv.encerrar()
            if papel == "principal":
                self.srv_p = None
            else:
                self.srv_r = None

        async def asyncTearDown(self):
            self.motor_p.liberar.set()
            self.motor_r.liberar.set()
            await super().asyncTearDown()
            for srv in (self.srv_p, self.srv_r):
                if srv is not None:
                    await srv.encerrar()
            shutil.rmtree(self.dir, ignore_errors=True)

        def conferir_fluxo(self, f, taxa=24000):
            self.assertEqual(f.violacoes, [])
            self.assertIsNone(f.codigo)
            self.assertTrue(f.terminal)
            self.assertEqual(f.start, {"falaId": f.fala_id, "codec": "pcm_s16le", "taxaHz": taxa, "canais": 1})
            self.assertEqual([e[0] for e in f.eventos], ["start"] + ["chunk"] * len(f.pedacos) + ["end"])
            self.assertEqual(f.amostras * 2, len(f.audio))
            limiar = taxa * 2 // 5
            if len(f.pedacos) > 1:
                self.assertGreaterEqual(f.pedacos[0], limiar)
                self.assertTrue(all(n == 32768 for n in f.pedacos[1:-1]), f.pedacos)
            self.assertEqual(f.tardios, 0)

        async def ocioso(self):
            self.assertTrue(await _esperar(lambda: not self.agente._falas))  # noqa: SLF001
            for srv in (self.srv_p, self.srv_r):
                if srv is not None:
                    self.assertTrue(await _esperar(lambda srv=srv: srv.em_andamento == 0))

    class TestHelloFala(BaseFala):
        async def test_hello_com_fala(self):
            await self.iniciar()
            self.assertEqual(self.b.hello["recursos"], ["ferramentas", "ajuda", "fala"])
            self.assertIn("fala", self.agente.recursos)
            self.assertEqual(self.agente.fala_ok, {"principal": True, "reserva": True})

        async def test_sem_fala_habilitada(self):
            await self.iniciar(fala_habilitado=False)
            self.assertEqual(self.b.hello["recursos"], ["ferramentas", "ajuda"])
            self.assertEqual(self.agente.fala_clientes, [])
            f = await self.b.sintetizar(TEXTO, forcar=True, esperar_s=1.0)
            self.assertEqual(f.eventos, [])  # descartado sem resposta
            self.assertEqual(self.motor_p.pedidos, [])

    class TestHelloSoReserva(BaseFala):
        subir_principal = False

        async def test_so_reserva_no_ar(self):
            await self.iniciar()
            self.assertIn("fala", self.b.hello["recursos"])
            f = await self.b.sintetizar(TEXTO)
            self.conferir_fluxo(f)
            self.assertEqual(len(self.motor_r.pedidos), 1)

    class TestHelloSemTTS(BaseFala):
        subir_principal = False
        subir_reserva = False

        async def test_hello_sem_fala_e_tts_que_sobe_depois(self):
            await self.iniciar()
            self.assertEqual(self.b.hello["recursos"], ["ferramentas", "ajuda"])
            self.assertNotIn("fala", self.agente.recursos)
            f = await self.b.sintetizar(TEXTO, forcar=True, esperar_s=1.0)
            self.assertEqual(f.eventos, [])
            await self.subir("principal")
            self.assertTrue(await _esperar(lambda: self.agente.fala_disponivel))
            self.assertNotIn("fala", self.agente.recursos)  # só no próximo hello

    class TestBackendSemFala(BaseFala):
        recursos_backend = ("ferramentas", "ajuda", "voz")

        async def test_backend_antigo_descarta_fala(self):
            await self.iniciar()
            self.assertIn("fala", self.b.hello["recursos"])
            self.assertNotIn("fala", self.agente.recursos)
            f = await self.b.sintetizar(TEXTO, forcar=True, esperar_s=1.0)
            self.assertEqual(f.eventos, [])
            self.assertEqual(self.motor_p.pedidos, [])

    class TestFala(BaseFala):
        async def test_sucesso_pedacos_e_ordem(self):
            await self.iniciar()
            self.motor_p.pedacos = 10  # 10 × 0,2 s por segmento
            f = await self.b.sintetizar(TEXTO)
            self.conferir_fluxo(f)
            segs = falavel(TEXTO)
            self.assertEqual(self.motor_p.pedidos, [segs])  # o servidor recebe o texto falável, não o original
            self.assertEqual(len(f.audio), 10 * len(segs) * 4800 * 2)
            self.assertEqual(self.motor_r.pedidos, [])
            await self.ocioso()

        async def test_fala_curta_um_pedaco(self):
            await self.iniciar()
            self.motor_p.pedacos, self.motor_p.pedaco_amostras = 1, 1000
            f = await self.b.sintetizar("Sim.")
            self.conferir_fluxo(f)
            self.assertEqual(f.pedacos, [2000])  # menos de 0,2 s: sai no fim
            self.assertEqual(f.amostras, 1000)

        async def test_texto_vazio(self):
            await self.iniciar()
            f = await self.b.sintetizar("Fonte: acessos de hoje.")
            self.assertEqual((f.codigo, [e[0] for e in f.eventos]), ("TEXTO_VAZIO", ["error"]))
            self.assertEqual(self.motor_p.pedidos, [])
            self.motor_p.vazio = True  # o servidor não gerou nenhuma amostra
            f = await self.b.sintetizar(TEXTO)
            self.assertEqual(f.codigo, "TEXTO_VAZIO")
            self.assertEqual(self.motor_r.pedidos, [])  # TEXTO_VAZIO não tenta o reserva

        async def test_fala_invalida_e_descartes(self):
            await self.iniciar()
            fid = "f-" + "a" * 32
            for payload in ({"falaId": fid, "texto": TEXTO, "extra": 1}, {"falaId": fid, "texto": ""},
                            {"falaId": fid, "texto": "x" * 4001}, {"falaId": fid, "texto": 3}, {"falaId": fid}):
                f = await self.b.sintetizar(fala_id=fid, payload=payload)
                self.assertEqual(f.codigo, "FALA_INVALIDA", payload.keys())
            for ruim in ("f-" + "A" * 32, "v-" + "a" * 32, "a" * 32, 7):
                f = await self.b.sintetizar(fala_id="f-" + "b" * 32, payload={"falaId": ruim, "texto": TEXTO},
                                            esperar_s=0.5)
                self.assertEqual(f.eventos, [])
            self.assertEqual(self.motor_p.pedidos, [])

        async def test_falaid_repetido_em_andamento(self):
            await self.iniciar()
            self.motor_p.liberar.clear()
            fid = "f-" + "c" * 32
            f1 = await self.b.sintetizar(TEXTO, fala_id=fid, esperar_s=None)
            self.assertTrue(await _esperar(lambda: self.motor_p.pedidos))
            await self.b.sio.emit("assistant:voice:synthesize", {"falaId": fid, "texto": TEXTO},
                                  to=self.b.agente_sid, namespace="/assistant")
            await asyncio.sleep(0.2)
            self.motor_p.liberar.set()
            await self.b.esperar_fala(f1)
            self.conferir_fluxo(f1)  # um fluxo só, sem eventos repetidos
            self.assertEqual(len(self.motor_p.pedidos), 1)

        async def test_reserva_quando_principal_ocupado(self):
            await self.iniciar()
            self.motor_p.liberar.clear()  # a 1ª fala segura a vaga do principal
            f1 = await self.b.sintetizar(TEXTO, esperar_s=None)
            self.assertTrue(await _esperar(lambda: self.motor_p.pedidos))
            t0 = time.monotonic()
            f2 = await self.b.sintetizar(TEXTO)
            self.conferir_fluxo(f2)
            self.assertGreaterEqual(time.monotonic() - t0, 0.3)  # esperou FALA_ESPERA_S
            self.assertEqual(len(self.motor_r.pedidos), 1)
            self.motor_p.liberar.set()
            self.conferir_fluxo(await self.b.esperar_fala(f1))

        async def test_reserva_quando_principal_falha_antes_do_1o_pedaco(self):
            await self.iniciar()
            self.motor_p.erro_depois = 0
            f = await self.b.sintetizar(TEXTO)
            self.conferir_fluxo(f)  # um start só: a troca é invisível
            self.assertEqual((len(self.motor_p.pedidos), len(self.motor_r.pedidos)), (1, 1))

        async def test_reserva_quando_principal_demora(self):
            await self.iniciar()
            self.motor_p.atraso_primeiro_s = 2.0  # passa do prazo de 1 s (3 s em produção) do 1º áudio
            f = await self.b.sintetizar(TEXTO)
            self.conferir_fluxo(f)
            self.assertEqual(len(self.motor_r.pedidos), 1)
            await self.ocioso()
            self.assertTrue(await _esperar(lambda: self.motor_p.interrompidos == 1))  # o principal parou
            self.assertEqual(self.motor_p.gerados, 0)  # e nenhum pedaço dele saiu

        async def test_falha_depois_do_1o_pedaco_sem_nova_tentativa(self):
            await self.iniciar()
            self.motor_p.pedacos, self.motor_p.erro_depois = 10, 3
            f = await self.b.sintetizar(TEXTO)
            self.assertEqual(f.violacoes, [])
            self.assertEqual(f.codigo, "TTS_INDISPONIVEL")
            self.assertTrue(f.pedacos)  # o áudio tinha começado
            self.assertEqual(self.motor_r.pedidos, [])

        async def test_os_dois_falham(self):
            await self.iniciar()
            self.motor_p.erro_depois = self.motor_r.erro_depois = 0
            f = await self.b.sintetizar(TEXTO)
            self.assertEqual((f.codigo, [e[0] for e in f.eventos]), ("TTS_INDISPONIVEL", ["error"]))

        async def test_ocupado_e_fila_cheia(self):
            await self.iniciar()
            self.motor_p.liberar.clear()
            self.motor_r.liberar.clear()
            f1 = await self.b.sintetizar(TEXTO, esperar_s=None)  # principal
            self.assertTrue(await _esperar(lambda: self.motor_p.pedidos))
            f2 = await self.b.sintetizar(TEXTO, esperar_s=None)  # reserva, depois de 0,3 s
            self.assertTrue(await _esperar(lambda: self.motor_r.pedidos))
            f3 = await self.b.sintetizar(TEXTO)                  # principal sem vaga e reserva ocupado
            self.assertEqual((f3.codigo, [e[0] for e in f3.eventos]), ("TTS_OCUPADO", ["error"]))
            f4 = await self.b.sintetizar(TEXTO, esperar_s=None)  # espera a vaga do principal (3ª da fila)
            f5 = await self.b.sintetizar(TEXTO, esperar_s=2.0)   # fila do agente cheia: na hora
            self.assertEqual(f5.codigo, "TTS_OCUPADO")
            self.motor_p.liberar.set()
            self.motor_r.liberar.set()
            for f in (f1, f2):
                self.conferir_fluxo(await self.b.esperar_fala(f))
            await self.b.esperar_fala(f4)
            self.assertIn(f4.codigo, (None, "TTS_OCUPADO"))
            await self.ocioso()

        async def test_cancelamento_no_meio(self):
            await self.iniciar()
            self.motor_p.pedacos, self.motor_p.atraso_s = 300, 0.02
            f = await self.b.sintetizar(TEXTO, esperar_s=None)
            self.assertTrue(await _esperar(lambda: len(f.pedacos) >= 1))
            await self.b.cancelar_fala(f.fala_id)
            self.assertTrue(await _esperar(lambda: not self.agente._falas))  # noqa: SLF001
            self.assertTrue(await _esperar(lambda: self.motor_p.interrompidos == 1))
            gerados = self.motor_p.gerados
            await asyncio.sleep(0.4)
            self.assertEqual(self.motor_p.gerados, gerados)  # a geração parou de verdade
            self.assertLess(gerados, 100)
            self.assertEqual(f.tardios, 0)  # nada chegou depois do cancelamento
            self.assertEqual(f.violacoes, [])
            await self.ocioso()
            self.conferir_fluxo(await self.b.sintetizar(TEXTO))  # a vaga do principal voltou

        async def test_cancelar_falaid_desconhecido(self):
            await self.iniciar()
            await self.b.cancelar_fala("f-" + "d" * 32)
            await self.b.cancelar_fala("lixo")
            self.conferir_fluxo(await self.b.sintetizar(TEXTO))

        async def test_queda_do_backend_cancela(self):
            await self.iniciar()
            self.motor_p.pedacos, self.motor_p.atraso_s = 300, 0.02
            f = await self.b.sintetizar(TEXTO, esperar_s=None)
            self.assertTrue(await _esperar(lambda: len(f.pedacos) >= 1))
            await self.b.sio.disconnect(self.b.agente_sid, namespace="/assistant")
            self.assertTrue(await _esperar(lambda: not self.agente._falas))  # noqa: SLF001
            self.assertTrue(await _esperar(lambda: self.motor_p.interrompidos == 1))
            self.assertTrue(await _esperar(lambda: self.srv_p.em_andamento == 0))

        async def test_corte_em_35s(self):
            await self.iniciar()
            self.motor_p.pedacos, self.motor_p.pedaco_amostras = 45, 24000  # 45 s por segmento
            f = await self.b.sintetizar("Sim.", esperar_s=20)
            self.conferir_fluxo(f)
            self.assertEqual(f.amostras, 35 * 24000)
            await self.ocioso()

        async def test_tts_cai_depois_do_hello(self):
            await self.iniciar()
            await self.derrubar("principal")
            await self.derrubar("reserva")
            self.assertTrue(await _esperar(lambda: not self.agente.fala_disponivel))
            f = await self.b.sintetizar(TEXTO)
            self.assertEqual(f.codigo, "TTS_INDISPONIVEL")
            await self.subir("reserva")
            self.assertTrue(await _esperar(lambda: self.agente.fala_disponivel))
            self.conferir_fluxo(await self.b.sintetizar(TEXTO))

        async def test_principal_cai_e_reserva_assume(self):
            await self.iniciar()
            await self.derrubar("principal")
            # Antes do `saude` perceber: a falha de conexão já leva ao reserva.
            f = await self.b.sintetizar(TEXTO)
            self.conferir_fluxo(f)
            self.assertEqual(len(self.motor_r.pedidos), 1)
            self.assertTrue(await _esperar(lambda: self.agente.fala_ok.get("principal") is False))

        async def test_canario_sem_texto_nem_audio_no_log(self):
            await self.iniciar()
            with self.assertLogs(level=logging.DEBUG) as cap:
                logging.getLogger("accessos_agente").info("marcador do teste")
                f = await self.b.sintetizar(TEXTO_CANARIO)
                self.conferir_fluxo(f)
                f = await self.b.sintetizar(TEXTO)
                self.conferir_fluxo(f)
                self.motor_p.erro_depois = self.motor_r.erro_depois = 0
                await self.b.sintetizar(TEXTO_CANARIO)
                await self.b.sintetizar(fala_id="f-" + "e" * 32,
                                        payload={"falaId": "f-" + "e" * 32, "texto": TEXTO_CANARIO, "x": 1})
            _sem_conteudo(self, cap)
            self.assertTrue(any("fala f-" in r.getMessage() and " ok " in r.getMessage() for r in cap.records))
            self.assertTrue(any("síntese ok" in r.getMessage() for r in cap.records))  # o log do servidor também

    class TestTimeoutFala(BaseFala):
        async def test_timeout_do_agente(self):
            await self.iniciar(fala_timeout_s=1.0)
            self.motor_p.pedacos, self.motor_p.atraso_s = 100, 0.1
            t0 = time.monotonic()
            f = await self.b.sintetizar(TEXTO)
            self.assertEqual(f.codigo, "TTS_TIMEOUT")
            self.assertEqual(f.violacoes, [])
            self.assertLess(time.monotonic() - t0, 3.0)
            self.assertTrue(await _esperar(lambda: self.motor_p.interrompidos == 1))
            await self.ocioso()


if __name__ == "__main__":
    unittest.main()
