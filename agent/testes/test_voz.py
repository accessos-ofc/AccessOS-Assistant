"""Testes da voz, fase 1 (docs/PROTOCOLO_AGENTE.md §11): só transcrição.

- servidor de STT (unix socket) com o motor falso ou com o MotorWhisper sobre modelo e
  decodificador falsos: health, permissão do socket, limites, fila, zeragem dos buffers;
- decodificação real com PyAV (pulada quando `av`/`numpy` não estão instalados);
- agente + backend falso + STT: `recursos: ["voz"]` no hello só com STT_HABILITADO=1 e
  health ok (sem isso, o hello é exatamente o da rodada 3, sem `recursos`), ack sem
  `recursos` (backend sem voz) e o handler de `assistant:voice:audio` (sucesso, erros do
  STT, timeout, áudio inválido, fila cheia, STT caído);
- nenhum texto transcrito nem áudio aparece no log.

Não precisa de faster-whisper nem de av. Os testes com o agente precisam do venv-agente
(python-socketio), como test_transporte:
    cd agent && python3 -m unittest testes.test_voz -v
"""

from __future__ import annotations

import array
import asyncio
import dataclasses
import io
import logging
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from accessos_agente.config import Config  # noqa: E402
from accessos_agente.voz import (MAX_AUDIO_BYTES, ErroVoz, caminho_socket_padrao, limpar_texto,  # noqa: E402
                                 normalizar_mime)
from accessos_agente.voz import decodificar as mod_decodificar  # noqa: E402
from accessos_agente.voz.cliente import ClienteSTT  # noqa: E402
from accessos_agente.voz.protocolo import montar  # noqa: E402
from accessos_agente.voz.servidor import ConfigSTT, MotorWhisper, ServidorSTT, preparar_socket  # noqa: E402

try:
    import socketio  # noqa: F401
    TEM_SOCKETIO = True
except ImportError:  # pragma: no cover - venv sem python-socketio
    TEM_SOCKETIO = False

TEXTO_SECRETO = "placa SEGREDO9Z9 no portão da garagem"
AUDIO_SECRETO = b"\x1aE\xdf\xa3" + b"AUDIO-MARCADOR-7781" * 64
WEBM = "audio/webm;codecs=opus"


class MotorFalso:
    """Faz o papel de MotorWhisper.transcrever (síncrono, numa thread do servidor)."""

    def __init__(self):
        self.texto = TEXTO_SECRETO
        self.erro = None
        self.excecao = None
        self.atraso_s = 0.0
        self.liberar = threading.Event()
        self.liberar.set()
        self.recebidos = []
        self.buffers = []

    def transcrever(self, dados, mime):
        self.recebidos.append((bytes(dados), mime))
        self.buffers.append(dados)
        self.liberar.wait(10)
        if self.atraso_s:
            time.sleep(self.atraso_s)
        if self.excecao is not None:
            raise self.excecao
        if self.erro:
            raise ErroVoz(self.erro, "teste")
        return {"texto": self.texto, "duracao_s": 1.5}


class ModeloFalso:
    """Faz o papel de faster_whisper.WhisperModel: guarda os kwargs e devolve segmentos."""

    def __init__(self, textos=(" placa SEGREDO9Z9 ", " no portão da garagem")):
        self.textos = textos
        self.chamadas = []

    def transcribe(self, audio, **kw):
        self.chamadas.append(({"amostras": len(audio)}, kw))
        return iter(SimpleNamespace(text=t) for t in self.textos), SimpleNamespace(duration=len(audio) / 16000)


def _dir_curto() -> str:
    # sun_path tem 108 bytes: o diretório temporário fica curto de propósito.
    return tempfile.mkdtemp(prefix="vz", dir="/tmp" if os.path.isdir("/tmp") else None)


class ComSTT(unittest.IsolatedAsyncioTestCase):
    simultaneas = 1
    fila = 2

    async def asyncSetUp(self):
        self.dir = _dir_curto()
        self.caminho = os.path.join(self.dir, "run", "stt.sock")
        self.motor = MotorFalso()
        self.srv = None

    async def subir_stt(self, motor=None, **mudar):
        cfg = ConfigSTT(socket=self.caminho, simultaneas=self.simultaneas, fila=self.fila, **mudar)
        self.srv = ServidorSTT(cfg, motor or self.motor, info={"modelo": "falso", "device": "cpu",
                                                                 "compute_type": "int8"})
        await self.srv.iniciar()
        return self.srv

    async def asyncTearDown(self):
        self.motor.liberar.set()
        if self.srv is not None:
            await self.srv.encerrar()
        shutil.rmtree(self.dir, ignore_errors=True)


