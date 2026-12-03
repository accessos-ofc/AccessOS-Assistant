"""Linha de comando do backend simulado (rode dentro de eval/).

    python3 -m mock_backend servir [--porta 8100] [--verboso]
    python3 -m mock_backend executar <ferramenta> '<json dos argumentos>' [--usuario operador]
    python3 -m mock_backend estatisticas
"""

from __future__ import annotations

import argparse
import json

from .ferramentas import executar
from .mundo import mundo_padrao
from .servidor import servir


def main() -> None:
    ap = argparse.ArgumentParser(prog="python3 -m mock_backend", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("servir", help="sobe o servidor HTTP em 127.0.0.1")
    s.add_argument("--porta", type=int, default=8100)
    s.add_argument("--verboso", action="store_true")
    e = sub.add_parser("executar", help="executa uma ferramenta e imprime o JSON")
    e.add_argument("ferramenta")
    e.add_argument("argumentos", nargs="?", default="{}")
    e.add_argument("--usuario", default="operador")
    sub.add_parser("estatisticas", help="tamanho do mundo simulado")
    a = ap.parse_args()
    if a.cmd == "servir":
        servir(a.porta, a.verboso)
    elif a.cmd == "executar":
        print(json.dumps(executar(a.ferramenta, a.argumentos, a.usuario, validar_saida=True),
                         ensure_ascii=False, indent=2))
    else:
        m = mundo_padrao()
        print(json.dumps({"agora": m.agora.isoformat(), **m.estatisticas()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
