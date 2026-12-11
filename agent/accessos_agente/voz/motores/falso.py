"""Motor falso: tom sintético, sem modelo. Para os testes e para conferir o encanamento no servidor
(FALA_MOTOR_PRINCIPAL=falso, por exemplo) sem baixar pesos. Nunca use em produção: fala um bipe.

Comportamento ajustável pelos testes (atributos): pedacos por segmento (padrão: proporcional ao
texto, ~60 ms por caractere), amostras por pedaço, atrasos, erro depois de N pedaços, nenhuma
amostra, e um `liberar` (threading.Event) que segura o primeiro pedaço.
"""

from __future__ import annotations

import math
import struct
import threading
import time
from typing import Iterator, List, Optional, Sequence

from . import Motor


class MotorFalso(Motor):
    nome = "falso"
    device = "cpu"

    def __init__(self, taxa_hz: int = 24000, pedaco_amostras: int = 4800, pedacos: Optional[int] = None,
                 atraso_s: float = 0.0, atraso_primeiro_s: float = 0.0, erro_depois: Optional[int] = None,
                 vazio: bool = False):
        super().__init__()
        self.taxa_hz = taxa_hz
        self.pedaco_amostras = pedaco_amostras
        self.pedacos = pedacos
        self.atraso_s = atraso_s
        self.atraso_primeiro_s = atraso_primeiro_s
        self.erro_depois = erro_depois
        self.vazio = vazio
        self.liberar = threading.Event()
        self.liberar.set()
        self.pedidos: List[List[str]] = []   # segmentos recebidos (só em memória, para os testes)
        self.gerados = 0                     # pedaços entregues ao servidor, no total
        self.interrompidos = 0               # gerações que pararam por `parar` ou por fechamento do gerador
        self.aquecido = False

    def carregar(self) -> None:
        self.conferir_taxa()

    def aquecer(self) -> None:
        super().aquecer()
        self.aquecido = True

    def _pedaco(self, n: int, fase: int) -> bytes:
        return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * (fase + i) / self.taxa_hz)))
                        for i in range(n))

    def gerar(self, segmentos: Sequence[str], parar: threading.Event) -> Iterator[bytes]:
        self.pedidos.append(list(segmentos))
        self.liberar.wait(30)
        if self.atraso_primeiro_s:
            time.sleep(self.atraso_primeiro_s)
        entregues = 0
        completo = False
        try:
            if self.vazio:
                completo = True
                return
            for seg in segmentos:
                if parar.is_set():
                    return
                n = self.pedacos if self.pedacos is not None else \
                    max(1, math.ceil(len(seg) * 0.06 * self.taxa_hz / self.pedaco_amostras))
                for _ in range(n):
                    if parar.is_set():
                        return
                    if self.erro_depois is not None and entregues >= self.erro_depois:
                        raise RuntimeError("falha simulada do motor")
                    if self.atraso_s and entregues:
                        time.sleep(self.atraso_s)
                    pcm = self._pedaco(self.pedaco_amostras, entregues * self.pedaco_amostras)
                    entregues += 1
                    self.gerados += 1
                    yield pcm
            completo = True
        finally:
            if not completo:
                self.interrompidos += 1
