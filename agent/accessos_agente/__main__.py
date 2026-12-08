"""Linha de comando do agente (rode de dentro de agent/).

    python3 -m accessos_agente servir               # serviço: conecta em ASSISTANT_BACKEND_URL/assistant
    python3 -m accessos_agente saude                # vLLM, modelo e hashes do contrato
    python3 -m accessos_agente perguntar "Quantas vezes a placa RVK3B17 passou hoje?" [--usuario operador]
    python3 -m accessos_agente conversar            # vários turnos no terminal, backend simulado

`servir` precisa do venv-agente (python-socketio); os outros usam só a biblioteca
padrão. A configuração vem do ambiente (deploy/.env, carregado por
deploy/nativo/subir_agente.sh).

Códigos de saída de `servir`: 0 parado normalmente; 2 configuração inválida;
3 hello recusado pelo backend (ex.: CONTRATO_DIVERGENTE: não adianta reconectar).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from . import VERSAO_AGENTE
from .cliente_vllm import ClienteVLLM
from .config import Config
from .contrato import ContextoSessao, contrato_padrao
from .ajuda import ContextoAjuda
from .executor import ExecutorSimulado, com_ajuda
from .orquestrador import Eventos, responder_pergunta


def _contexto_simulado(executor: ExecutorSimulado, agora: str = None) -> ContextoSessao:
    m = executor.backend.m
    u = m.usuarios[executor.usuario]
    return ContextoSessao(agora=agora or m.agora.isoformat(), site=m.sites[u.site_ativo].nome,
                          usuario_nome=u.nome, usuario_papel=u.papel)


def _imprimir_ferramenta(nome, fase, info):
    if fase == "fim":
        print(f"\n  [{nome}: {json.dumps({k: v for k, v in info.items() if k != 'chamada_id'}, ensure_ascii=False)}]",
              file=sys.stderr, flush=True)


def _servir(cfg: Config, contrato) -> int:
    import asyncio
    import signal

    from .transporte import Agente, sessao_http_com_ca

    if not cfg.backend_url or not cfg.backend_url.startswith(("ws://", "wss://", "http://", "https://")):
        print("[FALHA] ASSISTANT_BACKEND_URL ausente ou inválida (ws://, wss://, http:// ou https://).", file=sys.stderr)
        return 2
    if len(cfg.agente_token) < 32:
        print("[FALHA] ASSISTANT_AGENT_TOKEN ausente ou curto (>= 32 caracteres; openssl rand -base64 32).",
              file=sys.stderr)
        return 2
    url = cfg.backend_url
    if url.startswith("ws://"):
        url = "http://" + url[5:]
    elif url.startswith("wss://"):
        url = "https://" + url[6:]
    if url.startswith("http://") and not url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]")):
        logging.getLogger("accessos_agente").warning("backend sem TLS fora do loopback: use wss:// em produção")
    cfg = Config(**{**cfg.__dict__, "backend_url": url})

    async def principal() -> int:
        sessao = sessao_http_com_ca(cfg.tls_ca_file) if cfg.tls_ca_file else None
        agente = Agente(cfg, contrato, http_session=sessao)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, agente.parar)
        try:
            return await agente.rodar()
        finally:
            if sessao is not None:
                await sessao.close()

    logging.getLogger("accessos_agente").info(
        "agente %s | modelo %s em %s | contrato %s | concorrência %d", VERSAO_AGENTE, cfg.modelo, cfg.vllm_url,
        contrato.versao, cfg.concorrencia)
    return asyncio.run(principal())


def main() -> int:
    ap = argparse.ArgumentParser(prog="python3 -m accessos_agente", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("servir", help="serviço conectado ao backend (namespace /assistant)")
    sub.add_parser("saude", help="confere vLLM, modelo e contrato")
    p = sub.add_parser("perguntar", help="uma pergunta contra o backend simulado")
    p.add_argument("pergunta")
    p.add_argument("--usuario", default="operador")
    p.add_argument("--agora", help="ISO-8601 com fuso (padrão: agora do mundo simulado)")
    p.add_argument("--rota", help="tela aberta para consultar_ajuda (ex.: /porteiro/planta)")
    p.add_argument("--layout", choices=("desktop", "celular"))
    c = sub.add_parser("conversar", help="conversa multi-turno contra o backend simulado")
    c.add_argument("--usuario", default="operador")
    a = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stdout)
    for ruidoso in ("socketio", "engineio", "aiohttp"):
        logging.getLogger(ruidoso).setLevel(logging.WARNING)
    try:
        cfg = Config.do_ambiente()
    except ValueError as e:
        print(f"[FALHA] configuração: {e}", file=sys.stderr)
        return 2
    contrato = contrato_padrao(cfg.shared_dir)

    if a.cmd == "servir":
        return _servir(cfg, contrato)

    cliente = ClienteVLLM.da_config(cfg)
    if a.cmd == "saude":
        s = cliente.saude()
        print(json.dumps({"agente": VERSAO_AGENTE, "contrato": contrato.hashes_hello(), "vllm": cfg.vllm_url, **s},
                         ensure_ascii=False, indent=2))
        return 0 if s["pronto"] else 1

    simulado = ExecutorSimulado(a.usuario, getattr(a, "agora", None))
    ctx = _contexto_simulado(simulado, getattr(a, "agora", None))
    site = simulado.backend.m.sites[simulado.backend.m.usuarios[simulado.usuario].site_ativo]
    ajuda = ContextoAjuda(site={"id": site.id, "nome": site.nome}, rota=getattr(a, "rota", None),
                          layout=getattr(a, "layout", None), base_url=cfg.wiki_base_url, dominio=cfg.apps_dominio)
    executor = com_ajuda(simulado, cfg.shared_dir, contrato, ajuda)
    eventos = Eventos(ao_delta=lambda t: print(t, end="", flush=True),
                      ao_descartar=lambda: print("\n[descartado]", file=sys.stderr),
                      ao_ferramenta=_imprimir_ferramenta)
    kw = dict(cfg=cfg, contrato=contrato, cliente=cliente, eventos=eventos)

    if a.cmd == "perguntar":
        r = responder_pergunta(a.pergunta, ctx, executor, **kw)
        print()
        print(f"[{'ok' if r.ok else r.erro['codigo']}] {r.passos} passo(s), {len(r.chamadas)} ferramenta(s), "
              f"{r.duracao_s:.1f}s, 1º texto final em {r.ttft_final_s or 0:.1f}s | fontes={r.fontes} | "
              f"link={r.link_tela} | wiki={r.link_ajuda}", file=sys.stderr)
        return 0 if r.ok else 1

    historico = []
    print(f"Conversa com {cfg.modelo} (backend simulado, {ctx.site}, {ctx.usuario()}). Linha vazia encerra.")
    while True:
        try:
            pergunta = input("\n> ").strip()
        except EOFError:
            break
        if not pergunta:
            break
        simulado.chamadas.clear()
        r = responder_pergunta(pergunta, ctx, executor, historico=historico, **kw)
        print(f"\n[{'ok' if r.ok else r.erro['codigo']} | {r.duracao_s:.1f}s]", file=sys.stderr)
        if r.ok:
            historico += r.mensagens_turno
    return 0


if __name__ == "__main__":
    sys.exit(main())
