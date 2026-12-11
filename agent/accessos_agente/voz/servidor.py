"""Servidor de STT do AccessOS Assistant (voz, fase 1): faster-whisper em processo separado.

    python -m accessos_agente.voz.servidor            # serve (venv-voz: faster-whisper, av, numpy)
    python -m accessos_agente.voz.servidor saude      # confere o servidor no ar (só biblioteca padrão)

Escuta SÓ num unix socket (sem porta TCP) em STT_SOCKET (padrão
ASSISTANT_DATA_DIR/run/voz/stt.sock), com permissão 0600 (0660 com
STT_SOCKET_GRUPO, para o grupo do agente) dentro de um diretório 0700/0750 que
precisa ser do próprio usuário. O socket só é criado depois que o modelo carregou
e aqueceu: health respondido = pronto para transcrever. Protocolo em `protocolo.py`.

Modelo (PROTOCOLO_AGENTE.md §11.4): STT_MODELO (padrão large-v3-turbo), STT_DEVICE
(padrão cpu), STT_COMPUTE_TYPE (padrão int8 no CPU, int8_float16 na GPU),
STT_THREADS, language="pt", vad_filter=True, beam_size=1, sem initial_prompt
(nunca dado de tenant no prompt).

Limites: 1 MiB por áudio, 35 s decodificados, STT_MAX_SIMULTANEAS transcrições ao
mesmo tempo (1 ou 2) e STT_FILA esperando; acima disso responde STT_INDISPONIVEL na
hora. Pedido cuja conexão fechou enquanto esperava a vez (prazo do agente, queda do
backend, cancelamento) é descartado sem transcrever e libera a vaga na hora. O áudio só
existe em memória (bytearray e arrays numpy zerados no fim).
Log: tamanhos, MIME, tempos e códigos. Nunca o áudio nem o texto.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import grp
import logging
import os
import signal
import socket
import stat
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from . import (AUDIO_INVALIDO, MAX_AUDIO_BYTES, MAX_CAMINHO_SOCKET, STT_INDISPONIVEL, TAXA_HZ, TRANSCRICAO_VAZIA,
               ErroVoz, caminho_socket_padrao, limpar_texto, normalizar_mime, zerar)
from .protocolo import MAX_CABECALHO_PEDIDO, VERSAO, ErroQuadro, ler_cabecalho, ler_corpo, montar

log = logging.getLogger("accessos_agente.voz")

TIMEOUT_CABECALHO_S = 5.0
TIMEOUT_CORPO_S = 10.0
MAX_CONEXOES = 16


def _int(env: Mapping[str, str], chave: str, padrao: int, minimo: int, maximo: int) -> int:
    bruto = (env.get(chave) or "").strip()
    if not bruto:
        return padrao
    try:
        v = int(bruto)
    except ValueError:
        raise ValueError(f"{chave}={bruto!r} não é inteiro") from None
    if not minimo <= v <= maximo:
        raise ValueError(f"{chave}={v} fora de [{minimo}, {maximo}]")
    return v


@dataclass(frozen=True)
class ConfigSTT:
    socket: str = ""
    socket_grupo: str = ""
    modelo: str = "large-v3-turbo"
    device: str = "cpu"
    compute_type: str = "int8"
    threads: int = 4
    simultaneas: int = 1
    fila: int = 2
    modelos_dir: str = ""        # download_root do faster-whisper; vazio = cache do HF (já em ASSISTANT_DATA_DIR)
    so_local: bool = False       # local_files_only: não baixa nada na subida
    aquecer: bool = True

    @classmethod
    def do_ambiente(cls, env: Optional[Mapping[str, str]] = None) -> "ConfigSTT":
        env = os.environ if env is None else env
        device = (env.get("STT_DEVICE") or "cpu").strip().lower()
        if device not in ("cpu", "cuda"):
            raise ValueError(f"STT_DEVICE={device!r}: use cpu ou cuda")
        compute = (env.get("STT_COMPUTE_TYPE") or ("int8" if device == "cpu" else "int8_float16")).strip()
        caminho = caminho_socket_padrao(env)
        if not caminho:
            raise ValueError("defina STT_SOCKET ou ASSISTANT_DATA_DIR (o socket fica em ASSISTANT_DATA_DIR/run/voz/)")
        if not os.path.isabs(caminho) or len(caminho.encode()) > MAX_CAMINHO_SOCKET:
            raise ValueError(f"STT_SOCKET precisa ser absoluto e ter até {MAX_CAMINHO_SOCKET} bytes")
        return cls(
            socket=caminho,
            socket_grupo=(env.get("STT_SOCKET_GRUPO") or "").strip(),
            modelo=(env.get("STT_MODELO") or cls.modelo).strip(),
            device=device,
            compute_type=compute,
            threads=_int(env, "STT_THREADS", cls.threads, 1, 64),
            simultaneas=_int(env, "STT_MAX_SIMULTANEAS", cls.simultaneas, 1, 2),
            fila=_int(env, "STT_FILA", cls.fila, 0, 8),
            modelos_dir=(env.get("STT_MODELOS_DIR") or "").strip(),
            so_local=(env.get("STT_SO_LOCAL") or "0").strip() == "1",
            aquecer=(env.get("STT_AQUECER") or "1").strip() != "0",
        )


# ---------------------------------------------------------------------------- motor
class MotorWhisper:
    """Decodifica (PyAV) e transcreve (faster-whisper). Síncrono: roda numa thread do executor."""

    def __init__(self, modelo: Any, decodificar: Optional[Callable] = None):
        if decodificar is None:
            from .decodificar import decodificar as decodificar_pyav
            decodificar = decodificar_pyav
        self.modelo = modelo
        self.decodificar = decodificar

    def _transcrever_pcm(self, audio) -> str:
        segmentos, _info = self.modelo.transcribe(
            audio, language="pt", task="transcribe", beam_size=1, vad_filter=True, initial_prompt=None,
            condition_on_previous_text=False, without_timestamps=True)
        return " ".join((s.text or "").strip() for s in segmentos)

    def transcrever(self, dados, mime: str) -> Dict[str, Any]:
        """{'texto', 'duracao_s'} ou ErroVoz. Zera o PCM no fim."""
        audio = self.decodificar(dados, mime)
        try:
            duracao = float(len(audio)) / TAXA_HZ
            texto = limpar_texto(self._transcrever_pcm(audio))
        finally:
            zerar(audio)
        if not texto:
            raise ErroVoz(TRANSCRICAO_VAZIA)
        return {"texto": texto, "duracao_s": duracao}

    def aquecer(self) -> None:
        import numpy as np

        silencio = np.zeros(TAXA_HZ, dtype=np.float32)
        segmentos, _ = self.modelo.transcribe(silencio, language="pt", beam_size=1, vad_filter=False,
                                              without_timestamps=True)
        for _ in segmentos:
            pass


def carregar_modelo(cfg: ConfigSTT):
    from faster_whisper import WhisperModel

    kw: Dict[str, Any] = dict(device=cfg.device, compute_type=cfg.compute_type, cpu_threads=cfg.threads,
                              num_workers=cfg.simultaneas, local_files_only=cfg.so_local)
    if cfg.modelos_dir:
        kw["download_root"] = cfg.modelos_dir
    return WhisperModel(cfg.modelo, **kw)


# ---------------------------------------------------------------------------- socket
def preparar_socket(caminho: str, grupo: str = "", servico: str = "STT") -> socket.socket:
    """Cria o unix socket com permissão restrita. Recusa diretório de outro usuário, com
    escrita para outros ou link simbólico, e um socket que ainda tem servidor atendendo."""
    p = Path(caminho)
    d = p.parent
    gid = grp.getgrnam(grupo).gr_gid if grupo else -1
    modo_dir = 0o750 if grupo else 0o700
    modo_sock = 0o660 if grupo else 0o600
    d.mkdir(mode=modo_dir, parents=True, exist_ok=True)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"{d} não é diretório (link simbólico não é aceito)")
    if st.st_uid != os.geteuid():
        raise RuntimeError(f"{d} não é do usuário atual")
    if grupo:
        os.chown(d, -1, gid)
    os.chmod(d, modo_dir)
    if os.path.lexists(p):
        if not stat.S_ISSOCK(os.lstat(p).st_mode):
            raise RuntimeError(f"{p} existe e não é socket")
        teste = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        teste.settimeout(1.0)
        try:
            teste.connect(str(p))
        except OSError:
            os.unlink(p)  # socket velho de um processo que morreu
        else:
            raise RuntimeError(f"já há um servidor de {servico} em {p}")
        finally:
            teste.close()
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    anterior = os.umask(0o177)
    try:
        s.bind(str(p))
    finally:
        os.umask(anterior)
    if grupo:
        os.chown(p, -1, gid)
    os.chmod(p, modo_sock)
    s.listen(MAX_CONEXOES)
    s.setblocking(False)
    return s


# ---------------------------------------------------------------------------- servidor
class ServidorSTT:
    def __init__(self, cfg: ConfigSTT, motor: Any, info: Optional[Dict[str, Any]] = None):
        self.cfg = cfg
        self.motor = motor
        self.info = info or {"modelo": cfg.modelo, "device": cfg.device, "compute_type": cfg.compute_type}
        self._pool = ThreadPoolExecutor(max_workers=cfg.simultaneas, thread_name_prefix="stt")
        self._sem = asyncio.Semaphore(cfg.simultaneas)
        self.ocupacao = 0          # transcrevendo + esperando
        self.em_andamento = 0
        self.conexoes = 0
        self.atendidos = 0
        self.abandonados = 0       # descartados na fila porque o cliente fechou antes da vez
        self._servidor: Optional[asyncio.AbstractServer] = None
        self._parar = asyncio.Event()

    async def iniciar(self) -> None:
        sock = preparar_socket(self.cfg.socket, self.cfg.socket_grupo)
        self._servidor = await asyncio.start_unix_server(self._atender, sock=sock,
                                                         limit=MAX_CABECALHO_PEDIDO + 64)
        log.info("STT pronto em %s (modelo %s, %s/%s, %d simultânea(s), fila %d)", self.cfg.socket,
                 self.info.get("modelo"), self.info.get("device"), self.info.get("compute_type"),
                 self.cfg.simultaneas, self.cfg.fila)

    def parar(self) -> None:
        self._parar.set()

    async def esperar(self) -> None:
        await self._parar.wait()

    async def encerrar(self) -> None:
        if self._servidor is not None:
            self._servidor.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._servidor.wait_closed(), 2)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.cfg.socket)
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def _responder(self, writer: asyncio.StreamWriter, corpo: Dict[str, Any]) -> None:
        with contextlib.suppress(ConnectionError, OSError):
            writer.write(montar(corpo))
            await writer.drain()

    async def _atender(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.conexoes += 1
        try:
            if self.conexoes > MAX_CONEXOES:
                await self._responder(writer, {"ok": False, "codigo": STT_INDISPONIVEL})
                return
            try:
                cab = await asyncio.wait_for(ler_cabecalho(reader, MAX_CABECALHO_PEDIDO), TIMEOUT_CABECALHO_S)
            except (ErroQuadro, asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
                log.warning("pedido descartado: cabeçalho inválido ou incompleto")
                return
            op = cab.get("op")
            if cab.get("v") != VERSAO or op not in ("saude", "transcrever"):
                await self._responder(writer, {"ok": False, "codigo": "PEDIDO_INVALIDO"})
                return
            if op == "saude":
                await self._responder(writer, {"ok": True, "pronto": True, "versao": VERSAO, **self.info,
                                               "simultaneas": self.cfg.simultaneas, "fila": self.cfg.fila,
                                               "em_andamento": self.em_andamento, "ocupacao": self.ocupacao,
                                               "atendidos": self.atendidos,
                                               "abandonados": self.abandonados})
                return
            await self._transcrever(cab, reader, writer)
        finally:
            self.conexoes -= 1
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def _soltar_se_adquiriu(self, vez: asyncio.Task[bool]) -> None:
        if not vez.cancelled() and vez.exception() is None:
            self._sem.release()

    async def _aguardar_vez(self, reader: asyncio.StreamReader) -> Optional[str]:
        """Espera a vez no semáforo vigiando a conexão do pedido (o corpo já foi lido inteiro).

        None: a vaga foi adquirida e quem chama a libera. Senão, o motivo do descarte, sem vaga:
        "abandonado" (EOF ou erro na conexão: o cliente desistiu enquanto esperava) ou
        "excedente" (bytes além do corpo anunciado, fora do protocolo). O cliente não faz
        half-close: EOF depois do corpo só acontece quando ele fechou a conexão.
        """
        loop = asyncio.get_running_loop()
        vez = loop.create_task(self._sem.acquire())
        vigia = loop.create_task(reader.read(1))
        try:
            await asyncio.wait((vez, vigia), return_when=asyncio.FIRST_COMPLETED)
            vigia.cancel()
            vez.cancel()
            await asyncio.wait((vez, vigia))
        except BaseException:  # servidor encerrando: não perder a vaga se o acquire já tinha passado
            vigia.cancel()
            vez.cancel()
            vez.add_done_callback(self._soltar_se_adquiriu)
            raise
        adquiriu = not vez.cancelled() and vez.exception() is None
        motivo: Optional[str] = None
        if not vigia.cancelled():
            motivo = "excedente" if vigia.exception() is None and vigia.result() else "abandonado"
        elif reader.at_eof() or reader.exception() is not None or not adquiriu:
            motivo = "abandonado"
        if motivo is not None and adquiriu:
            self._sem.release()
        return motivo

    async def _transcrever(self, cab: Dict[str, Any], reader: asyncio.StreamReader,
                           writer: asyncio.StreamWriter) -> None:
        mime = normalizar_mime(cab.get("mime"))
        n = cab.get("bytes")
        if set(cab) != {"v", "op", "mime", "bytes"} or mime is None or not isinstance(n, int) \
                or isinstance(n, bool) or not 0 < n <= MAX_AUDIO_BYTES:
            log.warning("transcrição recusada: %s (cabeçalho: mime ou tamanho)", AUDIO_INVALIDO)
            await self._responder(writer, {"ok": False, "codigo": AUDIO_INVALIDO})
            return
        if self.ocupacao >= self.cfg.simultaneas + self.cfg.fila:
            log.warning("transcrição recusada: %s (fila cheia: %d)", STT_INDISPONIVEL, self.ocupacao)
            await self._responder(writer, {"ok": False, "codigo": STT_INDISPONIVEL})
            return
        self.ocupacao += 1
        corpo: Optional[bytearray] = None
        t0 = time.monotonic()
        try:
            try:
                corpo = await asyncio.wait_for(ler_corpo(reader, n), TIMEOUT_CORPO_S)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
                log.warning("transcrição descartada: corpo incompleto (%d bytes esperados)", n)
                return
            motivo = await self._aguardar_vez(reader)
            if motivo is not None:
                # Cliente foi embora (prazo do agente, queda do backend, cancelamento) antes da vez:
                # não transcreve áudio cuja resposta ninguém vai ler e libera a vaga da fila já.
                self.abandonados += 1
                log.warning("transcrição descartada antes da vez: %s em %.2fs (%d bytes, %s)", motivo,
                            time.monotonic() - t0, n, mime)
                return
            try:
                self.em_andamento += 1
                r = await asyncio.get_running_loop().run_in_executor(self._pool, self.motor.transcrever,
                                                                     corpo, mime)
            finally:
                self.em_andamento -= 1
                self._sem.release()
            self.atendidos += 1
            log.info("transcrição ok em %.2fs (%d bytes, %s, %.1fs de áudio)", time.monotonic() - t0, n, mime,
                     float(r.get("duracao_s") or 0.0))
            await self._responder(writer, {"ok": True, "texto": r["texto"]})
        except ErroVoz as e:
            log.warning("transcrição %s em %.2fs (%d bytes, %s): %s", e.codigo, time.monotonic() - t0, n, mime,
                        e.detalhe or "-")
            await self._responder(writer, {"ok": False, "codigo": e.codigo})
        except Exception as e:  # noqa: BLE001 — nunca derrubar o servidor por um pedido; nunca logar conteúdo
            log.error("transcrição falhou em %.2fs (%d bytes, %s): %s", time.monotonic() - t0, n, mime,
                      type(e).__name__)
            await self._responder(writer, {"ok": False, "codigo": STT_INDISPONIVEL})
        finally:
            zerar(corpo)
            self.ocupacao -= 1


# ---------------------------------------------------------------------------- linha de comando
async def _servir(cfg: ConfigSTT) -> int:
    t0 = time.monotonic()
    log.info("carregando %s (%s, %s, %d thread(s))...", cfg.modelo, cfg.device, cfg.compute_type, cfg.threads)
    loop = asyncio.get_running_loop()
    modelo = await loop.run_in_executor(None, carregar_modelo, cfg)
    motor = MotorWhisper(modelo)
    if cfg.aquecer:
        await loop.run_in_executor(None, motor.aquecer)
    log.info("modelo carregado em %.1fs", time.monotonic() - t0)
    srv = ServidorSTT(cfg, motor)
    await srv.iniciar()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, srv.parar)
    try:
        await srv.esperar()
    finally:
        await srv.encerrar()
        log.info("STT encerrado")
    return 0


async def _saude(caminho: str) -> int:
    import json

    from .cliente import ClienteSTT

    r = await ClienteSTT(caminho).saude()
    print(json.dumps(r if r else {"ok": False, "socket": caminho}, ensure_ascii=False))
    return 0 if r else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m accessos_agente.voz.servidor", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", choices=("servir", "saude"), default="servir")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stdout)
    # faster-whisper loga duração e trechos removidos pelo VAD em INFO; nada de conteúdo, mas fica em WARNING.
    for ruidoso in ("faster_whisper", "ctranslate2", "huggingface_hub", "httpx"):
        logging.getLogger(ruidoso).setLevel(logging.WARNING)
    if a.cmd == "saude":
        caminho = caminho_socket_padrao()
        if not caminho:
            print("[FALHA] defina STT_SOCKET ou ASSISTANT_DATA_DIR", file=sys.stderr)
            return 2
        return asyncio.run(_saude(caminho))
    try:
        cfg = ConfigSTT.do_ambiente()
    except (ValueError, KeyError) as e:
        print(f"[FALHA] configuração do STT: {e}", file=sys.stderr)
        return 2
    try:
        return asyncio.run(_servir(cfg))
    except (RuntimeError, KeyError, OSError) as e:
        print(f"[FALHA] {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
