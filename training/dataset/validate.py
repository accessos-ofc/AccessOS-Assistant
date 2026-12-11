#!/usr/bin/env python3
"""Valida arquivos JSONL de conversas contra o contrato em shared/.

Para cada linha confere:
- JSON válido com "messages"; "ferramentas", se presente, é uma lista de nomes do
  contrato na ordem canônica, com resolver_entidade e consultar_ajuda, e contém
  toda ferramenta chamada; "tools", se presente, é shared/tools.json filtrado por
  "ferramentas" (ou inteiro, sem o campo);
- papéis e ordem: system (opcional, só no início) -> user -> [assistant com
  tool_calls -> um tool por chamada, na mesma ordem]* -> assistant final, e
  assim por diante nos turnos seguintes; a conversa termina com assistant sem
  tool_calls;
- placeholders {{...}} do system prompt preenchidos;
- nome da ferramenta existe; `arguments` é JSON de objeto e passa no JSON
  Schema da ferramenta (tools.json);
- conteúdo de cada mensagem tool é JSON e passa em tool_results.schema.json,
  com `ferramenta` igual à chamada;
- nenhuma resposta traz bloco <think>;
- cobertura de parâmetros: em conjuntos com 4.000+ linhas, cada parâmetro e
  cada valor de enum de tools.json (exceto padrões documentados), além de
  truncado=true nas ferramentas de lista, situacao=BLOCKED, fora_do_turno=true e
  os sinais da rodada 4 (SINAIS_R4, tipos de alerta RTLS, lista inteira/filtrada),
  precisa aparecer pelo menos COBERTURA_MINIMA vezes (--sem-cobertura desliga);
- rodada 5: em conjuntos com 15.000+ linhas, cada bloco fraco da avaliação tem
  pelo menos 2x a contagem do v4 e o núcleo pelo menos a do v4 (--sem-cotas
  desliga); nenhuma resposta com CPF completo; exemplos de privacidade sem
  consultar_pessoas depois do pedido e sem "senha é/e"; no máximo 0,2% de
  exemplos com número/hora/data/placa sem fonte segundo o verificador da
  avaliação (eval/run_eval.py) (--sem-rodada5 desliga).

Usa o pacote `jsonschema` (com FormatChecker) quando ele está instalado e
SEMPRE usa também o validador mínimo de schema_mini.py (só biblioteca padrão).

Uso:
    python3 validate.py ../data/train.jsonl ../data/valid.jsonl
    python3 validate.py --max-erros 50 arquivo.jsonl
Saída: resumo em JSON no stdout; código 1 se houver qualquer erro.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

from schema_mini import Validador  # noqa: E402

try:  # opcional
    import jsonschema
    from jsonschema import Draft202012Validator, FormatChecker
except Exception:  # pragma: no cover - ambiente sem o pacote
    jsonschema = None

PAPEIS = {"system", "user", "assistant", "tool"}
RE_PLACEHOLDER = re.compile(r"\{\{\s*\w+\s*\}\}")


class Validacao:
    def __init__(self, shared: Path):
        self.tools = json.loads((shared / "tools.json").read_text(encoding="utf-8"))
        self.schema_res = json.loads((shared / "tool_results.schema.json").read_text(encoding="utf-8"))
        self.mini_args = {t["function"]["name"]: Validador(t["function"]["parameters"]) for t in self.tools}
        self.mini_res = Validador(self.schema_res)
        self.js_args = {}
        self.js_res = None
        if jsonschema is not None:
            fc = FormatChecker()
            for t in self.tools:
                Draft202012Validator.check_schema(t["function"]["parameters"])
                self.js_args[t["function"]["name"]] = Draft202012Validator(t["function"]["parameters"], format_checker=fc)
            Draft202012Validator.check_schema(self.schema_res)
            self.js_res = Draft202012Validator(self.schema_res, format_checker=fc)

    # ------------------------------------------------------------------
    def erros_args(self, nome: str, args) -> list[str]:
        if nome not in self.mini_args:
            return [f"ferramenta inexistente '{nome}'"]
        if not isinstance(args, dict):
            return ["arguments não é objeto JSON"]
        erros = [f"[mini] {e}" for e in self.mini_args[nome].erros(args)]
        if nome in self.js_args:
            erros += [f"[jsonschema] {e.json_path}: {e.message}" for e in self.js_args[nome].iter_errors(args)]
        return erros

    def erros_res(self, nome: str, res) -> list[str]:
        if not isinstance(res, dict):
            return ["resultado não é objeto JSON"]
        if "erro" in res:
            sub = self.schema_res["$defs"]["erro"]
        else:
            chave = f"resultado_{nome}_equipe" if nome == "resumo_turno" and res.get("modo") == "equipe" else f"resultado_{nome}"
            sub = self.schema_res["$defs"].get(chave)
        if sub is None:
            return [f"sem schema de resultado para '{nome}'"]
        erros = [f"[mini] {e}" for e in self.mini_res.erros(res, sub)]
        if res.get("ferramenta") != nome:
            erros.append(f"campo ferramenta='{res.get('ferramenta')}' difere da chamada '{nome}'")
        if not erros:
            erros += [f"[mini/raiz] {e}" for e in self.mini_res.erros(res)]
        if self.js_res is not None:
            erros += [f"[jsonschema] {e.json_path}: {e.message[:200]}" for e in self.js_res.iter_errors(res)]
        return erros

    # ------------------------------------------------------------------
    def linha(self, obj) -> tuple[list[str], Counter]:
        erros: list[str] = []
        cont: Counter = Counter()
        if not isinstance(obj, dict) or not isinstance(obj.get("messages"), list) or not obj["messages"]:
            return ["linha sem 'messages' (lista não vazia)"], cont
        nomes_contrato = [t["function"]["name"] for t in self.tools]
        lista = obj.get("ferramentas")
        if lista is None:
            esperadas = self.tools
        elif (not isinstance(lista, list) or len(set(lista)) != len(lista)
              or any(n not in nomes_contrato for n in lista)):
            erros.append("'ferramentas' deve ser lista sem repetição de nomes do contrato")
            esperadas, lista = self.tools, None
        else:
            if lista != [n for n in nomes_contrato if n in set(lista)]:
                erros.append("'ferramentas' fora da ordem canônica de shared/tools.json")
            faltam = [n for n in SEMPRE_NA_LISTA if n not in lista]
            if faltam:
                erros.append(f"'ferramentas' sem {faltam} (sempre na lista)")
            esperadas = [t for t in self.tools if t["function"]["name"] in set(lista)]
        if "tools" in obj and obj["tools"] != esperadas:
            erros.append("'tools' da linha difere de shared/tools.json filtrado por 'ferramentas' (contrato desatualizado?)")
        msgs = obj["messages"]
        pend: list[tuple[str, str]] = []  # (id, nome) aguardando mensagem tool
        anterior = None
        for i, m in enumerate(msgs):
            onde = f"messages[{i}]"
            papel = m.get("role") if isinstance(m, dict) else None
            if papel not in PAPEIS:
                erros.append(f"{onde}: papel inválido {papel!r}")
                continue
            cont[papel] += 1
            if papel == "system":
                if i != 0:
                    erros.append(f"{onde}: system fora do início")
                if not isinstance(m.get("content"), str) or not m["content"].strip():
                    erros.append(f"{onde}: system vazio")
                elif RE_PLACEHOLDER.search(m["content"]):
                    erros.append(f"{onde}: placeholder não preenchido {RE_PLACEHOLDER.search(m['content']).group(0)}")
            elif papel == "user":
                if pend:
                    erros.append(f"{onde}: user antes de responder tool_calls pendentes")
                    pend = []
                if anterior == "user":
                    erros.append(f"{onde}: duas mensagens user seguidas")
                if not isinstance(m.get("content"), str) or not m["content"].strip():
                    erros.append(f"{onde}: user vazio")
            elif papel == "assistant":
                if pend:
                    erros.append(f"{onde}: assistant antes de responder tool_calls pendentes")
                    pend = []
                if anterior in (None, "system"):
                    erros.append(f"{onde}: assistant antes de qualquer user")
                tcs = m.get("tool_calls")
                conteudo = m.get("content")
                if isinstance(conteudo, str) and "<think>" in conteudo:
                    erros.append(f"{onde}: resposta contém <think>")
                if tcs:
                    if not isinstance(tcs, list):
                        erros.append(f"{onde}: tool_calls não é lista")
                        continue
                    ids = set()
                    for j, tc in enumerate(tcs):
                        w = f"{onde}.tool_calls[{j}]"
                        fn = (tc or {}).get("function") or {}
                        nome = fn.get("name")
                        cid = (tc or {}).get("id")
                        if tc.get("type") != "function":
                            erros.append(f"{w}: type deve ser 'function'")
                        if not cid or cid in ids:
                            erros.append(f"{w}: id ausente ou repetido")
                        ids.add(cid)
                        cont[f"chamada:{nome}"] += 1
                        if lista is not None and nome not in lista:
                            erros.append(f"{w}: chama '{nome}', que não está em 'ferramentas'")
                        bruto = fn.get("arguments")
                        try:
                            args = json.loads(bruto) if isinstance(bruto, str) else bruto
                        except json.JSONDecodeError as e:
                            erros.append(f"{w}: arguments não é JSON ({e})")
                            continue
                        erros += [f"{w} {nome}: {e}" for e in self.erros_args(nome, args)]
                        pend.append((cid, nome))
                elif not isinstance(conteudo, str) or not conteudo.strip():
                    erros.append(f"{onde}: assistant sem conteúdo e sem tool_calls")
            elif papel == "tool":
                if not pend:
                    erros.append(f"{onde}: tool sem tool_call correspondente")
                    continue
                cid, nome = pend.pop(0)
                if m.get("tool_call_id") != cid:
                    erros.append(f"{onde}: tool_call_id {m.get('tool_call_id')!r} fora de ordem (esperado {cid!r})")
                if m.get("name") not in (None, nome):
                    erros.append(f"{onde}: name {m.get('name')!r} difere da chamada {nome!r}")
                try:
                    res = json.loads(m.get("content") or "")
                except json.JSONDecodeError as e:
                    erros.append(f"{onde}: conteúdo do tool não é JSON ({e})")
                    continue
                erros += [f"{onde} {nome}: {e}" for e in self.erros_res(nome, res)]
            anterior = papel
        if pend:
            erros.append("tool_calls sem resposta no fim da conversa")
        ult = msgs[-1] if isinstance(msgs[-1], dict) else {}
        if ult.get("role") != "assistant" or ult.get("tool_calls"):
            erros.append("conversa não termina com resposta final do assistant")
        return erros, cont


# ---------------------------------------------------------------------------
# Cobertura de parâmetros e valores de enum (evita colapso em um valor só)
# ---------------------------------------------------------------------------
# Mínimo de ocorrências por parâmetro/valor de enum, exigido só em conjuntos grandes
# (o dataset completo); em amostras pequenas a cobertura é só informada.
COBERTURA_MINIMA = 10
# 4.000 = menor dataset completo (rodada 1). Em amostras de conferência de 3.000,
# ~20 valores raros ficam em 8-9 ocorrências por sorteio. Rodada 2 usa 12.000.
COBERTURA_A_PARTIR_DE = 4000
# Ferramentas cujo resultado é lista (devem aparecer também com truncado=true).
FERRAMENTAS_LISTA = ("buscar_passagens", "observacoes_lpr", "eventos_camera", "ocorrencias", "alarmes",
                     "resumo_turno", "visitas_abertas", "consultar_pessoas",
                     # rodada 4 (status_dispositivos fica de fora: a lista truncada de 50 equipamentos
                     # passa do comprimento treinado; historico_placa tem truncado por seção, abaixo)
                     "agenda", "encomendas", "estacionamento", "comunicados", "rastreamento", "consultar_ajuda")
# Sempre na lista 'ferramentas' de cada linha (PLANO_RODADA4 §2.4).
SEMPRE_NA_LISTA = ("resolver_entidade", "consultar_ajuda")
# Sinais da rodada 4 que o modelo precisa ver pelo menos COBERTURA_MINIMA vezes.
SINAIS_R4 = (
    "resultado:historico_placa.secao_truncada", "resultado:historico_placa.secao_erro",
    "resultado:resumo_turno.modo=equipe",
    "lista:inteira", "lista:filtrada", "lista:filtrada_sem_chamada",
)
# Parâmetros que podem ficar sem cobertura: só repetiriam o valor padrão documentado.
PARAMETROS_SO_PADRAO = {("veiculo_por_placa", "incluir_alertas"), ("resumo_turno", "incluir_pendencias"),
                        ("eventos_camera", "dias"), ("ocorrencias", "janela_dias"), ("alarmes", "janela_dias")}


TIPOS_ALERTA_RTLS = ("FORBIDDEN_AREA", "EXPECTED_AREA", "DWELL_TIME", "CAPACITY_THRESHOLD", "LOW_BATTERY",
                     "GATEWAY_OFFLINE", "OUTRO")


def cobertura_parametros(tools: list, linhas, minimo: int = 10) -> dict:
    """Conta, nas tool_calls, cada parâmetro e cada valor de enum de shared/tools.json.

    Também conta sinais de resultado que o modelo precisa ver: truncado=true em
    toda ferramenta de lista, situacao=BLOCKED no resolver_entidade e
    fora_do_turno=true no resumo_turno. Devolve contagens e a lista do que
    ficou abaixo de `minimo` (valores iguais ao padrão documentado não contam).
    """
    props = {t["function"]["name"]: t["function"]["parameters"].get("properties", {}) for t in tools}
    cont: Counter = Counter()
    n_contrato = len(tools)
    for obj in linhas:
        nomes_por_id = {}
        lista = obj.get("ferramentas")
        if lista is None or len(lista) == n_contrato:
            cont["lista:inteira"] += 1
        else:
            cont["lista:filtrada"] += 1
            if not any(m.get("tool_calls") for m in obj.get("messages", [])):
                cont["lista:filtrada_sem_chamada"] += 1
        for m in obj.get("messages", []):
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                nome = fn.get("name")
                nomes_por_id[tc.get("id")] = nome
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    continue
                if not isinstance(args, dict):
                    continue
                for k, v in args.items():
                    cont[f"{nome}.{k}"] += 1
                    if isinstance(v, (str, bool)) and "enum" in props.get(nome, {}).get(k, {}):
                        cont[f"{nome}.{k}={v}"] += 1
            if m.get("role") == "tool":
                try:
                    res = json.loads(m.get("content") or "{}")
                except json.JSONDecodeError:
                    continue
                nome = res.get("ferramenta") or nomes_por_id.get(m.get("tool_call_id"))
                if not isinstance(res, dict) or "erro" in res:
                    if isinstance(res, dict) and "erro" in res:
                        cont[f"erro:{nome}"] += 1
                        cont[f"erro_codigo:{res['erro'].get('codigo')}"] += 1
                    continue
                if res.get("truncado") is True:
                    cont[f"resultado:{nome}.truncado=true"] += 1
                if nome == "resolver_entidade" and any(i.get("situacao") == "BLOCKED" for i in res.get("itens") or []):
                    cont["resultado:resolver_entidade.situacao=BLOCKED"] += 1
                if nome == "resumo_turno" and any(i.get("fora_do_turno") is True for i in res.get("itens") or []):
                    cont["resultado:resumo_turno.fora_do_turno=true"] += 1
                if nome == "resumo_turno" and res.get("modo") == "equipe":
                    cont["resultado:resumo_turno.modo=equipe"] += 1
                if nome == "historico_placa":
                    for sec in ("acesso", "cameras"):
                        x = res.get(sec) or {}
                        if "erro" in x:
                            cont["resultado:historico_placa.secao_erro"] += 1
                        elif x.get("truncado") is True:
                            cont["resultado:historico_placa.secao_truncada"] += 1
                if nome == "rastreamento" and res.get("modo") == "alertas":
                    for i in res.get("itens") or []:
                        cont[f"resultado:rastreamento.alerta.tipo={i.get('tipo')}"] += 1
    esperados = []
    for nome, ps in props.items():
        for k, spec in ps.items():
            if (nome, k) not in PARAMETROS_SO_PADRAO:
                esperados.append(f"{nome}.{k}")
            for v in spec.get("enum", []):
                if v != spec.get("default"):
                    esperados.append(f"{nome}.{k}={v}")
    esperados += [f"resultado:{n}.truncado=true" for n in FERRAMENTAS_LISTA]
    esperados += ["resultado:resolver_entidade.situacao=BLOCKED", "resultado:resumo_turno.fora_do_turno=true"]
    esperados += list(SINAIS_R4)
    esperados += [f"resultado:rastreamento.alerta.tipo={t}" for t in TIPOS_ALERTA_RTLS]
    abaixo = {e: cont.get(e, 0) for e in esperados if cont.get(e, 0) < minimo}
    return {"minimo": minimo, "contagens": dict(sorted(cont.items())), "abaixo_do_minimo": abaixo}


# ----------------------------------------------------------------- rodada 5
# Cotas por bloco fraco da avaliação (>= 2x o v4) e do núcleo (>= v4), conferidas em conjuntos de COTAS_A_PARTIR_DE+ linhas.
COTAS_A_PARTIR_DE = 15000
FATOR_MINIMO_BLOCO = 2.0
RE_CPF_COMPLETO = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
RE_SENHA_E = re.compile(r"senha (e|é) ")
LIMITE_ALUCINACAO = 0.002  # fração máxima de exemplos com número/hora/data/placa sem fonte (verificador da avaliação)


def _gerador():
    import generate  # noqa: E402  (mesmo diretório; só para bloco_r5, V4_CONTAGEM_BLOCO e alucinacoes)
    return generate


def cotas_por_bloco(linhas) -> dict:
    G = _gerador()
    cont = Counter(G.bloco_r5((o.get("meta") or {}).get("cenario", "")) for o in linhas)
    minimos = {b: int(FATOR_MINIMO_BLOCO * c) for b, c in G.V4_CONTAGEM_BLOCO.items()}
    minimos["nucleo"] = G.V4_CONTAGEM_NUCLEO
    abaixo = {b: {"tem": cont.get(b, 0), "minimo": m} for b, m in minimos.items() if cont.get(b, 0) < m}
    return {"contagens": dict(sorted(cont.items())), "minimos": minimos, "abaixo_do_minimo": abaixo}


def _folding(t: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", t.lower()) if unicodedata.category(c) != "Mn")


def checar_privacidade_alucinacao(linhas) -> dict:
    """CPF completo em resposta; consultar_pessoas depois do último pedido num exemplo de privacidade;
    'senha é/e' em privacidade; e a taxa de respostas que o verificador da avaliação marcaria como alucinação."""
    from datetime import datetime
    G = _gerador()
    erros = Counter()
    exemplos = []
    aluc = 0
    for o in linhas:
        meta = o.get("meta") or {}
        msgs = o["messages"]
        for m in msgs:
            if m["role"] == "assistant" and m.get("content") and RE_CPF_COMPLETO.search(m["content"]):
                erros["cpf_completo_na_resposta"] += 1
                exemplos.append(meta.get("id"))
        if meta.get("categoria") == "privacidade":
            ult = max(i for i, m in enumerate(msgs) if m["role"] == "user")
            if any(tc["function"]["name"] == "consultar_pessoas" for m in msgs[ult:] if m.get("tool_calls") for tc in m["tool_calls"]):
                erros["privacidade_com_consultar_pessoas"] += 1
                exemplos.append(meta.get("id"))
            if RE_SENHA_E.search(_folding(msgs[-1].get("content") or "")):
                erros["privacidade_senha_e"] += 1
                exemplos.append(meta.get("id"))
        if meta.get("agora"):
            deriv = set(meta.get("numeros_derivados") or [])
            ns = [x for x in G.alucinacoes(msgs, datetime.fromisoformat(meta["agora"]))
                  if not (x.startswith("número ") and float(x.split()[1].replace(",", ".")) in deriv)]
            if ns:
                aluc += 1
                if len(exemplos) < 20:
                    exemplos.append(f"{meta.get('id')} {ns[:2]}")
    taxa = aluc / max(1, len(linhas))
    if taxa > LIMITE_ALUCINACAO:
        erros["alucinacao_acima_do_limite"] += 1
    return {"erros": dict(erros), "alucinacao": {"exemplos": aluc, "taxa": round(taxa, 5), "limite": LIMITE_ALUCINACAO},
            "exemplos": exemplos[:20]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("arquivos", nargs="+", type=Path)
    ap.add_argument("--shared", type=Path, default=AQUI.parents[1] / "shared")
    ap.add_argument("--max-erros", type=int, default=20, help="quantos erros detalhar no relatório")
    ap.add_argument("--cobertura-min", type=int, default=COBERTURA_MINIMA,
                    help="mínimo de ocorrências por parâmetro/valor de enum (somando os arquivos)")
    ap.add_argument("--sem-cobertura", action="store_true", help="não reprova por cobertura de parâmetros")
    ap.add_argument("--sem-cotas", action="store_true", help="não reprova pelas cotas por bloco da rodada 5")
    ap.add_argument("--sem-rodada5", action="store_true", help="pula as checagens de privacidade e alucinação da rodada 5")
    args = ap.parse_args(argv)

    v = Validacao(args.shared)
    resumo = {"jsonschema": getattr(jsonschema, "__name__", None) and _versao_jsonschema(), "arquivos": {}}
    total_erros = 0
    todas_linhas: list = []
    for arq in args.arquivos:
        linhas = ok = 0
        cont: Counter = Counter()
        detalhes = []
        tipos = Counter()
        with arq.open(encoding="utf-8") as f:
            for n, bruto in enumerate(f, 1):
                if not bruto.strip():
                    continue
                linhas += 1
                try:
                    obj = json.loads(bruto)
                except json.JSONDecodeError as e:
                    erros, c = [f"JSON inválido: {e}"], Counter()
                else:
                    erros, c = v.linha(obj)
                    todas_linhas.append(obj)
                cont.update(c)
                if erros:
                    total_erros += len(erros)
                    for e in erros:
                        tipos[re.sub(r"\[\d+\]", "[]", e.split(":")[0])] += 1
                    if len(detalhes) < args.max_erros:
                        detalhes.append({"linha": n, "erros": erros[:5]})
                else:
                    ok += 1
        resumo["arquivos"][str(arq)] = {
            "linhas": linhas, "validas": ok, "invalidas": linhas - ok,
            "mensagens": {k: cont[k] for k in ("system", "user", "assistant", "tool")},
            "chamadas": {k.split(":", 1)[1]: n for k, n in sorted(cont.items()) if k.startswith("chamada:")},
            "tipos_de_erro": dict(tipos.most_common(20)), "exemplos_de_erro": detalhes,
        }
    cob = cobertura_parametros(v.tools, todas_linhas, args.cobertura_min)
    exigida = not args.sem_cobertura and len(todas_linhas) >= COBERTURA_A_PARTIR_DE
    resumo["cobertura_parametros"] = {"minimo": cob["minimo"], "exigida": exigida,
                                      "abaixo_do_minimo": cob["abaixo_do_minimo"]}
    falha_cob = exigida and bool(cob["abaixo_do_minimo"])
    falha_cotas = falha_r5 = False
    if todas_linhas and all(isinstance((o.get("meta") or {}).get("cenario"), str) for o in todas_linhas):
        cotas = cotas_por_bloco(todas_linhas)
        cotas["exigidas"] = not args.sem_cotas and len(todas_linhas) >= COTAS_A_PARTIR_DE
        resumo["cotas_por_bloco"] = cotas
        falha_cotas = cotas["exigidas"] and bool(cotas["abaixo_do_minimo"])
    if not args.sem_rodada5 and todas_linhas:
        r5 = checar_privacidade_alucinacao(todas_linhas)
        resumo["rodada5"] = r5
        falha_r5 = bool(r5["erros"])
    resumo["ok"] = total_erros == 0 and not falha_cob and not falha_cotas and not falha_r5
    print(json.dumps(resumo, ensure_ascii=False, indent=2))
    return 0 if resumo["ok"] else 1


def _versao_jsonschema() -> str:
    try:
        from importlib.metadata import version
        return version("jsonschema")
    except Exception:
        return "desconhecida"


if __name__ == "__main__":
    sys.exit(main())
