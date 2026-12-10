"""Voz, fase 1: só transcrição (docs/PROTOCOLO_AGENTE.md §11).

O áudio chega do backend em `assistant:voice:audio`, vai ao serviço de STT local
(processo separado, `python -m accessos_agente.voz.servidor`, faster-whisper) por
unix socket e volta como texto em `assistant:voice:transcript`. A resposta falada
(TTS) é da fase 2.

Este pacote usa só a biblioteca padrão. O servidor importa faster-whisper, PyAV e
numpy só quando carrega o modelo (venv-voz, `agent/requirements-voz.txt`).

Privacidade (LGPD): o áudio nunca vai para disco nem log, e o texto transcrito
nunca vai para log. Os logs têm só os 8 primeiros caracteres do requestId, bytes,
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


class ErroVoz(Exception):
    """Falha da transcrição com um código de CODIGOS_AGENTE. A mensagem nunca traz áudio nem texto."""

    def __init__(self, codigo: str, detalhe: str = ""):
        super().__init__(f"{codigo}: {detalhe}" if detalhe else codigo)
        self.codigo = codigo if codigo in CODIGOS_AGENTE else STT_INDISPONIVEL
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
