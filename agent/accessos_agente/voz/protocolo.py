"""Enquadramento das mensagens entre o agente e os servidores de voz (unix socket).

Cada mensagem é `u32 big-endian` com o tamanho do cabeçalho, o cabeçalho em JSON
(UTF-8) e, só no pedido de transcrição, o corpo binário com `bytes` octetos:

    pedido  {"v":1, "op":"saude"}
    pedido  {"v":1, "op":"transcrever", "mime":"audio/webm;codecs=opus", "bytes":N} + N octetos
    resposta {"ok":true, ...} | {"ok":false, "codigo":"AUDIO_INVALIDO"|...}

Uma conexão por pedido. O cliente não faz half-close: depois do corpo, espera a resposta
com a conexão aberta e só fecha quando desiste (prazo, cancelamento). O servidor trata EOF
antes da vez do pedido como abandono e descarta o pedido sem transcrever.

Fala (PROTOCOLO_AGENTE.md §12.7), mesmo enquadramento, cabeçalhos de 1..4096 bytes nos dois
sentidos e, só nos quadros `pcm`, um corpo binário:

    pedido   {"v":1, "op":"saude"} | {"v":1, "op":"sintetizar", "segmentos":[...], "idioma":"pt-BR"}
    resposta {"ok":true, "codec":"pcm_s16le", "taxa_hz":24000}      cabeçalho, uma vez
             {"pcm":N} + N octetos                                  N par, 2..32768, repetido
             {"fim":true, "amostras":M}                             M = soma dos N / 2
             {"ok":false, "codigo":...} no lugar de qualquer quadro, e o servidor fecha.

Só biblioteca padrão.
"""

from __future__ import annotations

import asyncio
import json
import struct
from typing import Any, Dict

VERSAO = 1
MAX_CABECALHO_PEDIDO = 4096
MAX_CABECALHO_RESPOSTA = 16384      # a transcrição (≤ 2000 caracteres) vai no cabeçalho
MAX_CABECALHO_FALA = 4096           # fala: todo cabeçalho, pedido ou resposta (§12.7)
MAX_PCM = 32768                     # corpo de um quadro pcm
_U32 = struct.Struct(">I")


class ErroQuadro(Exception):
    """Mensagem fora do formato ou grande demais."""


def montar(cabecalho: Dict[str, Any]) -> bytes:
    h = json.dumps(cabecalho, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _U32.pack(len(h)) + h


async def ler_cabecalho(reader: asyncio.StreamReader, maximo: int) -> Dict[str, Any]:
    n = _U32.unpack(await reader.readexactly(4))[0]
    if n == 0 or n > maximo:
        raise ErroQuadro("cabeçalho de tamanho inválido")
    try:
        cab = json.loads((await reader.readexactly(n)).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ErroQuadro("cabeçalho não é JSON") from None
    if not isinstance(cab, dict):
        raise ErroQuadro("cabeçalho não é objeto")
    return cab


async def ler_corpo(reader: asyncio.StreamReader, n: int) -> bytearray:
    """Lê exatamente n octetos num bytearray (que quem chama zera depois)."""
    from . import zerar

    corpo = bytearray(n)
    pos = 0
    try:
        while pos < n:
            pedaco = await reader.read(min(65536, n - pos))
            if not pedaco:
                raise asyncio.IncompleteReadError(bytes(0), n)
            corpo[pos:pos + len(pedaco)] = pedaco
            pos += len(pedaco)
    except BaseException:
        zerar(corpo)
        raise
    return corpo


def tamanho_pcm_valido(n: Any) -> bool:
    """N de um quadro pcm: inteiro (não bool), par, 2..MAX_PCM."""
    return isinstance(n, int) and not isinstance(n, bool) and 2 <= n <= MAX_PCM and n % 2 == 0


def montar_pcm(n: int) -> bytes:
    """Cabeçalho {"pcm":N}; o corpo de N octetos vai logo depois, pelo chamador."""
    if not tamanho_pcm_valido(n):
        raise ErroQuadro("quadro pcm de tamanho inválido")
    return montar({"pcm": n})


async def ler_quadro_pcm(reader: asyncio.StreamReader, n: Any) -> bytearray:
    """Corpo de um quadro {"pcm":N}: confere N e lê exatamente N octetos num bytearray.

    Mesma disciplina de `ler_corpo`: o buffer é zerado se a leitura falha, e quem chama zera
    depois do uso."""
    if not tamanho_pcm_valido(n):
        raise ErroQuadro("quadro pcm de tamanho inválido")
    return await ler_corpo(reader, n)
