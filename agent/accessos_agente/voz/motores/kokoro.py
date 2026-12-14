"""Kokoro-82M pt-BR (vozes prontas, sem clonagem): `kokoro` no CPU e `kokoro_gpu` na GPU 1.

Escolhido no teste de escuta cego da rodada 1 (voz D = pf_dora, melhores notas). O mesmo modelo e a
mesma voz rodam nos dois papéis: `kokoro_gpu` como principal (GPU 1: TTFA p95 0,08 s, ~750 MiB de
VRAM) e `kokoro` como reserva no CPU (mesma voz quando a GPU some; TTFA p95 ~1,1-1,6 s com 4 threads).

Configuração (ConfigFala): FALA_KOKORO_MODELO (pasta local com config.json, um .pth e voices/<voz>.pt;
HF_HUB_OFFLINE=1), FALA_KOKORO_VOZ (padrão pf_dora; só vozes p*_ do pt-BR), FALA_KOKORO_VELOCIDADE
(padrão 1.0), FALA_THREADS_<PAPEL> e, na GPU, FALA_FRACAO_VRAM. Pesos Apache-2.0; os fonemas vêm do
espeak-ng (espeakng-loader, sem apt).

Sem streaming dentro de uma frase: o Kokoro devolve o áudio por trecho do split (quebra de linha), e
cada segmento do falavel vira um ou mais pedaços. A GPU já vem escolhida por subir_fala.sh
(CUDA_VISIBLE_DEVICES=<UUID>); no CPU, CUDA_VISIBLE_DEVICES precisa estar vazio.
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Iterator, Sequence

from . import ErroMotor, Motor, kwargs_aceitos, para_pcm16, silenciar_bibliotecas

_FORMATO_UUID = re.compile(r"GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_VOZ_PTBR = re.compile(r"p[fm]_[a-z]{1,24}")
TAXA_KOKORO = 24000


class MotorKokoro(Motor):
    nome = "kokoro"
    device = "cpu"

    def __init__(self, cfg: Any):
        super().__init__()
        self.cfg = cfg
        self.taxa_hz = TAXA_KOKORO
        self.pipeline = None
        self.voz = None

    def _conferir_dispositivo(self) -> None:
        if (os.environ.get("CUDA_VISIBLE_DEVICES") or "").strip():
            raise ErroMotor("o motor kokoro roda só no CPU: CUDA_VISIBLE_DEVICES precisa estar vazio")

    def carregar(self) -> None:
        cfg = self.cfg
        self._conferir_dispositivo()
        pasta = Path(cfg.kokoro_modelo) if cfg.kokoro_modelo else None
        if pasta is None or not pasta.is_dir():
            raise ErroMotor("FALA_KOKORO_MODELO precisa apontar para a pasta local dos pesos do Kokoro-82M")
        pesos = sorted(pasta.glob("*.pth"))
        if not (pasta / "config.json").is_file() or not pesos:
            raise ErroMotor("FALA_KOKORO_MODELO precisa ter config.json e um .pth")
        if not _VOZ_PTBR.fullmatch(cfg.kokoro_voz):
            raise ErroMotor("FALA_KOKORO_VOZ precisa ser uma voz pt-BR (pf_* ou pm_*)")
        voz = pasta / "voices" / f"{cfg.kokoro_voz}.pt"
        if not voz.is_file():
            raise ErroMotor("a voz de FALA_KOKORO_VOZ não está em FALA_KOKORO_MODELO/voices/")
        for chave in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
            os.environ[chave] = str(cfg.threads)
        import torch

        torch.set_num_threads(cfg.threads)
        if self.device == "cuda":
            if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
                raise ErroMotor("o torch precisa enxergar exatamente uma GPU (a de CUDA_VISIBLE_DEVICES)")
            torch.cuda.set_per_process_memory_fraction(cfg.fracao_vram, 0)
        from kokoro import KModel, KPipeline

        modelo = KModel(**kwargs_aceitos(KModel.__init__, repo_id="hexgrad/Kokoro-82M",
                                         config=str(pasta / "config.json"), model=str(pesos[0])))
        modelo = modelo.to(self.device).eval()
        self.pipeline = KPipeline(**kwargs_aceitos(KPipeline.__init__, lang_code="p", repo_id="hexgrad/Kokoro-82M",
                                                   model=modelo, device=self.device))
        # O EspeakBackend do phonemizer (criado pelo KPipeline 'p') volta o logger 'phonemizer' para
        # WARNING; silencia de novo para os avisos de troca de idioma não chegarem ao log da fala.
        silenciar_bibliotecas()
        # Caminho local do .pt: com o nome solto, a biblioteca baixaria a voz do Hub.
        self.voz = str(voz)

    def gerar(self, segmentos: Sequence[str], parar: threading.Event) -> Iterator[bytes]:
        # Parada: o Kokoro sintetiza cada segmento numa chamada só (até 220 caracteres pelo falavel),
        # então `parar` vale entre segmentos e entre resultados, não no meio de uma frase. No CPU
        # isso segura a vaga do servidor por até ~1 s depois de um cancelamento.
        import torch

        with torch.inference_mode():
            for seg in segmentos:
                if parar.is_set():
                    return
                for r in self.pipeline(seg, voice=self.voz, speed=self.cfg.kokoro_velocidade):
                    audio = getattr(r, "audio", None)
                    if audio is None and isinstance(r, (tuple, list)) and len(r) >= 3:
                        audio = r[2]
                    if audio is not None:
                        yield para_pcm16(audio)
                    if parar.is_set():
                        return


class MotorKokoroGPU(MotorKokoro):
    nome = "kokoro_gpu"
    device = "cuda"

    def _conferir_dispositivo(self) -> None:
        visiveis = (os.environ.get("CUDA_VISIBLE_DEVICES") or "").strip()
        if not _FORMATO_UUID.fullmatch(visiveis):
            raise ErroMotor("CUDA_VISIBLE_DEVICES precisa ser UM UUID de GPU (subir_fala.sh); nunca vazio nem índice")
