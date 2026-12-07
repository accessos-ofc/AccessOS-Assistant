#!/usr/bin/env python3
"""Sonda rápida de roteamento: roda perguntas livres (sem gabarito) no modelo servido com o backend
simulado e imprime, para cada uma, as chamadas de ferramenta, os totais e a resposta final.

    python3 eval/sondar.py eval/sondas/velocidade.jsonl --modelo accessos-lora-v2 [--saida x.json]

Não pontua: serve para inspecionar à mão perguntas novas antes de virarem dataset ou questões do eval.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

from mock_backend import Backend, mundo_padrao  # noqa: E402
from mock_backend import carregar_tools  # noqa: E402
from run_eval import RAIZ, ClienteOpenAI, rodar_questao  # noqa: E402

AGORA_PADRAO = "2026-11-26T15:40:00-03:00"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sondas")
    ap.add_argument("--url", default=os.environ.get("ACCESSOS_EVAL_URL", "http://127.0.0.1:8000/v1"))
    ap.add_argument("--modelo", default=os.environ.get("VLLM_SERVED_MODEL_NAME", "accessos-assistant"))
    ap.add_argument("--api-key", default=os.environ.get("VLLM_API_KEY", ""))
    ap.add_argument("--max-passos", type=int, default=6)
    ap.add_argument("--saida", help="grava as conversas completas neste JSON")
    a = ap.parse_args()

    ferramentas = carregar_tools()
    prompt = (RAIZ / "shared" / "system_prompt.md").read_text(encoding="utf-8")
    backend = Backend(mundo_padrao())
    cliente = ClienteOpenAI(a.url, a.modelo, a.api_key)
    saida = []
    for linha in Path(a.sondas).read_text(encoding="utf-8").splitlines():
        if not linha.strip():
            continue
        q = json.loads(linha)
        q.setdefault("agora", AGORA_PADRAO)
        q.setdefault("usuario", "operador")
        ex = rodar_questao(q, cliente, backend, ferramentas, prompt, a.max_passos, validar=True)
        print(f"\n=== {q['id']}: {q['pergunta']}")
        print(f"    esperado: {q.get('esperado', '-')}")
        for c in ex["chamadas"]:
            res = c["resultado"]
            print(f"    -> {c['nome']} {c['argumentos_brutos']}  => {json.dumps(res, ensure_ascii=False)}"
                  + ("" if c["valida"] else f"  [INVÁLIDA: {c['problema']}]"))
        if ex["erro_api"]:
            print(f"    ERRO API: {ex['erro_api']}")
        print("    resposta: " + (ex["resposta"] or "(sem resposta)").replace("\n", "\n              "))
        saida.append({"questao": q, "chamadas": ex["chamadas"], "resposta": ex["resposta"],
                      "mensagens": ex["mensagens"]})
    if a.saida:
        Path(a.saida).write_text(json.dumps(saida, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
