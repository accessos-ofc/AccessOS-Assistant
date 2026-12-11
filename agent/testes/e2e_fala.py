"""Lado Python do teste ponta a ponta da fala (docs/PROTOCOLO_AGENTE.md §12), sem GPU nem modelo.

Sobe, num processo só: o vLLM falso (SSE, responde sempre TEXTO_E2E), os dois servidores de fala
(unix socket, motor falso com ritmo de ~4x o tempo real) e o agente real (`transporte.Agente`),
que conecta no backend REAL indicado por E2E_BACKEND_URL com E2E_AGENT_TOKEN. Quem orquestra é o
teste do backend (`assistant-fala.e2e-agente.spec.ts`, só roda com ASSISTANT_E2E_AGENTE_DIR).

Protocolo com o orquestrador (stdin/stdout, uma linha JSON por mensagem; nada de texto falado):
    stdout  {"pronto": true}                         agente com `fala` aceito no hello
    stdin   stats  ->  stdout {"stats": {...}}       contadores dos servidores de fala e do agente
    stdin   sair   ->  encerra
Os logs (agente e servidores) vão para stderr: o orquestrador confere que não levam o texto.

    cd agent && E2E_BACKEND_URL=http://127.0.0.1:PORTA E2E_AGENT_TOKEN=... python3 testes/e2e_fala.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from accessos_agente.config import Config  # noqa: E402
from accessos_agente.contrato import contrato_padrao  # noqa: E402
from accessos_agente.transporte import Agente  # noqa: E402
from accessos_agente.voz.motores.falso import MotorFalso  # noqa: E402
from accessos_agente.voz.servidor_fala import ConfigFala, ServidorFala  # noqa: E402
from test_nucleo import VLLMFalso, resp_texto  # noqa: E402

# Texto sintético (canário): o orquestrador confere que ele nunca aparece em log.
TEXTO_E2E = ("Hoje o visitante CANARIO-7Q2 passou 2 vezes pela Portaria Social com a placa ZZZ9Z99, "
             "e houve 12 acessos no bloco B entre as 14:30 e as 15:10.")


def _escrever(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def _stats(srv: ServidorFala, motor: MotorFalso) -> dict:
    return {"atendidos": srv.atendidos, "abandonados": srv.abandonados, "em_andamento": srv.em_andamento,
            "pedidos": len(motor.pedidos), "gerados": motor.gerados, "interrompidos": motor.interrompidos}


async def _main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    url, token = os.environ["E2E_BACKEND_URL"], os.environ["E2E_AGENT_TOKEN"]
    pasta = tempfile.mkdtemp(prefix="e2ef", dir="/tmp" if os.path.isdir("/tmp") else None)
    sock_p, sock_r = os.path.join(pasta, "run", "fala.sock"), os.path.join(pasta, "run", "fala-reserva.sock")
    vllm = VLLMFalso()
    vllm.roteiro = [resp_texto(TEXTO_E2E) for _ in range(64)]
    # ~4x o tempo real: 0,2 s de áudio a cada 50 ms (dá tempo de cancelar no meio).
    motor_p = MotorFalso(pedaco_amostras=4800, atraso_s=0.05)
    motor_r = MotorFalso(pedaco_amostras=4800, atraso_s=0.05)
    srv_p = ServidorFala(ConfigFala(papel="principal", socket=sock_p, motor="falso"), motor_p)
    srv_r = ServidorFala(ConfigFala(papel="reserva", socket=sock_r, motor="falso"), motor_r)
    await srv_p.iniciar()
    await srv_r.iniciar()
    cfg = Config(vllm_url=vllm.url, modelo="lora-teste", backend_url=url, agente_token=token, heartbeat_s=0.5,
                 saude_modelo_s=0.5, fala_habilitado=True, fala_socket=sock_p, fala_socket_reserva=sock_r,
                 fala_saude_s=1.0)
    agente = Agente(cfg, contrato_padrao())
    tarefa = asyncio.get_running_loop().create_task(agente.rodar())
    try:
        await asyncio.wait_for(agente.pronto.wait(), 20)
        if "fala" not in agente.recursos:
            _escrever({"pronto": False, "recursos": sorted(agente.recursos)})
            return 1
        _escrever({"pronto": True})
        loop = asyncio.get_running_loop()
        while True:
            linha = await loop.run_in_executor(None, sys.stdin.readline)
            cmd = linha.strip()
            if cmd == "stats":
                _escrever({"stats": {"principal": _stats(srv_p, motor_p), "reserva": _stats(srv_r, motor_r),
                                     "falas_no_agente": len(agente._falas)}})  # noqa: SLF001
            elif cmd in ("sair", ""):
                return 0
    finally:
        agente.parar()
        try:
            await asyncio.wait_for(tarefa, 5)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
        await srv_p.encerrar()
        await srv_r.encerrar()
        vllm.fechar()
        shutil.rmtree(pasta, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
