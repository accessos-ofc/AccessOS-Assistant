"""Piper pt_BR (CPU): só linha de base e último recurso de teste, nunca no caminho de produção.

O runtime do Piper é GPL-3: roda só como processo separado (este servidor) e fica fora de pacotes
entregues a clientes (PLANO §8). Configuração: FALA_PIPER_MODELO (o .onnx da voz, com o .onnx.json
ao lado). Sem clonagem de voz: a voz é a do modelo.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import ErroMotor, Motor, para_pcm16


class MotorPiper(Motor):
    nome = "piper"
    device = "cpu"

    def __init__(self, cfg: Any):
        super().__init__()
        self.cfg = cfg
        self.voz = None

    def carregar(self) -> None:
        if (os.environ.get("CUDA_VISIBLE_DEVICES") or "").strip():
            raise ErroMotor("o motor piper roda só no CPU: CUDA_VISIBLE_DEVICES precisa estar vazio")
        if not self.cfg.piper_modelo or not Path(self.cfg.piper_modelo).is_file():
            raise ErroMotor("FALA_PIPER_MODELO precisa apontar para o .onnx da voz")
        from piper import PiperVoice

        self.voz = PiperVoice.load(str(self.cfg.piper_modelo))
        self.taxa_hz = int(getattr(getattr(self.voz, "config", None), "sample_rate", 22050) or 22050)
        self.conferir_taxa()

    def gerar(self, segmentos: Sequence[str], parar: threading.Event) -> Iterator[bytes]:
        raw = getattr(self.voz, "synthesize_stream_raw", None)
        for seg in segmentos:
            if parar.is_set():
                return
            if raw is not None:  # API antiga: bytes int16 por frase
                for pedaco in raw(seg):
                    yield bytes(pedaco)
                    if parar.is_set():
                        return
                continue
            for pedaco in self.voz.synthesize(seg):  # API nova: AudioChunk por frase
                if int(getattr(pedaco, "sample_rate", self.taxa_hz)) != self.taxa_hz:
                    raise ErroMotor("taxa do pedaço diferente da anunciada")
                dados = getattr(pedaco, "audio_int16_bytes", None)
                yield dados if dados is not None else para_pcm16(getattr(pedaco, "audio_float_array"))
                if parar.is_set():
                    return