# ---------------------------------------------------------------------------- funções puras
class TestFuncoes(unittest.TestCase):
    def test_mime_whitelist(self):
        self.assertEqual(normalizar_mime('audio/webm; codecs="opus"'), WEBM)
        self.assertEqual(normalizar_mime("AUDIO/OGG;codecs=opus; rate=48000"), "audio/ogg;codecs=opus")
        self.assertEqual(normalizar_mime("audio/mp4"), "audio/mp4")
        for ruim in ("audio/wav", "audio/mp4;codecs=mp4a.40.2", "video/webm", "", None, 3, "audio/webm;codecs=vp8",
                     "audio/webm;codecs=opus;codecs=opus", "x" * 200):
            self.assertIsNone(normalizar_mime(ruim), ruim)

    def test_limpar_texto(self):
        self.assertEqual(limpar_texto("  abrir \n o   portão  "), "abrir o portão")
        self.assertEqual(len(limpar_texto("a " * 3000)), 1999)  # corta em 2000 e tira o espaço final
        self.assertEqual(limpar_texto(None), "")

    def test_config_agente(self):
        c = Config.do_ambiente({"ASSISTANT_DATA_DIR": "/srv/dados/accessos-assistant"})
        self.assertFalse(c.stt_habilitado)
        self.assertEqual(c.stt_socket, "/srv/dados/accessos-assistant/run/voz/stt.sock")
        c = Config.do_ambiente({"STT_HABILITADO": "1", "STT_SOCKET": "/x/stt.sock", "STT_TIMEOUT_S": "12",
                                "STT_MAX_SIMULTANEAS": "2", "STT_FILA": "0"})
        self.assertTrue(c.stt_habilitado)
        self.assertEqual((c.stt_socket, c.stt_timeout_s, c.stt_simultaneas, c.stt_fila), ("/x/stt.sock", 12.0, 2, 0))
        with self.assertRaises(ValueError):
            Config.do_ambiente({"STT_MAX_SIMULTANEAS": "3"})
        self.assertEqual(caminho_socket_padrao({}), "")

    def test_config_servidor(self):
        c = ConfigSTT.do_ambiente({"ASSISTANT_DATA_DIR": "/srv/dados/accessos-assistant"})
        self.assertEqual((c.modelo, c.device, c.compute_type, c.simultaneas), ("large-v3-turbo", "cpu", "int8", 1))
        self.assertEqual(c.socket, "/srv/dados/accessos-assistant/run/voz/stt.sock")
        g = ConfigSTT.do_ambiente({"STT_SOCKET": "/x/s.sock", "STT_DEVICE": "cuda", "STT_THREADS": "8"})
        self.assertEqual((g.compute_type, g.threads), ("int8_float16", 8))
        for ruim in ({"STT_SOCKET": "/x/s.sock", "STT_DEVICE": "rocm"}, {}, {"STT_SOCKET": "relativo.sock"},
                     {"STT_SOCKET": "/" + "d" * 120 + "/s.sock"}):
            with self.assertRaises(ValueError):
                ConfigSTT.do_ambiente(ruim)

    def test_motor_whisper_parametros_e_zeragem(self):
        modelo = ModeloFalso()
        pcm = array.array("f", [0.25] * 16000)

        def decodificar(dados, mime):
            self.assertEqual(mime, WEBM)
            return pcm

        r = MotorWhisper(modelo, decodificar=decodificar).transcrever(bytearray(b"x"), WEBM)
        self.assertEqual(r["texto"], TEXTO_SECRETO)
        self.assertAlmostEqual(r["duracao_s"], 1.0)
        self.assertTrue(all(v == 0.0 for v in pcm))  # PCM zerado depois de transcrever
        kw = modelo.chamadas[0][1]
        self.assertEqual((kw["language"], kw["vad_filter"], kw["beam_size"]), ("pt", True, 1))
        self.assertIsNone(kw["initial_prompt"])

    def test_motor_whisper_transcricao_vazia(self):
        pcm = array.array("f", [0.1] * 1600)
        with self.assertRaises(ErroVoz) as e:
            MotorWhisper(ModeloFalso(textos=("  ", "")), decodificar=lambda d, m: pcm).transcrever(b"x", WEBM)
        self.assertEqual(e.exception.codigo, "TRANSCRICAO_VAZIA")
        self.assertTrue(all(v == 0.0 for v in pcm))


