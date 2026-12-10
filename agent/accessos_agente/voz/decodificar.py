"""Decodificação do áudio do PWA para PCM 16 kHz mono float32 (PyAV + numpy, só no venv-voz).

Tudo em memória: o contêiner é lido de um BytesIO (nada em disco, nem /dev/shm).
O demuxer é escolhido pelo MIME (sem sondar formatos) e só os codecs esperados
do MediaRecorder passam (opus, vorbis, aac). A decodificação para assim que a
duração passa de MAX_DURACAO_S. Qualquer falha vira ErroVoz(AUDIO_INVALIDO).
Os buffers intermediários são zerados; o array devolvido é zerado por quem chama.
"""

from __future__ import annotations

import io

from . import AUDIO_INVALIDO, MAX_DURACAO_S, TAXA_HZ, ErroVoz, normalizar_mime, zerar

# Demuxer do FFmpeg por MIME base (o nome casa com a lista do demuxer: "matroska,webm", "mov,mp4,...").
DEMUXER = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "mp4"}
CODECS = frozenset({"opus", "libopus", "vorbis", "aac"})


def disponivel() -> bool:
    try:
        import av  # noqa: F401
        import numpy  # noqa: F401
    except ImportError:
        return False
    return True


def decodificar(dados, mime: str, max_duracao_s: float = MAX_DURACAO_S):
    """numpy.ndarray float32 mono a 16 kHz, com 0 < duração <= max_duracao_s; senão ErroVoz(AUDIO_INVALIDO)."""
    import av
    import numpy as np

    canonico = normalizar_mime(mime)
    if canonico is None:
        raise ErroVoz(AUDIO_INVALIDO, "mime")
    formato = DEMUXER[canonico.split(";")[0]]
    limite = int(max_duracao_s * TAXA_HZ)
    bio = io.BytesIO(dados)
    pedacos = []
    total = 0
    try:
        with av.open(bio, mode="r", format=formato) as cont:
            if not cont.streams.audio:
                raise ErroVoz(AUDIO_INVALIDO, "sem faixa de áudio")
            faixa = cont.streams.audio[0]
            if faixa.codec_context.name not in CODECS:
                raise ErroVoz(AUDIO_INVALIDO, "codec")
            reamostrar = av.AudioResampler(format="flt", layout="mono", rate=TAXA_HZ)

            def guardar(quadros) -> None:
                nonlocal total
                for q in quadros:
                    a = np.array(q.to_ndarray(), dtype=np.float32, copy=True).reshape(-1)
                    total += a.size
                    pedacos.append(a)
                    if total > limite:
                        raise ErroVoz(AUDIO_INVALIDO, "longo demais")

            for quadro in cont.decode(faixa):
                guardar(reamostrar.resample(quadro))
            guardar(reamostrar.resample(None))
        if total == 0:
            raise ErroVoz(AUDIO_INVALIDO, "sem amostras")
        return np.concatenate(pedacos)
    except ErroVoz:
        raise
    except Exception as e:  # noqa: BLE001 — qualquer falha do FFmpeg/PyAV é áudio inválido
        raise ErroVoz(AUDIO_INVALIDO, type(e).__name__) from None
    finally:
        for a in pedacos:
            zerar(a)
        pedacos.clear()
        try:
            with bio.getbuffer() as m:
                zerar(m)
        except (BufferError, ValueError):
            pass
        bio.close()
