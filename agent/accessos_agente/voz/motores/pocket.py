"""Kyutai Pocket TTS (CPU, streaming), com a mesma voz de referência do motor principal.

Configuração (ConfigFala): FALA_POCKET_IDIOMA (padrão "portuguese"; "portuguese_24l" é o modelo
maior, medir o RTF antes), FALA_REF_AUDIO (lida uma vez: o estado da voz é montado na carga) e
FALA_THREADS (threads do torch; o subir_fala.sh fixa as CPUs). Nunca o preset "rafael" (licença
não documentada). Os pesos são CC-BY-4.0: atribuição na documentação.

O processo roda sem GPU (CUDA_VISIBLE_DEVICES vazio, conferido aqui antes de importar torch).
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import ErroMotor, Motor, kwargs_aceitos, para_pcm16


class MotorPocket(Motor):
    nome = "pocket"
    device = "cpu"

    def __init__(self, cfg: Any):
        super().__init__()
        self.cfg = cfg
        self.modelo = None
        self.voz = None
        self._stream = None

    def carregar(self) -> None:
        cfg = self.cfg
        if (os.environ.get("CUDA_VISIBLE_DEVICES") or "").strip():
            raise ErroMotor("o motor pocket roda só no CPU: CUDA_VISIBLE_DEVICES precisa estar vazio")
        if not cfg.ref_audio or not Path(cfg.ref_audio).is_file():
            raise ErroMotor("FALA_REF_AUDIO precisa apontar para o WAV da voz de referência")
        for chave in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
            os.environ[chave] = str(cfg.threads)
        import torch

        torch.set_num_threads(cfg.threads)
        from pocket_tts import TTSModel

        kw = kwargs_aceitos(TTSModel.load_model, language=cfg.pocket_idioma)
        if "language" not in kw:
            raise ErroMotor("TTSModel.load_model não aceita 'language' nesta versão")
        self.modelo = TTSModel.load_model(**kw)
        # Path, nunca str: na pocket-tts uma str pode ser URL (http/https/hf) e seria baixada.
        self.voz = self.modelo.get_state_for_audio_prompt(Path(cfg.ref_audio))
        self.taxa_hz = int(getattr(self.modelo, "sample_rate", 24000) or 24000)
        self.conferir_taxa()
        self._stream = getattr(self.modelo, "generate_audio_stream", None)

    def gerar(self, segmentos: Sequence[str], parar: threading.Event) -> Iterator[bytes]:
        import torch

        with torch.inference_mode():
            for seg in segmentos:
                if parar.is_set():
                    return
                if self._stream is None:
                    yield para_pcm16(self.modelo.generate_audio(self.voz, seg))
                    continue
                # `stop` (pocket-tts 4.x) para a geração por dentro, sem esperar o próximo pedaço.
                it = self._stream(self.voz, seg, **kwargs_aceitos(self._stream, stop=parar))
                try:
                    for pedaco in it:
                        yield para_pcm16(pedaco)
                        if parar.is_set():
                            return
                finally:
                    fechar = getattr(it, "close", None)
                    if fechar is not None:
                        fechar()
