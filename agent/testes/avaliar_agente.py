"""Roda as 147 perguntas de eval/questions.jsonl pelo CAMINHO COMPLETO do agente e pontua
com as mesmas funções de eval/run_eval.py:

    backend falso (Socket.IO, /assistant) → assistant:pergunta → agente (transporte + orquestrador)
    → vLLM real → assistant:tool:call → eval/mock_backend → assistant:tool:result → deltas → assistant:resposta

Prova que o agente reproduz o eval direto do mesmo adaptador (lora-v2: 91,2% aprovadas)
e mede latência ponta a ponta e tempo até o 1º delta visto pelo backend.

    cd agent && /srv/dados/accessos-assistant/venvs/venv-agente/bin/python testes/avaliar_agente.py \\
        --rotulo agente-v2 [--limite 20]

Saída: eval/results/<rotulo>.md e .json (fora do Git).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
sys.path.insert(0, str(AQUI.parent))
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(RAIZ / "eval"))

import run_eval as RE  # noqa: E402
from mock_backend import erros_de_argumentos  # noqa: E402

from accessos_agente.config import Config  # noqa: E402
from accessos_agente.contrato import ContextoSessao, contrato_padrao  # noqa: E402
from accessos_agente.transporte import Agente  # noqa: E402
from backend_falso import BackendFalso  # noqa: E402


def _ex(q, r, hist, sistema, dur):
    """Monta o 'ex' de run_eval.pontuar a partir do registro do backend falso."""
    chamadas, msgs_turno = [], [{"role": "user", "content": q["pergunta"]}]
    for c in r.chamadas:
        bruto = c["argumentos"]
        try:
            args = json.loads(bruto) if bruto.strip() else {}
            problema = None if isinstance(args, dict) else "argumentos não são objeto JSON"
            if problema:
                args = None
        except json.JSONDecodeError as e:
            args, problema = None, f"JSON inválido: {e.msg}"
        if args is not None:
            errs = erros_de_argumentos(c["nome"], args)
            problema = "; ".join(errs[:3]) if errs else None
        res = c["resultado"]
        chamadas.append({"nome": c["nome"], "argumentos_brutos": bruto, "argumentos": args, "valida": problema is None,
                         "problema": problema, "passo": 0,
                         "resultado": {"erro": res["erro"]["codigo"]} if "erro" in res else
                         {"total": res.get("total"), "fonte": res.get("fonte")}})
        msgs_turno.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": c["callId"], "type": "function", "function": {"name": c["nome"], "arguments": bruto}}]})
        msgs_turno.append({"role": "tool", "tool_call_id": c["callId"], "content": RE.compacto(res)})
    texto = r.resposta["texto"] if r.resposta else None
    if texto:
        msgs_turno.append({"role": "assistant", "content": texto})
    erro = r.erro["codigo"] if r.erro else None
    return {"mensagens": [{"role": "system", "content": sistema}] + hist + msgs_turno, "chamadas": chamadas,
            "resposta": texto, "erro_api": None if erro in (None, "LIMITE_PASSOS", "RESPOSTA_INVALIDA") else erro,
            "pensamento": False, "tool_call_em_texto": erro == "RESPOSTA_INVALIDA", "latencias": [],
            "latencia_total": dur, "uso": {"prompt_tokens": 0, "completion_tokens": 0, "prompt_primeira": None},
            "estourou_passos": erro == "LIMITE_PASSOS"}


def _ajuda_da_questao(q: dict, u) -> dict:
    """`assistant:pergunta.ajuda` da questão (rodada 4): tela da questão e o menu do usuário simulado,
    quando o mundo do eval tiver os menus (`menu_desktop`/`menu_celular`); sem menu, tudo disponível."""
    tela = q.get("tela") or {}
    layout = tela.get("layout")
    menu = getattr(u, "menu_celular" if layout == "celular" else "menu_desktop", None)
    return {"rota": tela.get("rota"), "layout": layout, "menu": list(menu) if menu is not None else None}


async def principal(a) -> int:
    cfg = Config.do_ambiente()
    contrato = contrato_padrao(cfg.shared_dir)
    token = secrets.token_urlsafe(32)
    caminho_q = Path(a.questoes)
    questoes = RE.carregar_questoes(caminho_q)
    if a.limite:
        questoes = questoes[: a.limite]
    inicio = datetime.now(RE.FUSO).replace(microsecond=0).isoformat()
    async with BackendFalso(token) as b:
        cfg = Config(**{**cfg.__dict__, "backend_url": b.url, "agente_token": token, "concorrencia": 1})
        agente = Agente(cfg, contrato)
        tarefa = asyncio.get_running_loop().create_task(agente.rodar())
        await asyncio.wait_for(b.agente_pronto.wait(), 30)
        print(f"[INFO] {len(questoes)} perguntas pelo caminho completo | modelo={cfg.modelo} | "
              f"contrato={contrato.versao}", flush=True)
        resultados, primeiros, seq_erros, stream_ok = [], [], 0, []
        m = b.backend.m
        for q in questoes:
            u = m.usuarios[q.get("usuario", "operador")]
            hist = RE.montar_historico(q, b.backend, True)
            t0 = time.monotonic()
            r = await b.perguntar(hist + [{"role": "user", "content": q["pergunta"]}],
                                  usuario=q.get("usuario", "operador"), agora=q["agora"],
                                  ferramentas=q.get("ferramentas"), ajuda=_ajuda_da_questao(q, u))
            dur = time.monotonic() - t0
            sistema = contrato.prompt_sistema(ContextoSessao(agora=q["agora"], site=m.sites[u.site_ativo].nome,
                                                             usuario_nome=u.nome, usuario_papel=u.papel))
            res = RE.pontuar(q, _ex(q, r, hist, sistema, dur), b.backend)
            res["primeiro_delta_s"] = r.primeiro_delta_s
            res["erro_agente"] = r.erro
            seq_erros += r.seq_erros
            if r.primeiro_delta_s is not None:
                primeiros.append(r.primeiro_delta_s)
            if r.resposta:
                stream_ok.append(r.texto_deltas == r.resposta["texto"])
            resultados.append(res)
            print(f"  {q['id']} {'ok ' if res['passou'] else 'X  '} {q['categoria']:24s} {dur:.1f}s "
                  f"{len(r.chamadas)} chamada(s) 1º delta={r.primeiro_delta_s or 0:.1f}s"
                  f"{'' if not r.erro else ' erro=' + str(r.erro.get('codigo'))}", flush=True)
        agente.parar()
        await asyncio.wait_for(tarefa, 10)

    dados = {
        "versao": RE.VERSAO, "rotulo": a.rotulo, "inicio": inicio,
        "fim": datetime.now(RE.FUSO).replace(microsecond=0).isoformat(),
        "config": {"modelo": cfg.modelo, "url": cfg.vllm_url, "max_passos": cfg.max_passos, "paralelo": 1,
                   "temperatura": cfg.temperatura, "max_tokens": cfg.max_tokens, "questoes": caminho_q.name,
                   "chat_template_kwargs": True, "via": "backend falso Socket.IO → agente (transporte) → vLLM",
                   "contrato": contrato.hashes_hello()},
        "questoes_sha256": hashlib.sha256(caminho_q.read_bytes()).hexdigest(),
        "resumo": RE.agregar(resultados), "por_categoria": RE.por_categoria(resultados),
        "agente": {"primeiro_delta_p50_s": RE.percentil(primeiros, 50), "primeiro_delta_p95_s": RE.percentil(primeiros, 95),
                   "deltas_iguais_a_resposta_pct": round(100 * sum(stream_ok) / len(stream_ok), 1) if stream_ok else None,
                   "erros_de_seq": seq_erros,
                   "erros": sorted({json.dumps(x["erro_agente"]) for x in resultados if x["erro_agente"]})},
        "gabarito_problemas": None, "questoes_resultado": resultados,
    }
    saida = Path(a.saida)
    saida.mkdir(parents=True, exist_ok=True)
    (saida / f"{a.rotulo}.json").write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    (saida / f"{a.rotulo}.md").write_text(RE.relatorio_md(dados), encoding="utf-8")
    r = dados["resumo"]
    print(f"[INFO] aprovadas {r['aprovadas_pct']}% | ferramenta {r['ferramenta_ok_pct']}% | argumentos "
          f"{r['argumentos_ok_pct']}% | fatos {r['fatos_ok_pct']}% | alucinação {r['alucinacao_pct']}%")
    print(f"[INFO] agente: {json.dumps(dados['agente'], ensure_ascii=False)}")
    print(f"[INFO] relatório: {saida / (a.rotulo + '.md')}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rotulo", required=True)
    ap.add_argument("--limite", type=int, default=0)
    ap.add_argument("--questoes", default=str(RAIZ / "eval" / "questions.jsonl"))
    ap.add_argument("--saida", default=str(RAIZ / "eval" / "results"))
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    return asyncio.run(principal(a))


if __name__ == "__main__":
    sys.exit(main())
