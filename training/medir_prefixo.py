#!/usr/bin/env python3
"""Mede o prefixo fixo (system prompt + ferramentas) do contrato em shared/.

Uso:
    python3 training/medir_prefixo.py                 # aproximação, só biblioteca padrão
    python3 training/medir_prefixo.py --tokenizador /caminho/do/modelo   # tokens reais (transformers)

A aproximação segue a do PLANO_RODADA4.md §2.2: o chat template renderiza cada
ferramenta com `tojson` (separadores ", " e ": "), uma por linha, mais ~450
caracteres fixos do template; tokens ~ caracteres / 3,5. O valor oficial para o
portão da §2.5 continua sendo o `prefixo_system_tools_tokens` de
`training/run_train.sh tokens`.

Além da lista inteira, mede três perfis realistas (§2.4): a lista filtrada que o
backend manda em `assistant:pergunta.ferramentas`, sempre na ordem de tools.json.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
SHARED = RAIZ / "shared"
SOBRA_TEMPLATE = 450  # instruções fixas de ferramentas do chat template (aprox.)
CHARS_POR_TOKEN = 3.5
TETO_TOKENS = 13_500  # portão da §2.5 (lista inteira)

# Perfis = ferramentas que o usuário NÃO recebe; a lista vem de tools.json na ordem canônica.
PERFIS = {
    "condomínio com câmeras e alarmes, sem RTLS": {"rastreamento"},
    "logística com RTLS, sem agenda, encomendas e comunicados": {"agenda", "encomendas", "comunicados"},
    "condomínio sem câmeras, alarmes, RTLS e estacionamento": {
        "observacoes_lpr", "contar_observacoes_lpr", "eventos_camera", "alarmes", "rastreamento", "estacionamento"},
}


def tojson(x) -> str:
    return json.dumps(x, ensure_ascii=False)


def prompt_preenchido() -> str:
    texto = (SHARED / "system_prompt.md").read_text(encoding="utf-8")
    exemplo = {
        "{{agora}}": "2026-12-08T15:40:00-03:00 (terça-feira)",
        "{{timezone}}": "America/Sao_Paulo",
        "{{site}}": "Residencial Exemplo (id 1)",
        "{{usuario}}": "Operador Exemplo",
    }
    for k, v in exemplo.items():
        texto = texto.replace(k, v)
    return texto


def medir_aprox(ferramentas: list, prompt: str) -> tuple[int, int, int]:
    chars_tools = sum(len(tojson(t)) + 1 for t in ferramentas)  # + "\n" entre ferramentas
    total = chars_tools + len(prompt) + SOBRA_TEMPLATE
    return chars_tools, total, round(total / CHARS_POR_TOKEN)


def medir_real(tokenizador, ferramentas: list, prompt: str) -> int:
    mensagens = [{"role": "system", "content": prompt}]
    ids = tokenizador.apply_chat_template(mensagens, tools=ferramentas, tokenize=True, add_generation_prompt=False)
    return len(ids)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tokenizador", help="caminho/nome do modelo para contar tokens reais com o chat template")
    args = ap.parse_args()

    ferramentas = json.loads((SHARED / "tools.json").read_text(encoding="utf-8"))
    nomes = [t["function"]["name"] for t in ferramentas]
    prompt = prompt_preenchido()
    tok = None
    if args.tokenizador:
        from transformers import AutoTokenizer  # import tardio: dependência opcional

        tok = AutoTokenizer.from_pretrained(args.tokenizador)

    print(f"shared/tools.json: {len(ferramentas)} ferramentas; system_prompt.md: {len(prompt)} caracteres (preenchido)")
    print()
    print("por ferramenta (tojson, caracteres e ~tokens):")
    for t in ferramentas:
        n = len(tojson(t))
        print(f"  {t['function']['name']:24s} {n:6d} {round(n / CHARS_POR_TOKEN):6d}")
    print()
    cab = f"{'perfil':58s} {'ferr.':>5s} {'tools':>7s} {'prefixo':>8s} {'~tokens':>8s}"
    if tok is not None:
        cab += f" {'tokens':>8s}"
    print(cab)
    perfis = [("lista inteira", set())] + list(PERFIS.items())
    for nome, fora in perfis:
        desconhecidas = fora - set(nomes)
        if desconhecidas:
            raise SystemExit(f"perfil '{nome}' cita ferramentas fora do contrato: {sorted(desconhecidas)}")
        lista = [t for t in ferramentas if t["function"]["name"] not in fora]
        chars_tools, total, aprox = medir_aprox(lista, prompt)
        linha = f"{nome:58s} {len(lista):5d} {chars_tools:7d} {total:8d} {aprox:8d}"
        if tok is not None:
            linha += f" {medir_real(tok, lista, prompt):8d}"
        print(linha)
    _, _, aprox_total = medir_aprox(ferramentas, prompt)
    print()
    situacao = "dentro" if aprox_total <= TETO_TOKENS else "ACIMA"
    print(f"lista inteira ~{aprox_total} tokens: {situacao} do teto de {TETO_TOKENS} (aproximação; confirmar com run_train.sh tokens)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
