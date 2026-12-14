"""Motores de TTS do servidor de fala (docs/PROTOCOLO_AGENTE.md §12.7, PLANO_VOZ_FASE3.md §3.5).

Interface comum, síncrona (roda numa thread do servidor):

    motor.nome       "qwen", "kokoro_gpu", "kokoro", "pocket", "piper" ou "falso" (^[a-z0-9_]{1,32}$, só para log e status)
    motor.taxa_hz    taxa do PCM gerado (uma de TAXAS_FALA)
    motor.device     "cuda" ou "cpu"
    motor.gerar(segmentos, parar) -> iterador de bytes PCM s16le mono, pedaço a pedaço do motor
    motor.aquecer()  sintetiza a frase fixa de aquecimento (no Qwen também captura os grafos CUDA)

O servidor confere `parar` (threading.Event) a cada pedaço e fecha o gerador quando a outra ponta
desistiu; os adaptadores também conferem entre segmentos. Cada adaptador importa a sua biblioteca
só em `carregar()`, então este pacote importa sem torch nem numpy. Nenhum adaptador loga texto
nem áudio; exceções de biblioteca sobem para o servidor, que loga só o tipo.
"""

from __future__ import annotations

import inspect
import threading
from typing import Any, Callable, Iterator, Sequence

from .. import TAXAS_FALA

FRASE_AQUECIMENTO = "Olá! O assistente do AccessOS está pronto para falar."
MOTORES = ("qwen", "kokoro_gpu", "kokoro", "pocket", "piper", "falso")


class ErroMotor(Exception):
    """Falha de configuração ou de carga do motor. A mensagem nunca traz texto falado."""


class Motor:
    nome = "base"
    device = "cpu"

    def __init__(self) -> None:
        self.taxa_hz = 24000

    def carregar(self) -> None:  # pragma: no cover - sobrescrito
        pass

    def gerar(self, segmentos: Sequence[str], parar: threading.Event) -> Iterator[bytes]:  # pragma: no cover
        raise NotImplementedError

    def aquecer(self) -> None:
        parar = threading.Event()
        g = self.gerar([FRASE_AQUECIMENTO], parar)
        try:
            for pcm in g:
                zerar_local(pcm)
        finally:
            g.close()

    def conferir_taxa(self) -> None:
        if self.taxa_hz not in TAXAS_FALA:
            raise ErroMotor(f"motor {self.nome} gera {self.taxa_hz} Hz, fora de {TAXAS_FALA}")


def zerar_local(buf: Any) -> None:
    from .. import zerar
    if isinstance(buf, (bytearray, memoryview)):
        zerar(buf)


def para_pcm16(audio: Any) -> bytes:
    """float [-1, 1] ou int16 (lista, numpy, tensor torch ou bytes) -> PCM s16le mono."""
    if isinstance(audio, (bytes, bytearray, memoryview)):
        return bytes(audio)
    if hasattr(audio, "detach"):
        audio = audio.detach().to("cpu").float().numpy()
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - todo venv de motor tem numpy
        import array
        return array.array("h", (int(max(-1.0, min(1.0, float(x))) * 32767) for x in audio)).tobytes()
    a = np.asarray(audio)
    if a.dtype == np.int16:
        return a.reshape(-1).astype("<i2").tobytes()
    a = a.astype("float32").reshape(-1)
    return (np.clip(a, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def _parece_audio(x: Any) -> bool:
    return hasattr(x, "shape") or isinstance(x, (list, bytes, bytearray)) or hasattr(x, "detach")


def audio_e_taxa(item: Any, padrao: int) -> tuple:
    """(áudio, taxa) de uma tupla, dict, objeto com .audio/.sample_rate ou array solto (as APIs variam)."""
    if isinstance(item, dict):
        audio = next((item[k] for k in ("audio", "wav", "waveform", "pcm") if k in item), None)
        taxa = next((item[k] for k in ("sample_rate", "sr", "taxa") if k in item), padrao)
        return audio, int(taxa) if taxa else padrao
    if hasattr(item, "audio") and not hasattr(item, "shape"):
        return item.audio, int(getattr(item, "sample_rate", None) or padrao)
    if isinstance(item, (tuple, list)) and item and not isinstance(item[0], (int, float)):
        audio = next((x for x in item if _parece_audio(x)), None)
        taxa = next((x for x in item if isinstance(x, int) and not isinstance(x, bool) and 8000 <= x <= 96000), padrao)
        if isinstance(audio, (list, tuple)) and audio and _parece_audio(audio[0]):
            audio = audio[0]
        return audio, taxa
    return item, padrao


def kwargs_aceitos(fn: Callable, **kw: Any) -> dict:
    """Filtra kw pelos parâmetros de fn (todos, se fn aceita **kwargs). As APIs mudam entre versões."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return kw
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return kw
    return {k: v for k, v in kw.items() if k in sig.parameters}


def silenciar_bibliotecas() -> None:
    """Loggers de biblioteca em ERROR (podem citar argumentos) e barras de progresso desligadas."""
    import logging
    import os

    for chave, valor in (("TQDM_DISABLE", "1"), ("HF_HUB_DISABLE_PROGRESS_BARS", "1"),
                         ("HF_HUB_DISABLE_TELEMETRY", "1"), ("TOKENIZERS_PARALLELISM", "false")):
        os.environ.setdefault(chave, valor)
    for nome in ("transformers", "huggingface_hub", "faster_qwen3_tts", "qwen_tts", "pocket_tts", "piper", "kokoro", "misaki",
                 "phonemizer", "torch", "urllib3", "httpx", "numba"):
        logging.getLogger(nome).setLevel(logging.ERROR)


def criar_motor(cfg: Any) -> Motor:
    """Instancia (sem carregar) o motor de cfg.motor."""
    if cfg.motor == "qwen":
        from .qwen import MotorQwen
        return MotorQwen(cfg)
    if cfg.motor == "kokoro_gpu":
        from .kokoro import MotorKokoroGPU
        return MotorKokoroGPU(cfg)
    if cfg.motor == "kokoro":
        from .kokoro import MotorKokoro
        return MotorKokoro(cfg)
    if cfg.motor == "pocket":
        from .pocket import MotorPocket
        return MotorPocket(cfg)
    if cfg.motor == "piper":
        from .piper import MotorPiper
        return MotorPiper(cfg)
    if cfg.motor == "falso":
        from .falso import MotorFalso
        return MotorFalso()
    raise ErroMotor(f"motor desconhecido: {cfg.motor!r} (use {', '.join(MOTORES)})")