# ---------------------------------------------------------------------------- servidor de STT
class TestServidorSTT(ComSTT):
    async def test_saude_e_permissoes(self):
        await self.subir_stt()
        s = await ClienteSTT(self.caminho).saude()
        self.assertEqual((s["ok"], s["pronto"], s["modelo"], s["device"]), (True, True, "falso", "cpu"))
        self.assertEqual(stat.S_IMODE(os.stat(self.caminho).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.caminho)).st_mode), 0o700)
        self.assertIsNone(await ClienteSTT(self.caminho + ".nao").saude())

    async def test_socket_em_uso_e_socket_velho(self):
        await self.subir_stt()
        with self.assertRaises(RuntimeError):
            preparar_socket(self.caminho)
        await self.srv.encerrar()
        self.srv = None
        self.assertFalse(os.path.exists(self.caminho))  # encerrar apaga o socket
        velho = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        velho.bind(self.caminho)
        velho.close()  # socket sem servidor (processo morreu)
        await self.subir_stt()
        self.assertIsNotNone(await ClienteSTT(self.caminho).saude())

    async def test_diretorio_aberto_e_corrigido_e_link_recusado(self):
        os.makedirs(os.path.dirname(self.caminho), mode=0o777)
        os.chmod(os.path.dirname(self.caminho), 0o777)
        await self.subir_stt()
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.caminho)).st_mode), 0o700)
        alvo = os.path.join(self.dir, "alvo")
        os.mkdir(alvo)
        link = os.path.join(self.dir, "link")
        os.symlink(alvo, link)
        with self.assertRaises(RuntimeError):
            preparar_socket(os.path.join(link, "stt.sock"))

    async def test_transcricao_e_buffer_zerado(self):
        await self.subir_stt()
        texto = await ClienteSTT(self.caminho).transcrever(AUDIO_SECRETO, 'audio/webm; codecs="opus"', 5)
        self.assertEqual(texto, TEXTO_SECRETO)
        self.assertEqual(self.motor.recebidos, [(AUDIO_SECRETO, WEBM)])
        self.assertEqual(bytes(self.motor.buffers[0]), bytes(len(AUDIO_SECRETO)))  # zerado pelo servidor
        self.assertEqual(self.srv.atendidos, 1)

    async def test_motor_whisper_com_decodificacao_mockada(self):
        modelo = ModeloFalso()
        vistos = []

        def decodificar(dados, mime):
            vistos.append((bytes(dados), mime))
            return array.array("f", [0.5] * 32000)

        await self.subir_stt(motor=MotorWhisper(modelo, decodificar=decodificar))
        texto = await ClienteSTT(self.caminho).transcrever(AUDIO_SECRETO, "audio/ogg;codecs=opus", 5)
        self.assertEqual(texto, TEXTO_SECRETO)
        self.assertEqual(vistos, [(AUDIO_SECRETO, "audio/ogg;codecs=opus")])
        self.assertEqual(modelo.chamadas[0][0]["amostras"], 32000)

    async def test_erros_do_motor(self):
        await self.subir_stt()
        c = ClienteSTT(self.caminho)
        for codigo in ("AUDIO_INVALIDO", "TRANSCRICAO_VAZIA"):
            self.motor.erro = codigo
            with self.assertRaises(ErroVoz) as e:
                await c.transcrever(AUDIO_SECRETO, WEBM, 5)
            self.assertEqual(e.exception.codigo, codigo)
        self.motor.erro, self.motor.excecao = None, RuntimeError("falha " + TEXTO_SECRETO)
        with self.assertRaises(ErroVoz) as e:
            await c.transcrever(AUDIO_SECRETO, WEBM, 5)
        self.assertEqual(e.exception.codigo, "STT_INDISPONIVEL")
        self.assertIsNotNone(await c.saude())  # o servidor continua no ar

    async def test_limites_do_cabecalho(self):
        await self.subir_stt()

        async def trocar(bruto: bytes) -> bytes:
            r, w = await asyncio.open_unix_connection(self.caminho)
            w.write(bruto)
            await w.drain()
            resp = await asyncio.wait_for(r.read(), 5)
            w.close()
            return resp

        def cab(**kw):
            return montar({"v": 1, "op": "transcrever", "mime": WEBM, "bytes": 10, **kw})

        for bruto in (cab(mime="audio/wav"), cab(bytes=MAX_AUDIO_BYTES + 1), cab(bytes=0), cab(bytes=True),
                      cab(extra=1)):
            self.assertIn(b'"AUDIO_INVALIDO"', await trocar(bruto + b"x" * 10))
        self.assertIn(b"PEDIDO_INVALIDO", await trocar(montar({"v": 1, "op": "apagar"})))
        self.assertIn(b"PEDIDO_INVALIDO", await trocar(montar({"v": 2, "op": "saude"})))
        self.assertEqual(await trocar((10_000).to_bytes(4, "big") + b"{" * 100), b"")  # cabeçalho grande: fecha
        self.assertEqual(await trocar((5).to_bytes(4, "big") + b"nada!"), b"")          # não é JSON: fecha
        self.assertEqual(self.motor.recebidos, [])
        # Corpo menor que o anunciado: o servidor descarta quando a conexão fecha.
        r, w = await asyncio.open_unix_connection(self.caminho)
        w.write(cab(bytes=100) + b"y" * 10)
        await w.drain()
        w.write_eof()
        self.assertEqual(await asyncio.wait_for(r.read(), 5), b"")
        w.close()
        self.assertEqual(self.motor.recebidos, [])
        # Cliente recusa antes de mandar: mime fora da lista ou áudio grande demais.
        for dados, mime in ((b"x", "audio/wav"), (b"x" * (MAX_AUDIO_BYTES + 1), WEBM), (b"", WEBM)):
            with self.assertRaises(ErroVoz) as e:
                await ClienteSTT(self.caminho).transcrever(dados, mime, 5)
            self.assertEqual(e.exception.codigo, "AUDIO_INVALIDO")

    async def test_fila_cheia_no_servidor(self):
        self.fila = 0
        await self.subir_stt()
        self.motor.liberar.clear()
        c = ClienteSTT(self.caminho)
        primeira = asyncio.ensure_future(c.transcrever(AUDIO_SECRETO, WEBM, 5))
        for _ in range(50):
            if self.srv.em_andamento:
                break
            await asyncio.sleep(0.02)
        with self.assertRaises(ErroVoz) as e:
            await c.transcrever(AUDIO_SECRETO, WEBM, 5)
        self.assertEqual(e.exception.codigo, "STT_INDISPONIVEL")
        self.motor.liberar.set()
        self.assertEqual(await primeira, TEXTO_SECRETO)

    async def _esperar(self, cond, vezes: int = 100) -> None:
        for _ in range(vezes):
            if cond():
                return
            await asyncio.sleep(0.02)

    async def test_timeout_do_cliente_na_fila_nao_transcreve(self):
        # simultaneas=1, fila=2: um pedido no motor e dois que o cliente abandona na fila.
        await self.subir_stt()
        self.motor.liberar.clear()
        c = ClienteSTT(self.caminho)
        primeira = asyncio.ensure_future(c.transcrever(AUDIO_SECRETO, WEBM, 5))
        await self._esperar(lambda: self.srv.em_andamento)
        with self.assertLogs("accessos_agente.voz", level=logging.DEBUG) as cap:
            for _ in range(2):
                with self.assertRaises(ErroVoz) as e:
                    await c.transcrever(AUDIO_SECRETO, WEBM, 0.3)
                self.assertEqual(e.exception.codigo, "STT_TIMEOUT")
            # As vagas da fila voltam sem esperar o motor: só o pedido em andamento segue ocupando.
            await self._esperar(lambda: self.srv.ocupacao == 1)
        _sem_conteudo(self, cap)
        self.assertEqual((self.srv.ocupacao, self.srv.abandonados), (1, 2))
        nova = asyncio.ensure_future(c.transcrever(AUDIO_SECRETO, WEBM, 5))  # fila livre: não é STT_INDISPONIVEL
        await self._esperar(lambda: self.srv.ocupacao == 2)
        self.motor.liberar.set()
        self.assertEqual(await primeira, TEXTO_SECRETO)
        self.assertEqual(await nova, TEXTO_SECRETO)
        self.assertEqual(len(self.motor.recebidos), 2)  # os abandonados nunca chegaram ao motor
        self.assertEqual(self.srv.atendidos, 2)
        self.assertEqual((await c.saude())["abandonados"], 2)

    async def test_bytes_alem_do_corpo_na_fila_descartados(self):
        await self.subir_stt()
        self.motor.liberar.clear()
        c = ClienteSTT(self.caminho)
        primeira = asyncio.ensure_future(c.transcrever(AUDIO_SECRETO, WEBM, 5))
        await self._esperar(lambda: self.srv.em_andamento)
        r, w = await asyncio.open_unix_connection(self.caminho)
        w.write(montar({"v": 1, "op": "transcrever", "mime": WEBM, "bytes": 10}) + b"z" * 10 + b"sobra")
        await w.drain()
        self.assertEqual(await asyncio.wait_for(r.read(), 5), b"")  # fora do protocolo: fecha sem resposta
        w.close()
        self.assertEqual(self.srv.ocupacao, 1)
        self.motor.liberar.set()
        self.assertEqual(await primeira, TEXTO_SECRETO)
        self.assertEqual(len(self.motor.recebidos), 1)

    async def test_timeout_do_cliente_em_andamento(self):
        # Já no motor não dá para interromper a thread: termina, a resposta vai para ninguém e a vaga volta.
        await self.subir_stt()
        self.motor.liberar.clear()
        with self.assertRaises(ErroVoz) as e:
            await ClienteSTT(self.caminho).transcrever(AUDIO_SECRETO, WEBM, 0.3)
        self.assertEqual(e.exception.codigo, "STT_TIMEOUT")
        self.assertEqual(len(self.motor.recebidos), 1)
        self.motor.liberar.set()
        for _ in range(100):  # o servidor termina, tenta responder a quem já foi embora e libera a vaga
            if self.srv.ocupacao == 0:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.srv.ocupacao, 0)
        self.assertEqual(await ClienteSTT(self.caminho).transcrever(AUDIO_SECRETO, WEBM, 5), TEXTO_SECRETO)

    async def test_log_sem_audio_nem_texto(self):
        await self.subir_stt()
        c = ClienteSTT(self.caminho)
        with self.assertLogs(level=logging.DEBUG) as cap:
            logging.getLogger("accessos_agente.voz").info("marcador do teste")
            await c.transcrever(AUDIO_SECRETO, WEBM, 5)
            self.motor.excecao = RuntimeError(TEXTO_SECRETO)
            with self.assertRaises(ErroVoz):
                await c.transcrever(AUDIO_SECRETO, WEBM, 5)
        _sem_conteudo(self, cap)
        self.assertTrue(any("transcrição ok" in r.getMessage() for r in cap.records))


