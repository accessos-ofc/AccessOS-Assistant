#!/usr/bin/env python3
"""Compara dois relatórios de run_eval.py (ex.: base x lora) e mostra os deltas.

    python3 eval/compare.py eval/results/base.json eval/results/lora.json
    python3 eval/compare.py eval/results/base.json eval/results/lora.json --saida eval/results/base_vs_lora.md

Delta = B - A. A coluna "efeito" diz se a mudança é melhora ou piora (para
alucinação, erros, latência e tokens, menor é melhor). Só biblioteca padrão.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_eval import ROTULOS, fmt_val  # noqa: E402

MENOR_MELHOR = {"tool_call_em_texto", "alucinacao_pct", "alucinacoes_total", "com_pensamento", "erros_api",
                "estouro_passos", "latencia_req_p50_s", "latencia_req_p95_s", "latencia_questao_p50_s",
                "latencia_questao_p95_s", "tokens_prefixo_p50", "tokens_prompt_media", "tokens_saida_media"}
NEUTRAS = {"tokens_prefixo_p50", "tokens_prompt_media"}
CAMPOS_CATEGORIA = [("aprovadas_pct", "Aprovadas %"), ("ferramenta_ok_pct", "Ferramenta %"),
                    ("argumentos_ok_pct", "Argumentos %"), ("fatos_ok_pct", "Fatos %"),
                    ("comportamento_ok_pct", "Comportamento %"), ("alucinacao_pct", "Alucinação % (menor é melhor)")]


def delta(a, b):
    if a is None or b is None:
        return None
    return round(b - a, 3)


def efeito(chave, d) -> str:
    if d is None or d == 0 or chave in NEUTRAS:
        return ""
    melhor = d < 0 if chave in MENOR_MELHOR else d > 0
    return "melhora" if melhor else "piora"


def fmt_delta(d) -> str:
    return "—" if d is None else (f"+{d:g}" if d > 0 else f"{d:g}")


def comparar(a: dict, b: dict) -> str:
    ra, rb = a["resumo"], b["resumo"]
    linhas = [f"# Comparação: {a['rotulo']} (A) x {b['rotulo']} (B)", "",
              f"- A: `{a['config']['modelo']}` ({a['inicio']})",
              f"- B: `{b['config']['modelo']}` ({b['inicio']})"]
    if a.get("questoes_sha256") != b.get("questoes_sha256"):
        linhas.append("- **Atenção:** os dois relatórios usaram arquivos de perguntas diferentes; "
                      "compare só as perguntas em comum.")
    if ra["questoes"] != rb["questoes"]:
        linhas.append(f"- **Atenção:** número de perguntas diferente ({ra['questoes']} x {rb['questoes']}).")
    linhas += ["", "## Métricas gerais", "", "| Métrica | A | B | Δ (B−A) | Efeito |", "| --- | --- | --- | --- | --- |"]
    for k, rot in ROTULOS:
        d = delta(ra.get(k), rb.get(k))
        linhas.append(f"| {rot} | {fmt_val(ra.get(k))} | {fmt_val(rb.get(k))} | {fmt_delta(d)} | {efeito(k, d)} |")

    ca, cb = a["por_categoria"], b["por_categoria"]
    cats = sorted(set(ca) | set(cb))
    linhas += ["", "## Por categoria (Δ = B − A, em pontos percentuais)", "",
               "| Categoria | N | Aprovadas A | Aprovadas B | Δ aprovadas | "
               + " | ".join(f"Δ {r}" for k, r in CAMPOS_CATEGORIA[1:]) + " |",
               "| --- | --- | --- | --- | --- | " + " | ".join("---" for _ in CAMPOS_CATEGORIA[1:]) + " |"]
    for c in cats:
        x, y = ca.get(c, {}), cb.get(c, {})
        cel = [fmt_delta(delta(x.get(k), y.get(k))) for k, _ in CAMPOS_CATEGORIA[1:]]
        linhas.append(f"| {c} | {y.get('questoes', x.get('questoes', '—'))} | {fmt_val(x.get('aprovadas_pct'))} | "
                      f"{fmt_val(y.get('aprovadas_pct'))} | {fmt_delta(delta(x.get('aprovadas_pct'), y.get('aprovadas_pct')))} | "
                      + " | ".join(cel) + " |")

    qa = {q["id"]: q for q in a["questoes_resultado"]}
    qb = {q["id"]: q for q in b["questoes_resultado"]}
    comuns = sorted(set(qa) & set(qb))
    ganhou = [i for i in comuns if not qa[i]["passou"] and qb[i]["passou"]]
    perdeu = [i for i in comuns if qa[i]["passou"] and not qb[i]["passou"]]
    linhas += ["", f"## Perguntas que passaram a ser aprovadas em B ({len(ganhou)})", ""]
    linhas += [f"- {i} ({qb[i]['categoria']}) {qb[i]['pergunta']}" for i in ganhou] or ["Nenhuma."]
    linhas += ["", f"## Perguntas que passaram a ser reprovadas em B ({len(perdeu)})", ""]
    for i in perdeu:
        linhas.append(f"- {i} ({qb[i]['categoria']}) {qb[i]['pergunta']}")
        for f in qb[i]["falhas"][:4]:
            linhas.append(f"  - {f}")
    if not perdeu:
        linhas.append("Nenhuma.")
    return "\n".join(linhas) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("a", help="relatório A (ex.: results/base.json)")
    ap.add_argument("b", help="relatório B (ex.: results/lora.json)")
    ap.add_argument("--saida", help="grava o markdown neste arquivo (além de imprimir)")
    args = ap.parse_args()
    a = json.loads(Path(args.a).read_text(encoding="utf-8"))
    b = json.loads(Path(args.b).read_text(encoding="utf-8"))
    md = comparar(a, b)
    print(md)
    if args.saida:
        Path(args.saida).write_text(md, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
