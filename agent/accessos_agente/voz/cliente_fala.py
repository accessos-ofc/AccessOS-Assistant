"""Cliente assíncrono do servidor de fala (unix socket), usado pelo transporte do agente (§12.7).

Uma conexão por síntese. O cliente não faz half-close: manda o pedido e lê os quadros com a
conexão aberta; fechar a conexão é o cancelamento (o servidor aborta a geração no meio da frase).
Toda falha vira `ErroFala`:

- socket ausente, recusado, fechado no meio, quadro fora do formato, `amostras` do fim diferente
  dos bytes recebidos, ou códigos PEDIDO_INVALIDO/TTS_INDISPONIVEL do servidor: TTS_INDISPONIVEL;
- TTS_OCUPADO e TEXTO_VAZIO do servidor passam direto (fim sem nenhuma amostra também é TEXTO_VAZIO).

Os quadros pcm chegam em bytearray (quem chama zera depois do uso). Nada aqui loga texto nem áudio.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from typing import Any, Dict, List, Optional, Sequence

from . import CODEC_FALA, TAXAS_FALA, TEXTO_VAZIO, TTS_INDISPONIVEL, TTS_OCUPADO, ErroFala
from .protocolo import MAX_CABECALHO_FALA, VERSAO, ErroQuadro, ler_cabecalho, ler_quadro_pcm, montar

_RE_MOTOR = re.compile(r"[a-z0-9_]{1,32}")
_ERROS_E_S = (OSError, asyncio.IncompleteReadError, ErroQuadro, EOFError)


def _inteiro(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _erro_do_servidor(cab: Dict[str, Any]) -> ErroFala:
    codigo = cab.get("codigo")
    if codigo in (TTS_OCUPADO, TEXTO_VAZIO):
        return ErroFala(codigo, "servidor")
    return ErroFala(TTS_INDISPONIVEL, "servidor: " + (codigo if isinstance(codigo, str) and len(codigo) <= 32
                                                      and codigo.isupper() else "?"))


def _e_recusa(cab: Dict[str, Any]) -> bool:
    return set(cab) == {"ok", "codigo"} and cab.get("ok") is False and isinstance(cab.get("codigo"), str)


class SessaoFala:
    """Uma síntese em andamento: `taxa_hz` depois de `iniciar()`, PCM por `proximo()`, `fechar()` para desistir."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self._reader = reader
        self._writer = writer
        self.taxa_hz = 0
        self.bytes_recebidos = 0
        self.terminou = False
        self.fechada = False

    async def iniciar(self) -> int:
        """Lê o cabeçalho da resposta e devolve a taxa (Hz)."""
        cab = await self._ler()
        if _e_recusa(cab):
            raise _erro_do_servidor(cab)
        taxa = cab.get("taxa_hz")
        if set(cab) != {"ok", "codec", "taxa_hz"} or cab.get("ok") is not True or cab.get("codec") != CODEC_FALA \
                or not _inteiro(taxa) or taxa not in TAXAS_FALA:
            raise ErroFala(TTS_INDISPONIVEL, "cabeçalho fora do formato")
        self.taxa_hz = taxa
        return taxa

    async def proximo(self) -> Optional[bytearray]:
        """O próximo pedaço PCM (bytearray, par, 2..32768) ou None no fim (amostras conferidas)."""
        if self.terminou:
            return None
        cab = await self._ler()
        if set(cab) == {"pcm"}:
            try:
                pcm = await ler_quadro_pcm(self._reader, cab["pcm"])
            except _ERROS_E_S as e:
                raise ErroFala(TTS_INDISPONIVEL, type(e).__name__) from None
            self.bytes_recebidos += len(pcm)
            return pcm
        if set(cab) == {"fim", "amostras"} and cab.get("fim") is True and _inteiro(cab.get("amostras")):
            self.terminou = True
            if cab["amostras"] * 2 != self.bytes_recebidos:
                raise ErroFala(TTS_INDISPONIVEL, "amostras do fim diferentes dos bytes recebidos")
            if self.bytes_recebidos == 0:
                raise ErroFala(TEXTO_VAZIO, "nenhuma amostra")
            return None
        if _e_recusa(cab):
            raise _erro_do_servidor(cab)
        raise ErroFala(TTS_INDISPONIVEL, "quadro fora do formato")

    async def _ler(self) -> Dict[str, Any]:
        try:
            return await ler_cabecalho(self._reader, MAX_CABECALHO_FALA)
        except _ERROS_E_S as e:
            raise ErroFala(TTS_INDISPONIVEL, type(e).__name__) from None

    async def fechar(self) -> None:
        """Fecha a conexão (cancelamento, prazo, corte em 35 s ou fim). Idempotente."""
        if self.fechada:
            return
        self.fechada = True
        self._writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._writer.wait_closed(), 1.0)


class ClienteFala:
    def __init__(self, caminho: str, papel: str = "principal"):
        self.caminho = caminho
        self.papel = papel

    async def saude(self, timeout_s: float = 3.0) -> Optional[Dict[str, Any]]:
        """O corpo do `saude` se o servidor está no ar (ok, aquecido, taxa na lista); senão None."""
        async def trocar() -> Dict[str, Any]:
            reader, writer = await asyncio.open_unix_connection(self.caminho)
            try:
                writer.write(montar({"v": VERSAO, "op": "saude"}))
                await writer.drain()
                return await ler_cabecalho(reader, MAX_CABECALHO_FALA)
            finally:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()

        try:
            r = await asyncio.wait_for(trocar(), timeout_s)
        except (asyncio.TimeoutError, *_ERROS_E_S):
            return None
        ok = r.get("ok") is True and r.get("aquecido") is True and _inteiro(r.get("taxa_hz")) \
            and r["taxa_hz"] in TAXAS_FALA and isinstance(r.get("motor"), str) and _RE_MOTOR.fullmatch(r["motor"]) \
            and r.get("device") in ("cuda", "cpu")
        return r if ok else None

    async def abrir(self, segmentos: Sequence[str]) -> SessaoFala:
        """Conecta e manda o pedido `sintetizar`. Falha de conexão: ErroFala(TTS_INDISPONIVEL)."""
        try:
            reader, writer = await asyncio.open_unix_connection(self.caminho)
        except OSError as e:
            raise ErroFala(TTS_INDISPONIVEL, type(e).__name__) from None
        sessao = SessaoFala(reader, writer)
        pedido = montar({"v": VERSAO, "op": "sintetizar", "segmentos": list(segmentos), "idioma": "pt-BR"})
        try:
            if len(pedido) - 4 > MAX_CABECALHO_FALA:
                raise ErroFala(TTS_INDISPONIVEL, "pedido grande demais")
            writer.write(pedido)
            await writer.drain()
        except BaseException as e:
            await sessao.fechar()
            if isinstance(e, ErroFala):
                raise
            if isinstance(e, OSError):
                raise ErroFala(TTS_INDISPONIVEL, type(e).__name__) from None
            raise
        return sessao


def tamanho_segmentos(segmentos: List[str]) -> int:
    """Caracteres somados dos segmentos (para log: nunca o texto)."""
    return sum(len(s) for s in segmentos)