def _sem_conteudo(tc: unittest.TestCase, cap) -> None:
    marcadores = ("SEGREDO9Z9", "portão da garagem", "AUDIO-MARCADOR", repr(AUDIO_SECRETO[:12]))
    for r in cap.records:
        msg = r.getMessage() + (logging.Formatter().formatException(r.exc_info) if r.exc_info else "")
        for m in marcadores:
            tc.assertNotIn(m, msg, f"conteúdo no log: {r.name}: {msg[:200]}")


# ---------------------------------------------------------------------------- decodificação real (PyAV)
def _gerar_audio(segundos: float, formato: str = "webm", codec: str = "libopus") -> bytes:
    import av
    import numpy as np

    saida = io.BytesIO()
    with av.open(saida, mode="w", format=formato) as cont:
        faixa = cont.add_stream(codec, rate=48000)
        faixa.layout = "mono"
        amostras = int(segundos * 48000)
        t = np.arange(amostras, dtype=np.float32) / 48000
        onda = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32).reshape(1, -1)
        bloco = 960
        for i in range(0, amostras, bloco):
            q = av.AudioFrame.from_ndarray(np.ascontiguousarray(onda[:, i:i + bloco]), format="flt", layout="mono")
            q.sample_rate = 48000
            q.pts = i
            for pacote in faixa.encode(q):
                cont.mux(pacote)
        for pacote in faixa.encode(None):
            cont.mux(pacote)
    return saida.getvalue()


