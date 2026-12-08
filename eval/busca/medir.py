#!/usr/bin/env python3
"""Benchmark da busca da ajuda, sem LLM: recall@3 sobre consultas.jsonl (meta ≥ 90%).

Cada linha: {"pergunta", "esperados": [ids aceitos]}. Conta acerto quando algum id esperado está
entre os 3 itens de `consultar_ajuda`; `esperados: []` exige `total == 0`.

    python3 eval/busca/medir.py [--corpus shared/ajuda] [-v]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "agent"))

from accessos_agente.ajuda.corpus import CorpusAjuda  # noqa: E402
from accessos_agente.ajuda.ferramenta import ContextoAjuda, executar  # noqa: E402

META = 0.90


def medir(corpus_dir: Path, consultas: Path, verboso: bool = False) -> dict:
    corpus = CorpusAjuda.carregar(corpus_dir)
    tools = json.loads((RAIZ / "shared" / "tools.json").read_text(encoding="utf-8"))
    params = next(t["function"]["parameters"] for t in tools if t["function"]["name"] == "consultar_ajuda")
    ctx = ContextoAjuda(site={"id": 1, "nome": "Site"})
    acertos, falhas = 0, []
    linhas = [json.loads(l) for l in consultas.read_text(encoding="utf-8").splitlines() if l.strip()]
    for c in linhas:
        r = executar(json.dumps({"pergunta": c["pergunta"]}, ensure_ascii=False), ctx, corpus, params)
        ids = [i["id"] for i in r.get("itens", [])]
        ok = (r.get("total") == 0) if not c["esperados"] else any(e in ids for e in c["esperados"])
        acertos += ok
        if not ok:
            falhas.append({"pergunta": c["pergunta"], "esperados": c["esperados"], "obtidos": ids})
        if verboso:
            print(("ok  " if ok else "FALHA ") + c["pergunta"], ids)
    return {"consultas": len(linhas), "acertos": acertos, "recall_at_3": acertos / max(1, len(linhas)),
            "falhas": falhas}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", type=Path, default=RAIZ / "shared" / "ajuda")
    ap.add_argument("--consultas", type=Path, default=Path(__file__).with_name("consultas.jsonl"))
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    m = medir(a.corpus, a.consultas, a.v)
    print(json.dumps({k: v for k, v in m.items() if k != "falhas"}, ensure_ascii=False))
    for f in m["falhas"]:
        print("falha:", json.dumps(f, ensure_ascii=False))
    return 0 if m["recall_at_3"] >= META else 1


if __name__ == "__main__":
    sys.exit(main())
