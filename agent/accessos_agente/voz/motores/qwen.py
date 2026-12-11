"""Qwen3-TTS 0.6B Base via faster-qwen3-tts (GPU, streaming com grafos CUDA), clonando a voz da marca.

Configuração (ConfigFala): FALA_QWEN_MODELO (pasta local dos pesos; HF_HUB_OFFLINE=1),
FALA_REF_AUDIO / FALA_REF_TEXTO (voz de referência e a transcrição exata dela, lidas UMA vez na
carga), FALA_FRACAO_VRAM (torch.cuda.set_per_process_memory_fraction, padrão 0,30) e
FALA_QWEN_CHUNK (passos de 12 Hz por pedaço do streaming, padrão 8). O idioma é sempre
"Portuguese": sem ele o sotaque deriva (PLANO §8).

A GPU já vem escolhida por deploy/nativo/subir_fala.sh (CUDA_VISIBLE_DEVICES=<UUID>, nunca índice,
nunca a GPU 0); aqui só se confere que o processo enxerga exatamente uma GPU e que o valor é um
UUID. As assinaturas da biblioteca variam entre versões: os kwargs passam por `kwargs_aceitos`
(confira com `deploy/nativo/amostras_fala.py checar` no venv-fala-qwen).
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import ErroMotor, Motor, audio_e_taxa, kwargs_aceitos, para_pcm16

_FORMATO_UUID = re.compile(r"GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class MotorQwen(Motor):
    nome = "qwen"
    device = "cuda"

    def __init__(self, cfg: Any):
        super().__init__()
        self.cfg = cfg
        self.modelo = None
        self._stream = None
        self._kw_voz: dict = {}

    def carregar(self) -> None:
        cfg = self.cfg
        visiveis = (os.environ.get("CUDA_VISIBLE_DEVICES") or "").strip()
        if not _FORMATO_UUID.fullmatch(visiveis):
            raise ErroMotor("CUDA_VISIBLE_DEVICES precisa ser UM UUID de GPU (subir_fala.sh); nunca vazio nem índice")
        if not cfg.qwen_modelo or not Path(cfg.qwen_modelo).is_dir():
            raise ErroMotor("FALA_QWEN_MODELO precisa apontar para a pasta local dos pesos")
        ref_audio, ref_texto = _referencia(cfg)
        import torch

        if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
            raise ErroMotor("o torch precisa enxergar exatamente uma GPU (a de CUDA_VISIBLE_DEVICES)")
        torch.cuda.set_per_process_memory_fraction(cfg.fracao_vram, 0)
        from faster_qwen3_tts import FasterQwen3TTS

        self.modelo = FasterQwen3TTS.from_pretrained(
            cfg.qwen_modelo, **kwargs_aceitos(FasterQwen3TTS.from_pretrained, device="cuda"))
        self._stream = getattr(self.modelo, "generate_voice_clone_streaming", None)
        if self._stream is None:
            raise ErroMotor("faster_qwen3_tts sem generate_voice_clone_streaming nesta versão")
        self.taxa_hz = int(getattr(self.modelo, "sample_rate", 24000) or 24000)
        self.conferir_taxa()
        # Voz de referência preparada uma vez: o prompt pronto quando a biblioteca oferece, senão o
        # áudio já em memória (e o texto exato), reaproveitados em toda síntese.
        criar = getattr(self.modelo, "create_voice_clone_prompt", None)
        if criar is not None and "voice_clone_prompt" in kwargs_aceitos(self._stream, voice_clone_prompt=1):
            prompt = criar(**kwargs_aceitos(criar, ref_audio=ref_audio, ref_text=ref_texto))
            self._kw_voz = {"voice_clone_prompt": prompt}
        else:
            self._kw_voz = {"ref_audio": ref_audio, "ref_text": ref_texto}

    def gerar(self, segmentos: Sequence[str], parar: threading.Event) -> Iterator[bytes]:
        import torch

        with torch.inference_mode():
            for seg in segmentos:
                if parar.is_set():
                    return
                kw = dict(text=seg, language="Portuguese", chunk_size=self.cfg.qwen_chunk, **self._kw_voz)
                it = self._stream(**kwargs_aceitos(self._stream, **kw))
                try:
                    for item in it:
                        audio, taxa = audio_e_taxa(item, self.taxa_hz)
                        if audio is None:
                            continue
                        if int(taxa) != self.taxa_hz:
                            raise ErroMotor("taxa do pedaço diferente da anunciada")
                        yield para_pcm16(audio)
                        if parar.is_set():
                            return
                finally:
                    fechar = getattr(it, "close", None)
                    if fechar is not None:
                        fechar()


def _referencia(cfg: Any) -> tuple:
    """(áudio, texto) da voz de referência. Áudio em memória (numpy, taxa) quando há soundfile."""
    if not cfg.ref_audio or not Path(cfg.ref_audio).is_file():
        raise ErroMotor("FALA_REF_AUDIO precisa apontar para o WAV da voz de referência")
    if not cfg.ref_texto or not Path(cfg.ref_texto).is_file():
        raise ErroMotor("FALA_REF_TEXTO precisa apontar para a transcrição exata da referência")
    texto = Path(cfg.ref_texto).read_text(encoding="utf-8").strip()
    if not texto:
        raise ErroMotor("FALA_REF_TEXTO está vazio")
    try:
        import soundfile

        dados, taxa = soundfile.read(cfg.ref_audio, dtype="float32", always_2d=False)
        if getattr(dados, "ndim", 1) > 1:
            dados = dados.mean(axis=1)
        return (dados, int(taxa)), texto
    except ImportError:
        return str(cfg.ref_audio), texto