@unittest.skipUnless(mod_decodificar.disponivel(), "PyAV/numpy ausentes (venv-voz)")
class TestDecodificarPyAV(unittest.TestCase):
    def test_webm_opus(self):
        a = mod_decodificar.decodificar(bytearray(_gerar_audio(1.0)), WEBM)
        self.assertEqual(str(a.dtype), "float32")
        self.assertEqual(a.ndim, 1)
        self.assertAlmostEqual(len(a) / 16000, 1.0, delta=0.1)

    def test_ogg_opus(self):
        a = mod_decodificar.decodificar(_gerar_audio(0.5, "ogg"), "audio/ogg;codecs=opus")
        self.assertAlmostEqual(len(a) / 16000, 0.5, delta=0.1)

    def test_mp4_aac(self):
        a = mod_decodificar.decodificar(_gerar_audio(0.5, "mp4", "aac"), "audio/mp4")
        self.assertAlmostEqual(len(a) / 16000, 0.5, delta=0.1)

    def test_longo_demais(self):
        with self.assertRaises(ErroVoz) as e:
            mod_decodificar.decodificar(_gerar_audio(2.0), WEBM, max_duracao_s=1.0)
        self.assertEqual(e.exception.codigo, "AUDIO_INVALIDO")

    def test_lixo_e_formato_trocado(self):
        for dados, mime in ((b"nao e audio" * 100, WEBM), (_gerar_audio(0.5), "audio/mp4"), (b"", WEBM),
                            (_gerar_audio(0.5)[:200], WEBM)):
            with self.assertRaises(ErroVoz) as e:
                mod_decodificar.decodificar(dados, mime)
            self.assertEqual(e.exception.codigo, "AUDIO_INVALIDO")


