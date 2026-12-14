"""Servidor de fala do AccessOS Assistant (voz, fase 3): TTS neural pt-BR em processo separado.

    python -m accessos_agente.voz.servidor_fala servir --papel principal   # FALA_MOTOR_PRINCIPAL (qwen)
    python -m accessos_agente.voz.servidor_fala servir --papel reserva     # FALA_MOTOR_RESERVA (pocket)
    python -m accessos_agente.voz.servidor_fala saude --papel principal    # confere o servidor (só stdlib)

Escuta SÓ num unix socket (nenhuma porta TCP): FALA_SOCKET (principal, padrão
ASSISTANT_DATA_DIR/run/voz/fala.sock) ou FALA_SOCKET_RESERVA (padrão .../fala-reserva.sock),
permissão 0600 (0660 com FALA_SOCKET_GRUPO, o grupo do agente) num diretório 0700/0750 do
próprio usuário. O socket só aparece depois que o modelo carregou e aqueceu (a frase fixa de
aquecimento também captura os grafos CUDA): `saude` respondido = `aquecido: true`.

Protocolo (docs/PROTOCOLO_AGENTE.md §12.7, enquadramento em `protocolo.py`), uma conexão por pedido:
- `saude` -> {ok, aquecido, motor, taxa_hz, device, versao, simultaneas, em_andamento, atendidos, abandonados};
- `sintetizar` com exatamente {v, op, segmentos (1..16 strings de 1..400 caracteres não brancos),
  idioma: "pt-BR"} -> cabeçalho {ok, codec, taxa_hz}, quadros {"pcm":N} + N octetos (par, 2..32768),
  {"fim":true, "amostras":M}; ou {"ok":false, "codigo"} no lugar de qualquer quadro.
  Códigos: PEDIDO_INVALIDO, TTS_OCUPADO (já há FALA_SERVIDOR_SIMULTANEAS sínteses; sem fila: a fila
  é do agente), TTS_INDISPONIVEL (falha do motor) e TEXTO_VAZIO (nenhuma amostra gerada).

Cancelamento: o cliente fecha a conexão quando desiste. A geração roda numa thread com um
threading.Event; a cada pedaço do motor o servidor confere se a outra ponta fechou (EOF ou
writer.is_closing()) e aborta no meio da frase, liberando a GPU em cerca de um pedaço. A vaga só
volta quando a thread terminou. Teto de áudio por pedido: 40 s (o agente corta em 35 s).

Privacidade: texto e áudio só em memória; o log tem só contagens (segmentos, caracteres, bytes),
taxa, tempos, nome do motor e códigos. Exceções de biblioteca saem só com o tipo (nada de
log.exception); os loggers de transformers, huggingface_hub e do pacote do motor ficam em ERROR,
e TQDM_DISABLE=1.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

from . import (CODEC_FALA, MAX_CAMINHO_SOCKET, PAPEIS_FALA, TEXTO_VAZIO, TTS_INDISPONIVEL, TTS_OCUPADO,
               caminho_socket_fala_padrao)
from .motores import MOTORES, ErroMotor, Motor, criar_motor, silenciar_bibliotecas
from .protocolo import MAX_CABECALHO_FALA, MAX_PCM, VERSAO, ErroQuadro, ler_cabecalho, montar, montar_pcm
from .servidor import preparar_socket

log = logging.getLogger("accessos_agente.voz.fala")

TIMEOUT_CABECALHO_S = 5.0
MAX_CONEXOES = 16
MAX_SEGMENTOS = 16
MAX_SEGMENTO_CHARS = 400
MAX_AUDIO_S = 40.0
PEDIDO_INVALIDO = "PEDIDO_INVALIDO"
MOTORES_PADRAO = {"principal": "qwen", "reserva": "pocket"}
_RE_IDIOMA_POCKET = re.compile(r"[a-z0-9_]{1,32}")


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


def _float(env: Mapping[str, str], chave: str, padrao: float, minimo: float, maximo: float) -> float:
    bruto = (env.get(chave) or "").strip()
    if not bruto:
        return padrao
    try:
        v = float(bruto)
    except ValueError:
        raise ValueError(f"{chave}={bruto!r} não é número") from None
    if not minimo <= v <= maximo:
        raise ValueError(f"{chave}={v} fora de [{minimo}, {maximo}]")
    return v


@dataclass(frozen=True)
class ConfigFala:
    papel: str = "principal"
    socket: str = ""
    socket_grupo: str = ""
    motor: str = "qwen"
    simultaneas: int = 1            # sínteses ao mesmo tempo neste servidor (sem fila)
    threads: int = 4
    fracao_vram: float = 0.30       # só no motor de GPU
    ref_audio: str = ""
    ref_texto: str = ""
    qwen_modelo: str = ""
    qwen_chunk: int = 8
    pocket_idioma: str = "portuguese"
    piper_modelo: str = ""
    kokoro_modelo: str = ""
    kokoro_voz: str = "pf_dora"
    kokoro_velocidade: float = 1.0
    aquecer: bool = True
    max_audio_s: float = MAX_AUDIO_S

    @classmethod
    def do_ambiente(cls, env: Optional[Mapping[str, str]] = None, papel: str = "principal",
                    motor: Optional[str] = None) -> "ConfigFala":
        env = os.environ if env is None else env
        if papel not in PAPEIS_FALA:
            raise ValueError(f"papel {papel!r}: use principal ou reserva")
        sufixo = papel.upper()
        motor = (motor or env.get(f"FALA_MOTOR_{sufixo}") or MOTORES_PADRAO[papel]).strip().lower()
        if motor not in MOTORES:
            raise ValueError(f"FALA_MOTOR_{sufixo}={motor!r}: use {', '.join(MOTORES)}")
        caminho = caminho_socket_fala_padrao(env, papel)
        if not caminho:
            raise ValueError("defina FALA_SOCKET/FALA_SOCKET_RESERVA ou ASSISTANT_DATA_DIR "
                             "(os sockets ficam em ASSISTANT_DATA_DIR/run/voz/)")
        if not os.path.isabs(caminho) or len(caminho.encode()) > MAX_CAMINHO_SOCKET:
            raise ValueError(f"o socket da fala precisa ser absoluto e ter até {MAX_CAMINHO_SOCKET} bytes")
        simultaneas = _int(env, "FALA_SERVIDOR_SIMULTANEAS", cls.simultaneas, 1, 2)
        if motor in ("qwen", "pocket", "kokoro", "kokoro_gpu") and simultaneas != 1:
            # Uma instância do modelo não aceita duas gerações ao mesmo tempo: no qwen, os grafos
            # CUDA capturados no aquecimento usam buffers estáticos; na pocket-tts, o streaming
            # não é thread-safe (documentado). Mais vazão = outro processo, não outra thread.
            raise ValueError(f"FALA_SERVIDOR_SIMULTANEAS precisa ser 1 no motor {motor} "
                             "(o modelo não aceita duas gerações ao mesmo tempo)")
        idioma = (env.get("FALA_POCKET_IDIOMA") or cls.pocket_idioma).strip()
        if not _RE_IDIOMA_POCKET.fullmatch(idioma):
            raise ValueError("FALA_POCKET_IDIOMA inválido")
        return cls(
            papel=papel,
            socket=caminho,
            socket_grupo=(env.get("FALA_SOCKET_GRUPO") or "").strip(),
            motor=motor,
            simultaneas=simultaneas,
            threads=_int(env, f"FALA_THREADS_{sufixo}", cls.threads, 1, 64),
            fracao_vram=_float(env, "FALA_FRACAO_VRAM", cls.fracao_vram, 0.05, 0.9),
            ref_audio=(env.get("FALA_REF_AUDIO") or "").strip(),
            ref_texto=(env.get("FALA_REF_TEXTO") or "").strip(),
            qwen_modelo=(env.get("FALA_QWEN_MODELO") or "").strip(),
            qwen_chunk=_int(env, "FALA_QWEN_CHUNK", cls.qwen_chunk, 1, 64),
            pocket_idioma=idioma,
            piper_modelo=(env.get("FALA_PIPER_MODELO") or "").strip(),
            kokoro_modelo=(env.get("FALA_KOKORO_MODELO") or "").strip(),
            kokoro_voz=(env.get("FALA_KOKORO_VOZ") or cls.kokoro_voz).strip(),
            kokoro_velocidade=_float(env, "FALA_KOKORO_VELOCIDADE", cls.kokoro_velocidade, 0.5, 2.0),
            aquecer=(env.get("FALA_AQUECER") or "1").strip() != "0",
        )


def validar_pedido(cab: Dict[str, Any]) -> Optional[List[str]]:
    """Os segmentos de um pedido `sintetizar` dentro do contrato (§12.7); senão None."""
    if set(cab) != {"v", "op", "segmentos", "idioma"} or cab.get("idioma") != "pt-BR":
        return None
    segs = cab.get("segmentos")
    if not isinstance(segs, list) or not 1 <= len(segs) <= MAX_SEGMENTOS:
        return None
    for s in segs:
        if not isinstance(s, str) or not 1 <= len(s) <= MAX_SEGMENTO_CHARS or not s.strip():
            return None
    return list(segs)


class ServidorFala:
    def __init__(self, cfg: ConfigFala, motor: Motor, aquecido: bool = True):
        self.cfg = cfg
        self.motor = motor
        self.aquecido = aquecido
        self._pool = ThreadPoolExecutor(max_workers=cfg.simultaneas, thread_name_prefix="fala")
        self.em_andamento = 0
        self.conexoes = 0
        self.atendidos = 0
        self.abandonados = 0      # o cliente fechou antes do fim (cancelamento, prazo, corte em 35 s)
        self.falhas = 0
        self._servidor: Optional[asyncio.AbstractServer] = None
        self._parar = asyncio.Event()

    async def iniciar(self) -> None:
        sock = preparar_socket(self.cfg.socket, self.cfg.socket_grupo, servico="fala")
        self._servidor = await asyncio.start_unix_server(self._atender, sock=sock, limit=MAX_CABECALHO_FALA + 64)
        log.info("fala (%s) pronta em %s: motor %s, %s, %d Hz, %d simultânea(s)", self.cfg.papel, self.cfg.socket,
                 self.motor.nome, self.motor.device, self.motor.taxa_hz, self.cfg.simultaneas)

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

    def info_saude(self) -> Dict[str, Any]:
        return {"ok": True, "aquecido": self.aquecido, "motor": self.motor.nome, "taxa_hz": self.motor.taxa_hz,
                "device": self.motor.device, "versao": VERSAO, "simultaneas": self.cfg.simultaneas,
                "em_andamento": self.em_andamento, "atendidos": self.atendidos, "abandonados": self.abandonados}

    async def _responder(self, writer: asyncio.StreamWriter, corpo: Dict[str, Any]) -> None:
        with contextlib.suppress(ConnectionError, OSError):
            writer.write(montar(corpo))
            await writer.drain()

    async def _atender(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.conexoes += 1
        try:
            if self.conexoes > MAX_CONEXOES:
                await self._responder(writer, {"ok": False, "codigo": TTS_OCUPADO})
                return
            try:
                cab = await asyncio.wait_for(ler_cabecalho(reader, MAX_CABECALHO_FALA), TIMEOUT_CABECALHO_S)
            except (ErroQuadro, asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
                log.warning("pedido descartado: cabeçalho inválido ou incompleto")
                return
            op = cab.get("op")
            if cab.get("v") != VERSAO or op not in ("saude", "sintetizar"):
                await self._responder(writer, {"ok": False, "codigo": PEDIDO_INVALIDO})
                return
            if op == "saude":
                if set(cab) != {"v", "op"}:
                    await self._responder(writer, {"ok": False, "codigo": PEDIDO_INVALIDO})
                    return
                await self._responder(writer, self.info_saude())
                return
            segmentos = validar_pedido(cab)
            cab = None
            if segmentos is None:
                log.warning("síntese recusada: %s (pedido fora do contrato)", PEDIDO_INVALIDO)
                await self._responder(writer, {"ok": False, "codigo": PEDIDO_INVALIDO})
                return
            if not self.aquecido:
                await self._responder(writer, {"ok": False, "codigo": TTS_INDISPONIVEL})
                return
            if self.em_andamento >= self.cfg.simultaneas:
                log.warning("síntese recusada: %s (%d em andamento)", TTS_OCUPADO, self.em_andamento)
                await self._responder(writer, {"ok": False, "codigo": TTS_OCUPADO})
                return
            await self._sintetizar(segmentos, reader, writer)
        finally:
            self.conexoes -= 1
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _sintetizar(self, segmentos: List[str], reader: asyncio.StreamReader,
                          writer: asyncio.StreamWriter) -> None:
        self.em_andamento += 1
        loop = asyncio.get_running_loop()
        parar = threading.Event()
        fila: asyncio.Queue = asyncio.Queue()
        taxa = self.motor.taxa_hz
        teto = int(self.cfg.max_audio_s * taxa) * 2
        n_segs, n_chars = len(segmentos), sum(len(s) for s in segmentos)
        t0 = time.monotonic()

        def entregar(item: tuple) -> None:
            with contextlib.suppress(RuntimeError):  # laço já fechado (servidor encerrando)
                loop.call_soon_threadsafe(fila.put_nowait, item)

        def produzir() -> None:
            total = 0
            g = None
            try:
                g = self.motor.gerar(segmentos, parar)
                for pcm in g:
                    if parar.is_set():
                        break
                    if not pcm:
                        continue
                    pcm = bytes(pcm)
                    if total + len(pcm) > teto:
                        pcm = pcm[:teto - total]
                    total += len(pcm)
                    entregar(("pcm", pcm))
                    if total >= teto:
                        break
            except BaseException as e:  # noqa: BLE001 — falha do motor vira código; só o tipo vai ao log
                entregar(("erro", type(e).__name__))
                return
            finally:
                if g is not None:
                    with contextlib.suppress(BaseException):
                        g.close()
            entregar(("fim", None))

        futuro = None
        vigia = loop.create_task(reader.read(1))  # o cliente não manda mais nada: EOF = desistiu
        resto = bytearray()
        enviados = 0
        primeiro_ms: Optional[int] = None
        desfecho = "erro"
        try:
            writer.write(montar({"ok": True, "codec": CODEC_FALA, "taxa_hz": taxa}))
            await writer.drain()
            futuro = loop.run_in_executor(self._pool, produzir)
            while True:
                pegar = loop.create_task(fila.get())
                feitos, _ = await asyncio.wait({pegar, vigia}, return_when=asyncio.FIRST_COMPLETED)
                if pegar not in feitos:
                    pegar.cancel()
                    desfecho = "abandonado"
                    break
                tipo, dados = pegar.result()
                if tipo == "erro":
                    log.error("síntese falhou em %.2fs (%d segmento(s), %d caracteres, %d bytes): %s",
                              time.monotonic() - t0, n_segs, n_chars, enviados, dados)
                    await self._responder(writer, {"ok": False, "codigo": TTS_INDISPONIVEL})
                    break
                if tipo == "fim":
                    if len(resto) >= 2:
                        enviados += await self._enviar_pcm(writer, resto, len(resto) - len(resto) % 2)
                    resto.clear()
                    if enviados == 0:
                        log.warning("síntese sem amostras: %s (%d segmento(s), %d caracteres)", TEXTO_VAZIO,
                                    n_segs, n_chars)
                        await self._responder(writer, {"ok": False, "codigo": TEXTO_VAZIO})
                        desfecho = "vazio"
                        break
                    writer.write(montar({"fim": True, "amostras": enviados // 2}))
                    await writer.drain()
                    desfecho = "ok"
                    break
                resto += dados
                pronto = len(resto) - len(resto) % 2
                if pronto >= 2:
                    if primeiro_ms is None:
                        primeiro_ms = int((time.monotonic() - t0) * 1000)
                    enviados += await self._enviar_pcm(writer, resto, pronto)
                if writer.is_closing():
                    desfecho = "abandonado"
                    break
        except (ConnectionError, OSError):
            desfecho = "abandonado"
        finally:
            parar.set()
            vigia.cancel()
            resto[:] = bytes(len(resto))
            if futuro is not None:
                with contextlib.suppress(BaseException):
                    await futuro
            self.em_andamento -= 1
        dt = time.monotonic() - t0
        if desfecho == "ok":
            self.atendidos += 1
            log.info("síntese ok em %.2fs: %d segmento(s), %d caracteres, %d bytes (%.1fs de áudio a %d Hz), "
                     "1º pcm em %s ms, motor %s", dt, n_segs, n_chars, enviados, enviados / 2 / taxa, taxa,
                     primeiro_ms if primeiro_ms is not None else "-", self.motor.nome)
        elif desfecho == "abandonado":
            self.abandonados += 1
            log.info("síntese interrompida pelo cliente em %.2fs (%d bytes enviados)", dt, enviados)
        else:
            self.falhas += 1

    async def _enviar_pcm(self, writer: asyncio.StreamWriter, buf: bytearray, n: int) -> int:
        """Manda os n primeiros bytes de buf (par) em quadros de até MAX_PCM e os zera e remove de buf."""
        pos = 0
        while pos < n:
            k = min(MAX_PCM, n - pos)
            writer.write(montar_pcm(k))
            writer.write(bytes(buf[pos:pos + k]))
            pos += k
        await writer.drain()
        buf[:n] = bytes(n)
        del buf[:n]
        return n


# ---------------------------------------------------------------------------- linha de comando
def _configurar_log() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stdout)
    silenciar_bibliotecas()


async def _servir(cfg: ConfigFala) -> int:
    t0 = time.monotonic()
    log.info("carregando o motor %s (%s, %d thread(s))...", cfg.motor, cfg.papel, cfg.threads)
    motor = criar_motor(cfg)
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, motor.carregar)
    if cfg.aquecer:
        t1 = time.monotonic()
        await loop.run_in_executor(None, motor.aquecer)
        log.info("aquecimento em %.1fs", time.monotonic() - t1)
    log.info("motor %s carregado em %.1fs (%s, %d Hz)", motor.nome, time.monotonic() - t0, motor.device,
             motor.taxa_hz)
    srv = ServidorFala(cfg, motor, aquecido=True)
    try:
        await srv.iniciar()
    except (RuntimeError, OSError) as e:  # socket em uso, diretório de outro usuário: só caminhos na mensagem
        raise ErroMotor(f"socket {cfg.socket}: {e}") from None
    import signal

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, srv.parar)
    try:
        await srv.esperar()
    finally:
        await srv.encerrar()
        log.info("fala (%s) encerrada", cfg.papel)
    return 0


async def _saude(caminho: str, papel: str) -> int:
    import json

    from .cliente_fala import ClienteFala

    r = await ClienteFala(caminho, papel).saude()
    print(json.dumps(r if r else {"ok": False, "papel": papel, "socket": caminho}, ensure_ascii=False))
    return 0 if r else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m accessos_agente.voz.servidor_fala", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", choices=("servir", "saude"), default="servir")
    ap.add_argument("--papel", choices=PAPEIS_FALA, default="principal")
    ap.add_argument("--motor", choices=MOTORES, default=None, help="sobrepõe FALA_MOTOR_PRINCIPAL/_RESERVA")
    a = ap.parse_args(argv)
    os.environ.setdefault("TQDM_DISABLE", "1")
    _configurar_log()
    if a.cmd == "saude":
        caminho = caminho_socket_fala_padrao(papel=a.papel)
        if not caminho:
            print("[FALHA] defina FALA_SOCKET/FALA_SOCKET_RESERVA ou ASSISTANT_DATA_DIR", file=sys.stderr)
            return 2
        return asyncio.run(_saude(caminho, a.papel))
    try:
        cfg = ConfigFala.do_ambiente(papel=a.papel, motor=a.motor)
    except (ValueError, KeyError) as e:
        print(f"[FALHA] configuração da fala: {e}", file=sys.stderr)
        return 2
    try:
        return asyncio.run(_servir(cfg))
    except (ErroMotor, RuntimeError, KeyError, ValueError) as e:
        # Mensagens próprias (sem texto falado); de biblioteca, só o tipo.
        proprio = isinstance(e, ErroMotor) or type(e).__module__.startswith("accessos_agente")
        print(f"[FALHA] {type(e).__name__}" + (f": {e}" if proprio else ""), file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 — import/CUDA/pesos: só o tipo
        print(f"[FALHA] {type(e).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
