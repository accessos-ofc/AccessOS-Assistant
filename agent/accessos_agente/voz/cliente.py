"""Cliente assíncrono do servidor de STT (unix socket), usado pelo transporte do agente.

Não bloqueia o laço asyncio: tudo é `asyncio.open_unix_connection`. Converte
qualquer falha num `ErroVoz` com um código do protocolo:

- socket ausente, recusado, fechado no meio ou resposta fora do formato: STT_INDISPONIVEL;
- prazo estourado: STT_TIMEOUT (a conexão é fechada; o servidor descarta o resultado);
- códigos do servidor (AUDIO_INVALIDO, TRANSCRICAO_VAZIA, STT_INDISPONIVEL) passam direto.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, Dict, Optional

from . import (MAX_AUDIO_BYTES, STT_INDISPONIVEL, STT_TIMEOUT, TRANSCRICAO_VAZIA, AUDIO_INVALIDO, ErroVoz,
               limpar_texto, normalizar_mime)
from .protocolo import MAX_CABECALHO_RESPOSTA, VERSAO, ErroQuadro, ler_cabecalho, montar


class ClienteSTT:
    def __init__(self, caminho: str):
        self.caminho = caminho

    async def _trocar(self, cabecalho: Dict[str, Any], corpo=None) -> Dict[str, Any]:
        reader, writer = await asyncio.open_unix_connection(self.caminho, limit=MAX_CABECALHO_RESPOSTA + 64)
        try:
            writer.write(montar(cabecalho))
            if corpo is not None:
                writer.write(corpo)
            await writer.drain()
            return await ler_cabecalho(reader, MAX_CABECALHO_RESPOSTA)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def saude(self, timeout_s: float = 3.0) -> Optional[Dict[str, Any]]:
        """O corpo do health ({ok, pronto, modelo, device, ...}) se o servidor está pronto; senão None."""
        try:
            r = await asyncio.wait_for(self._trocar({"v": VERSAO, "op": "saude"}), timeout_s)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ErroQuadro):
            return None
        return r if r.get("ok") is True and r.get("pronto") is True else None

    async def transcrever(self, dados, mime: str, timeout_s: float) -> str:
        """Texto transcrito (trim, ≤ 2000 caracteres, não vazio) ou ErroVoz."""
        canonico = normalizar_mime(mime)
        if canonico is None or not dados or len(dados) > MAX_AUDIO_BYTES:
            raise ErroVoz(AUDIO_INVALIDO, "mime ou tamanho")
        cab = {"v": VERSAO, "op": "transcrever", "mime": canonico, "bytes": len(dados)}
        try:
            r = await asyncio.wait_for(self._trocar(cab, dados), timeout_s)
        except asyncio.TimeoutError:
            raise ErroVoz(STT_TIMEOUT, "prazo do STT") from None
        except (OSError, asyncio.IncompleteReadError, ErroQuadro) as e:
            raise ErroVoz(STT_INDISPONIVEL, type(e).__name__) from None
        if r.get("ok") is not True:
            raise ErroVoz(str(r.get("codigo") or STT_INDISPONIVEL), "servidor")
        texto = limpar_texto(r.get("texto"))
        if not texto:
            raise ErroVoz(TRANSCRICAO_VAZIA)
        return texto
