"""Voz: transcrição (fase 1, docs/PROTOCOLO_AGENTE.md §11) e fala (fase 3, §12).

Transcrição: o áudio chega do backend em `assistant:voice:audio`, vai ao serviço de STT
local (processo separado, `python -m accessos_agente.voz.servidor`, faster-whisper) por
unix socket e volta como texto em `assistant:voice:transcript`.

Fala: o texto final da resposta chega em `assistant:voice:synthesize`, vira texto falável
(`falavel.py`), vai ao servidor de fala local (`python -m accessos_agente.voz.servidor_fala`,
principal e reserva, um unix socket cada) e volta como PCM em `assistant:voice:speech:*`.

Este pacote usa só a biblioteca padrão. O servidor importa faster-whisper, PyAV e
numpy só quando carrega o modelo (venv-voz, `agent/requirements-voz.txt`).

Privacidade (LGPD): o áudio nunca vai para disco nem log, e o texto transcrito ou
falado nunca vai para log. Os logs têm só o prefixo do requestId ou do falaId, bytes,
MIME, tempos e códigos.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

# MIME aceitos (PROTOCOLO_AGENTE.md §11.2), na forma canônica: minúsculas, sem
# espaços, só o parâmetro `codecs`.
MIMES = ("audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4", "audio/webm", "audio/ogg")
MAX_AUDIO_BYTES = 1_048_576        # 1 MiB por gravação (o backend já corta antes)
MAX_DURACAO_S = 35.0               # duração decodificada máxima
TAXA_HZ = 16_000                   # PCM mono float32 que o Whisper recebe
MAX_TEXTO = 2000                   # caracteres da transcrição, depois do trim

# Códigos que o agente devolve ao backend em assistant:voice:error.
STT_INDISPONIVEL = "STT_INDISPONIVEL"
STT_TIMEOUT = "STT_TIMEOUT"
AUDIO_INVALIDO = "AUDIO_INVALIDO"
TRANSCRICAO_VAZIA = "TRANSCRICAO_VAZIA"
CODIGOS_AGENTE = (STT_INDISPONIVEL, STT_TIMEOUT, AUDIO_INVALIDO, TRANSCRICAO_VAZIA)

# Nome do socket dentro de ASSISTANT_DATA_DIR (o diretório de runtime fica no disco de dados).
SOCKET_RELATIVO = Path("run") / "voz" / "stt.sock"
MAX_CAMINHO_SOCKET = 100           # sun_path tem 108 bytes no Linux

# ---------------------------------------------------------------------------- fala (§12)
TTS_INDISPONIVEL = "TTS_INDISPONIVEL"
TTS_TIMEOUT = "TTS_TIMEOUT"
TTS_OCUPADO = "TTS_OCUPADO"
TEXTO_VAZIO = "TEXTO_VAZIO"
FALA_INVALIDA = "FALA_INVALIDA"
CODIGOS_FALA = (TTS_INDISPONIVEL, TTS_TIMEOUT, TTS_OCUPADO, TEXTO_VAZIO, FALA_INVALIDA)
CODEC_FALA = "pcm_s16le"
TAXAS_FALA = (16000, 22050, 24000, 44100, 48000)
MAX_PCM_BYTES = 32768              # quadro pcm do servidor e speech:chunk (par, 2..32768)
MAX_FALA_S = 35                    # duração máxima falada (o agente corta e termina com end)
MAX_TEXTO_FALA = 4000              # texto de assistant:voice:synthesize
SOCKET_FALA_RELATIVO = Path("run") / "voz" / "fala.sock"
SOCKET_FALA_RESERVA_RELATIVO = Path("run") / "voz" / "fala-reserva.sock"
PAPEIS_FALA = ("principal", "reserva")


class ErroVoz(Exception):
    """Falha da transcrição com um código de CODIGOS_AGENTE. A mensagem nunca traz áudio nem texto."""

    def __init__(self, codigo: str, detalhe: str = ""):
        super().__init__(f"{codigo}: {detalhe}" if detalhe else codigo)
        self.codigo = codigo if codigo in CODIGOS_AGENTE else STT_INDISPONIVEL
        self.detalhe = detalhe


class ErroFala(Exception):
    """Falha da fala com um código de CODIGOS_FALA. A mensagem nunca traz texto nem áudio."""

    def __init__(self, codigo: str, detalhe: str = ""):
        super().__init__(f"{codigo}: {detalhe}" if detalhe else codigo)
        self.codigo = codigo if codigo in CODIGOS_FALA else TTS_INDISPONIVEL
        self.detalhe = detalhe


def normalizar_mime(valor: object) -> Optional[str]:
    """Forma canônica do MIME se estiver na lista aceita; senão None.

    Compara sem espaços nem maiúsculas e descarta parâmetros que não sejam
    `codecs` (ex.: `audio/webm; codecs="opus"` -> `audio/webm;codecs=opus`).
    """
    if not isinstance(valor, str) or not valor or len(valor) > 100:
        return None
    partes = [p.strip() for p in valor.lower().split(";")]
    base = partes[0]
    codecs = None
    for p in partes[1:]:
        if not p:
            continue
        chave, _, v = p.partition("=")
        if chave.strip() == "codecs":
            if codecs is not None:
                return None
            codecs = v.strip().strip('"').strip()
    canonico = f"{base};codecs={codecs}" if codecs else base
    return canonico if canonico in MIMES else None


def limpar_texto(texto: object) -> str:
    """Trim, espaços colapsados e no máximo MAX_TEXTO caracteres."""
    if not isinstance(texto, str):
        return ""
    t = " ".join(texto.split())
    if len(t) > MAX_TEXTO:
        t = t[:MAX_TEXTO].rstrip()
    return t


def caminho_socket_padrao(env: Optional[Mapping[str, str]] = None) -> str:
    """STT_SOCKET; sem ela, ASSISTANT_DATA_DIR/run/voz/stt.sock; sem as duas, vazio."""
    env = os.environ if env is None else env
    explicito = (env.get("STT_SOCKET") or "").strip()
    if explicito:
        return explicito
    dados = (env.get("ASSISTANT_DATA_DIR") or "").strip()
    return str(Path(dados) / SOCKET_RELATIVO) if dados else ""


def caminho_socket_fala_padrao(env: Optional[Mapping[str, str]] = None, papel: str = "principal") -> str:
    """FALA_SOCKET (principal) ou FALA_SOCKET_RESERVA; sem ela, ASSISTANT_DATA_DIR/run/voz/fala[-reserva].sock."""
    env = os.environ if env is None else env
    if papel not in PAPEIS_FALA:
        raise ValueError(f"papel do servidor de fala inválido: {papel!r}")
    reserva = papel == "reserva"
    explicito = (env.get("FALA_SOCKET_RESERVA" if reserva else "FALA_SOCKET") or "").strip()
    if explicito:
        return explicito
    dados = (env.get("ASSISTANT_DATA_DIR") or "").strip()
    rel = SOCKET_FALA_RESERVA_RELATIVO if reserva else SOCKET_FALA_RELATIVO
    return str(Path(dados) / rel) if dados else ""


def zerar(buf) -> None:
    """Sobrescreve com zeros um buffer gravável (bytearray, memoryview, array numpy). Melhor esforço."""
    if buf is None:
        return
    try:
        if hasattr(buf, "fill"):
            buf.fill(0)
            return
        with memoryview(buf) as m:
            if not m.readonly:
                with m.cast("B") as b:
                    b[:] = bytes(b.nbytes)
    except (TypeError, ValueError, BufferError):
        pass