# ---------------------------------------------------------------------------- agente + backend falso
if TEM_SOCKETIO:
    from accessos_agente.contrato import contrato_padrao
    from accessos_agente.transporte import Agente
    from test_nucleo import resp_texto
    from test_transporte import PERGUNTA, Base

    HELLO_R3 = {"versao_agente", "contrato", "modelo", "max_concorrencia"}

    class BaseVoz(Base):
        simultaneas = 1
        fila = 2
        stt_timeout = 3.0
        subir_stt_antes = True
        recursos_backend = ("voz",)
        hello_estrito = False

        async def asyncSetUp(self):
            await super().asyncSetUp()
            self.b.recursos_backend = self.recursos_backend
            self.b.hello_estrito = self.hello_estrito
            self.dir = _dir_curto()
            self.caminho = os.path.join(self.dir, "run", "stt.sock")
            self.motor = MotorFalso()
            self.srv = None
            if self.subir_stt_antes:
                await self.subir_stt()
            self.cfg = dataclasses.replace(self.cfg, stt_habilitado=True, stt_socket=self.caminho,
                                           stt_timeout_s=self.stt_timeout, stt_simultaneas=self.simultaneas,
                                           stt_fila=self.fila, stt_saude_s=0.2)

        async def iniciar(self, **mudar):
            await super().iniciar(**mudar)
            await asyncio.wait_for(self.agente.pronto.wait(), 10)  # o ack (e os recursos) já foi lido

        async def subir_stt(self):
            self.srv = ServidorSTT(ConfigSTT(socket=self.caminho, simultaneas=2, fila=8), self.motor,
                                   info={"modelo": "falso", "device": "cpu", "compute_type": "int8"})
            await self.srv.iniciar()

        async def asyncTearDown(self):
            self.motor.liberar.set()
            await super().asyncTearDown()
            if self.srv is not None:
                await self.srv.encerrar()
            shutil.rmtree(self.dir, ignore_errors=True)

    class TestHelloVoz(BaseVoz):
        async def test_hello_com_voz(self):
            await self.iniciar()
            self.assertEqual(set(self.b.hello), HELLO_R3 | {"recursos"})
            self.assertEqual(self.b.hello["recursos"], ["voz"])
            self.assertEqual(self.agente.recursos, frozenset({"voz"}))
            self.assertTrue(self.agente.stt_ok)

        async def test_pergunta_igual_com_voz(self):
            # A voz não muda o caminho da pergunta: mesmo payload, mesma resposta.
            await self.iniciar()
            self.v.roteiro = [resp_texto("Hoje a placa passou 2 vezes.")]
            r = await self.b.perguntar(PERGUNTA)
            self.assertIsNone(r.erro, r.erro)
            self.assertEqual(r.resposta["texto"], "Hoje a placa passou 2 vezes.")

        async def test_hello_sem_voz_com_stt_desabilitado(self):
            await self.iniciar(stt_habilitado=False)
            self.assertEqual(set(self.b.hello), HELLO_R3)  # o hello da rodada 3, sem `recursos`
            self.assertEqual(self.agente.recursos, frozenset())
            self.assertIsNone(self.agente.stt)
            self.assertIsNone(await self.b.enviar_audio(AUDIO_SECRETO, forcar=True, esperar_s=1.0))
            self.assertEqual(self.motor.recebidos, [])

    class TestHelloSemSTT(BaseVoz):
        subir_stt_antes = False

        async def test_hello_sem_voz_com_stt_fora(self):
            await self.iniciar()
            self.assertEqual(set(self.b.hello), HELLO_R3)
            self.assertEqual(self.agente.recursos, frozenset())
            self.assertFalse(self.agente.stt_ok)
            # Áudio sem o recurso negociado: o agente descarta sem responder.
            self.assertIsNone(await self.b.enviar_audio(AUDIO_SECRETO, forcar=True, esperar_s=1.0))
            # O STT sobe depois: o health volta, mas a voz só entra no próximo hello.
            await self.subir_stt()
            for _ in range(50):
                if self.agente.stt_ok:
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(self.agente.stt_ok)
            self.assertNotIn("voz", self.agente.recursos)

    class TestBackendSemVoz(BaseVoz):
        recursos_backend = ()

        async def test_backend_nao_aceita_voz(self):
            await self.iniciar()
            self.assertEqual(self.b.hello["recursos"], ["voz"])
            self.assertEqual(self.agente.recursos, frozenset())
            self.assertIsNone(await self.b.enviar_audio(AUDIO_SECRETO, forcar=True, esperar_s=1.0))
            self.assertEqual(self.motor.recebidos, [])

    class TestAckSemRecursos(BaseVoz):
        recursos_backend = None  # backend que aceita o campo no hello mas não devolve `recursos` no ack

        async def test_ack_sem_recursos_desliga_a_voz_e_o_resto_funciona(self):
            await self.iniciar()
            self.assertEqual(self.b.hello["recursos"], ["voz"])
            self.assertEqual(self.agente.recursos, frozenset())
            self.assertIsNone(await self.b.enviar_audio(AUDIO_SECRETO, forcar=True, esperar_s=1.0))
            self.assertEqual(self.motor.recebidos, [])
            self.v.roteiro = [resp_texto("ok")]
            r = await self.b.perguntar(PERGUNTA)
            self.assertIsNone(r.erro, r.erro)

    class TestBackendR3Estrito(BaseVoz):
        hello_estrito = True  # o backend da rodada 3 sem voz: campo a mais no hello = PAYLOAD_INVALIDO

        async def test_sem_stt_o_hello_da_rodada_3_passa(self):
            await self.iniciar(stt_habilitado=False)
            self.assertEqual(set(self.b.hello), HELLO_R3)
            self.v.roteiro = [resp_texto("ok")]
            r = await self.b.perguntar(PERGUNTA)
            self.assertIsNone(r.erro, r.erro)

        async def test_com_stt_recusado_reconecta_com_o_hello_da_rodada_3(self):
            # Backend da rodada 3 sem voz recusa `recursos`: o agente reconecta uma vez, sem voz, e o texto segue.
            with self.assertLogs("accessos_agente", level=logging.ERROR) as cap:
                await self.iniciar()
            self.assertIsNone(self.agente.fatal)
            self.assertEqual(len(self.b.hellos_recebidos), 2)
            self.assertEqual(self.b.hellos_recebidos[0]["recursos"], ["voz"])
            self.assertEqual(set(self.b.hellos_recebidos[1]), HELLO_R3)
            self.assertEqual(set(self.b.hello), HELLO_R3)
            self.assertEqual(self.agente.recursos, frozenset())
            self.assertTrue(any("PAYLOAD_INVALIDO" in r.getMessage() and "SEM voz" in r.getMessage()
                                for r in cap.records))
            self.v.roteiro = [resp_texto("ok")]
            r = await self.b.perguntar(PERGUNTA)
            self.assertIsNone(r.erro, r.erro)
            self.assertIsNone(await self.b.enviar_audio(AUDIO_SECRETO, forcar=True, esperar_s=1.0))
            self.assertEqual(self.motor.recebidos, [])

        async def test_recusa_depois_do_hello_da_rodada_3_continua_fatal(self):
            # A tolerância vale uma vez e só para `recursos`: o hello da rodada 3 recusado para o agente (saída 3).
            self.b.contrato = dict(self.b.contrato, tools_sha256="0" * 64)
            self.agente = Agente(self.cfg, contrato_padrao())
            with self.assertLogs("accessos_agente", level=logging.ERROR):
                self.tarefa = asyncio.get_running_loop().create_task(self.agente.rodar())
                codigo = await asyncio.wait_for(self.tarefa, 10)
            self.assertEqual(codigo, 3)
            self.assertIn("CONTRATO_DIVERGENTE", self.agente.fatal)
            self.assertEqual([("recursos" in h) for h in self.b.hellos_recebidos], [True, False])

    class TestLerRecursos(BaseVoz):
        async def test_so_voz_e_so_se_declarada(self):
            ag = Agente(self.cfg, contrato_padrao())
            ag._recursos_hello = ["voz"]  # noqa: SLF001
            for ack, esperado in (({"recursos": ["voz", "ferramentas", "ajuda", "x"]}, {"voz"}),
                                  ({"recursos": ["ferramentas"]}, set()), ({"recursos": "voz"}, set()),
                                  ({"recursos": None}, set()), ({}, set())):
                ag._ler_recursos(ack)  # noqa: SLF001
                self.assertEqual(ag.recursos, frozenset(esperado), ack)
            ag._recursos_hello = []  # noqa: SLF001
            ag._ler_recursos({"recursos": ["voz"]})  # noqa: SLF001
            self.assertEqual(ag.recursos, frozenset())

    class TestAudio(BaseVoz):
        async def test_sucesso(self):
            await self.iniciar()
            r = await self.b.enviar_audio(AUDIO_SECRETO, 'audio/webm; codecs="opus"', request_id="v-" + "a" * 32)
            self.assertEqual(r, {"evento": "transcript", "requestId": "v-" + "a" * 32, "texto": TEXTO_SECRETO})
            self.assertEqual(self.motor.recebidos, [(AUDIO_SECRETO, WEBM)])
            self.assertEqual(self.b.voz_descartados, 0)
            await asyncio.sleep(0.1)
            self.assertEqual(self.agente._voz, {})  # noqa: SLF001

        async def test_erros_do_stt(self):
            await self.iniciar()
            for codigo in ("AUDIO_INVALIDO", "TRANSCRICAO_VAZIA"):
                self.motor.erro = codigo
                r = await self.b.enviar_audio(AUDIO_SECRETO)
                self.assertEqual((r["evento"], r["codigo"]), ("error", codigo))
            self.motor.erro, self.motor.texto = None, "   "
            r = await self.b.enviar_audio(AUDIO_SECRETO)  # texto em branco do servidor: vazia no agente
            self.assertEqual((r["evento"], r["codigo"]), ("error", "TRANSCRICAO_VAZIA"))
            self.motor.texto, self.motor.excecao = TEXTO_SECRETO, RuntimeError("quebrou")
            r = await self.b.enviar_audio(AUDIO_SECRETO)
            self.assertEqual((r["evento"], r["codigo"]), ("error", "STT_INDISPONIVEL"))
            self.assertTrue(self.agente.stt_ok)  # o health responde: não é queda do serviço
            self.motor.excecao = None
            r = await self.b.enviar_audio(AUDIO_SECRETO)
            self.assertEqual(r["evento"], "transcript")

        async def test_audio_invalido(self):
            await self.iniciar()
            ruins = [
                {"mime": "audio/wav"},
                {"data": "não é binário"},
                {"data": b""},
                {"data": b"x" * (MAX_AUDIO_BYTES + 1)},
            ]
            for mudar in ruins:
                rid = "v-" + os.urandom(8).hex()
                corpo = {"requestId": rid, "mime": WEBM, "data": AUDIO_SECRETO, **mudar}
                r = await self.b.enviar_audio(request_id=rid, payload=corpo)
                self.assertEqual((r["evento"], r["codigo"]), ("error", "AUDIO_INVALIDO"), mudar.keys())
            rid = "v-" + os.urandom(8).hex()
            r = await self.b.enviar_audio(request_id=rid, payload={"requestId": rid, "mime": WEBM,
                                                                     "data": AUDIO_SECRETO, "extra": 1})
            self.assertEqual(r["codigo"], "AUDIO_INVALIDO")
            # requestId inválido: sem id para responder, o agente só descarta.
            r = await self.b.enviar_audio(request_id="v-x", esperar_s=1.0,
                                          payload={"requestId": "v x!", "mime": WEBM, "data": AUDIO_SECRETO})
            self.assertIsNone(r)
            self.assertEqual(self.motor.recebidos, [])

        async def test_fila_cheia(self):
            # 1 simultânea + 2 na fila: a 4ª gravação ao mesmo tempo volta STT_INDISPONIVEL na hora.
            await self.iniciar()
            self.motor.liberar.clear()
            tarefas = [asyncio.ensure_future(self.b.enviar_audio(AUDIO_SECRETO)) for _ in range(3)]
            for _ in range(100):
                if len(self.agente._voz) == 3:  # noqa: SLF001
                    break
                await asyncio.sleep(0.02)
            r = await self.b.enviar_audio(AUDIO_SECRETO, esperar_s=2.0)
            self.assertEqual((r["evento"], r["codigo"]), ("error", "STT_INDISPONIVEL"))
            self.motor.liberar.set()
            rs = await asyncio.gather(*tarefas)
            self.assertEqual([x["evento"] for x in rs], ["transcript"] * 3)
            self.assertEqual(len(self.motor.recebidos), 3)

        async def test_stt_cai_e_volta(self):
            await self.iniciar()
            await self.srv.encerrar()
            self.srv = None
            for _ in range(50):
                if not self.agente.stt_ok:
                    break
                await asyncio.sleep(0.05)
            r = await self.b.enviar_audio(AUDIO_SECRETO)
            self.assertEqual((r["evento"], r["codigo"]), ("error", "STT_INDISPONIVEL"))
            await self.subir_stt()
            for _ in range(50):
                if self.agente.stt_ok:
                    break
                await asyncio.sleep(0.05)
            r = await self.b.enviar_audio(AUDIO_SECRETO)
            self.assertEqual(r["evento"], "transcript")

        async def test_log_sem_audio_nem_texto(self):
            await self.iniciar()
            with self.assertLogs(level=logging.DEBUG) as cap:
                logging.getLogger("accessos_agente").info("marcador do teste")
                r = await self.b.enviar_audio(AUDIO_SECRETO)
                self.assertEqual(r["texto"], TEXTO_SECRETO)
                self.motor.erro = "AUDIO_INVALIDO"
                await self.b.enviar_audio(AUDIO_SECRETO)
                await self.b.enviar_audio(payload={"requestId": "v-" + "b" * 32, "mime": "audio/wav",
                                                   "data": AUDIO_SECRETO}, request_id="v-" + "b" * 32)
            _sem_conteudo(self, cap)
            self.assertTrue(any("voz v-" in r.getMessage() and " ok " in r.getMessage() for r in cap.records))

    class TestTimeout(BaseVoz):
        stt_timeout = 0.5

        async def test_timeout(self):
            await self.iniciar()
            self.motor.liberar.clear()
            t0 = time.monotonic()
            r = await self.b.enviar_audio(AUDIO_SECRETO)
            self.assertEqual((r["evento"], r["codigo"]), ("error", "STT_TIMEOUT"))
            self.assertLess(time.monotonic() - t0, 3.0)
            self.motor.liberar.set()
            await asyncio.sleep(0.3)
            self.assertEqual(self.b.voz_descartados, 0)  # nada chegou depois do erro
            self.assertEqual(self.agente._voz, {})  # noqa: SLF001

    class TestDesconexao(BaseVoz):
        async def test_queda_do_backend_descarta_transcricao(self):
            await self.iniciar()
            self.motor.liberar.clear()
            await self.b.enviar_audio(AUDIO_SECRETO, esperar_s=None)
            for _ in range(100):
                if self.motor.recebidos:
                    break
                await asyncio.sleep(0.02)
            await self.b.sio.disconnect(self.b.agente_sid, namespace="/assistant")
            for _ in range(100):
                if not self.agente._voz:  # noqa: SLF001
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(self.agente._voz, {})  # noqa: SLF001
            self.motor.liberar.set()
            await asyncio.sleep(0.3)
            self.assertEqual([e for e in self.b.voz_eventos if e[0] == "transcript"], [])


if __name__ == "__main__":
    unittest.main()
