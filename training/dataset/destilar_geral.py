#!/usr/bin/env python3
"""Replay geral PT-BR por auto-destilação da BASE (mistura_geral do config.yaml).

Envia ao vLLM do deploy (modelo base, SEM o adaptador LoRA, mesmas flags e
enable_thinking=false) um conjunto de prompts PT-BR gerais e operacionais,
sem nenhum dado real, e grava as respostas da própria base como exemplos de
treino. Misturados (~15%) ao dataset sintético, eles reduzem o esquecimento e
as respostas decoradas.

Dois tipos de exemplo:
- conversa geral sem system prompt (a maioria);
- pergunta conceitual de operação COM o system prompt do AccessOS e as
  ferramentas (parte ``--frac-com-tools``): ensina que nem toda pergunta exige
  chamada. Respostas com tool_calls, <think> ou <tool_call> são descartadas.

Só biblioteca padrão. Uso (normalmente via training/run_train.sh destilar):

    python3 training/dataset/destilar_geral.py --n 700 \
        --saida /srv/.../training/data/geral_ptbr.jsonl \
        --url http://127.0.0.1:8000/v1 --modelo accessos-assistant
    python3 training/dataset/destilar_geral.py --n 700 --listar   # só mostra os prompts

A chave da API, se houver, vem de VLLM_API_KEY no ambiente (nunca na linha de
comando). Com a saída já existente, os prompts já respondidos são mantidos e
só os que faltam são pedidos (retomada).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import random
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

import mundo as M  # noqa: E402

RAIZ = AQUI.parent.parent
SHARED = RAIZ / "shared"

# ---------------------------------------------------------------------------
# Prompts gerais (combinatórios, sem dados reais)
# ---------------------------------------------------------------------------
TEMAS_EXPLICAR = [
    "o ciclo da água", "a fotossíntese", "o que é inflação", "como funciona uma vacina",
    "a diferença entre clima e tempo", "o que é energia solar fotovoltaica", "como funciona o GPS",
    "o que é um backup e por que fazer", "a diferença entre vírus e bactéria", "o que é juros compostos",
    "como funciona um disjuntor", "o que é uma senha forte", "a diferença entre RAM e armazenamento",
    "o que é coleta seletiva", "como funciona o Pix", "o que é ergonomia no trabalho",
    "por que o céu é azul", "o que é um no-break", "como funciona uma câmera de segurança IP",
    "o que é LGPD em termos gerais", "a diferença entre Wi-Fi e cabo de rede", "o que é phishing",
    "como funciona a reciclagem de alumínio", "o que é uma planilha eletrônica",
    "a diferença entre porcentagem e ponto percentual", "o que é um extintor classe ABC",
]
FORMAS_EXPLICAR = [
    "Explique {t} em linguagem simples.", "Me explica rapidinho {t}?",
    "Explique {t} em até três frases.", "Como você explicaria {t} para uma criança de 10 anos?",
    "Resuma {t} em tópicos curtos.", "O que é importante saber sobre {t}?",
    "Pode me dar uma visão geral de {t}, com um exemplo do dia a dia?",
]
TAREFAS_ESCRITA = [
    ("um aviso para o mural do prédio", "sobre a limpeza da caixa d'água no sábado"),
    ("um aviso para o mural", "sobre o horário de silêncio após as 22h"),
    ("um e-mail curto e educado", "pedindo a troca de turno de amanhã com um colega"),
    ("uma mensagem de boas-vindas", "para um novo integrante da equipe de portaria"),
    ("um comunicado", "sobre a manutenção do elevador social na quarta-feira"),
    ("uma mensagem formal", "informando atraso na entrega de um relatório"),
    ("um texto curto", "agradecendo a equipe pelo trabalho no fim de ano"),
    ("um lembrete", "sobre o uso obrigatório do crachá nas áreas internas"),
    ("um parágrafo", "sobre a importância de anotar tudo na passagem de turno"),
    ("uma lista de verificação", "para abrir a portaria no início do turno"),
    ("um roteiro curto", "para orientar um visitante que chegou sem autorização"),
    ("uma mensagem cordial", "recusando um pedido que não depende de você"),
]
FORMAS_ESCRITA = ["Escreva {o} {s}.", "Me ajuda a redigir {o} {s}?", "Preciso de {o} {s}. Pode escrever?",
                  "Faça {o} {s}, em tom profissional.", "Rascunhe {o} {s}, bem direto.",
                  "Sugira {o} {s}, com no máximo cinco linhas."]
TRADUZIR = [
    "O portão principal fica fechado depois das dez da noite.", "Por favor, apresente um documento com foto.",
    "A entrega deve ser deixada na recepção.", "O estacionamento de visitantes fica à direita.",
    "Aguarde um momento, vou confirmar com o morador.", "O elevador de serviço está em manutenção.",
    "É proibido fumar nas áreas comuns.", "A saída de emergência fica no fim do corredor.",
    "Seu acesso foi liberado até as 18h.", "Precisamos do número do apartamento para avisar o morador.",
    "Bem-vindo! Assine aqui, por favor.", "A coleta de lixo reciclável é às terças.",
    "O interfone do bloco C está com defeito.", "Não é permitido estacionar em frente à garagem.",
    "Obrigado pela paciência.",
]
FORMAS_TRADUZIR = ["Traduza para o inglês: '{f}'", "Como se diz em espanhol: '{f}'?"]
DICAS = [
    "manter a atenção em turnos longos", "organizar a mesa de trabalho", "economizar energia em casa",
    "se hidratar durante o trabalho", "escrever e-mails objetivos", "estudar com pouco tempo livre",
    "cuidar da postura", "lidar com o estresse", "planejar a semana", "melhorar a comunicação em equipe",
    "evitar golpes por telefone", "proteger o celular contra roubo de dados", "dirigir com segurança à noite",
    "preparar uma marmita saudável", "começar a fazer caminhadas", "receber bem um colega novo",
    "registrar recados sem esquecer nada", "falar em público com menos nervosismo", "reduzir o uso de papel",
    "manter a casa ventilada", "organizar documentos pessoais", "economizar no mercado",
    "dormir melhor", "fazer uma boa entrevista de emprego", "aprender a usar planilhas",
]
FORMAS_DICAS = ["Liste {n} dicas para {t}.", "Me dá {n} sugestões práticas para {t}?"]
REVISAR = [
    "Corrija a gramática desta frase: 'Fazem dois dias que os morador reclamou do portão.'",
    "Reescreva de forma mais clara: 'Informamos que a ocorrência foi verificada e constatado que não houve ocorrência.'",
    "Deixe mais formal: 'Galera, amanhã o portão dos fundos vai ficar fechado o dia todo.'",
    "Corrija: 'A visita chegou as 15h e foi encaminhada a portaria.'",
    "Reescreva em linguagem neutra e objetiva: 'O cara da moto ficou enrolando na frente do portão.'",
    "Resuma em uma frase: 'Durante a ronda das 2h, foi observado que a luz do corredor do bloco B estava apagada e o fato foi comunicado ao zelador, que informou que fará a troca pela manhã.'",
    "Troque por sinônimos as palavras repetidas: 'O portão abriu, o portão fechou e o portão travou.'",
    "Qual a diferença entre 'mas' e 'mais'? Dê um exemplo de cada.",
    "Quando se usa crase antes de horário? Dê dois exemplos.",
    "Está certo escrever 'a nível de segurança'? Sugira alternativas.",
    "Qual o plural de 'cidadão' e de 'portão'?",
    "Explique quando usar 'há' e quando usar 'a' em frases de tempo.",
]
CONTAS = [
    ("Quanto é {a}% de {b}?", lambda r: {"a": r.choice([5, 10, 12, 15, 20, 25, 30, 40]), "b": r.choice([80, 150, 240, 360, 1200, 4500])}),
    ("Se um turno começa às {h}h e dura {d} horas, a que horas termina?", lambda r: {"h": r.choice([6, 7, 14, 18, 19, 22]), "d": r.choice([6, 8, 12])}),
    ("Quantos minutos há em {h} horas e {m} minutos?", lambda r: {"h": r.randint(1, 9), "m": r.choice([5, 15, 20, 45])}),
    ("Uma ronda leva {m} minutos. Quantas rondas completas cabem em {h} horas?", lambda r: {"m": r.choice([20, 25, 35, 40, 50]), "h": r.choice([4, 6, 8, 12])}),
    ("Se {a} de {b} acessos foram negados, qual a porcentagem de negados?", lambda r: {"a": r.randint(2, 30), "b": r.choice([80, 120, 200, 250, 400])}),
    ("Converta {k} km/h para metros por segundo.", lambda r: {"k": r.choice([18, 36, 54, 72, 90, 108])}),
    ("Qual é a média de {a}, {b} e {c}?", lambda r: {"a": r.randint(1, 50), "b": r.randint(1, 50), "c": r.randint(1, 50)}),
    ("Quantos dias há entre {d1} e {d2} do mesmo mês?", lambda r: {"d1": r.randint(1, 10), "d2": r.randint(15, 28)}),
]
CONVERSA = [
    "Bom dia! Tudo bem?", "Me dá uma dica para ficar atento num plantão noturno.",
    "Como organizar melhor minhas tarefas durante o turno?", "Quais cuidados ter ao trabalhar muitas horas sentado?",
    "Sugira três perguntas para eu fazer numa reunião de equipe.", "Como dar um retorno negativo de forma respeitosa?",
    "Quais são boas práticas para criar senhas?", "Como lidar com um visitante irritado sem aumentar o conflito?",
    "Dê dicas para escrever mensagens claras pelo rádio.", "O que fazer para não esquecer recados na troca de turno?",
    "Me sugira uma rotina de alongamento de cinco minutos.", "Como explicar uma regra para alguém que discorda dela?",
    "Que hábitos ajudam a dormir bem depois de um plantão noturno?", "Dê um exemplo de comunicação assertiva.",
    "Como priorizar quando várias coisas acontecem ao mesmo tempo?", "Me conte uma curiosidade sobre o Brasil.",
    "Quais cuidados ter ao receber encomendas para terceiros?", "Como manter a calma em uma situação de emergência?",
    "Dê dicas para atender bem por telefone.", "Como anotar informações de forma objetiva?",
]
DOMINIO_SEM_FERRAMENTA = [
    "O que significa antipassback no controle de acesso?", "Para que serve um livro do posto?",
    "Qual a diferença entre um alarme reconhecido e um alarme encerrado?",
    "O que é uma leitura LPR?", "O que quer dizer 'acesso negado por fora do horário'?",
    "Como escrever uma boa anotação de passagem de turno?", "O que é MTTA em alarmes?",
    "Qual a diferença entre ocorrência e alarme?", "O que é um evento de câmera pendente de triagem?",
    "Por que registrar a saída de um prestador de serviço?", "O que é um radar de velocidade numa portaria?",
    "O que você consegue consultar para mim?", "Você consegue abrir o portão?",
    "Quais cuidados ao repassar informações de moradores por telefone?",
    "Explique o que é uma credencial temporária de visitante.",
    "Que informações uma boa descrição de ocorrência deve ter?",
    "O que significa uma placa estar bloqueada no cadastro?",
    "Como confirmar a identidade de um visitante sem constrangê-lo?",
    "O que é um falso alarme e por que ele precisa ser registrado?",
    "Qual a diferença entre visitante e prestador de serviço?",
]


def montar_prompts(rng: random.Random) -> tuple[list[str], list[str]]:
    gerais: list[str] = []
    for t in TEMAS_EXPLICAR:
        for f in FORMAS_EXPLICAR:
            gerais.append(f.format(t=t))
    for o, s in TAREFAS_ESCRITA:
        for f in FORMAS_ESCRITA:
            gerais.append(f.format(o=o, s=s))
    for f in TRADUZIR:
        for forma in FORMAS_TRADUZIR:
            gerais.append(forma.format(f=f))
    for t in DICAS:
        for forma in FORMAS_DICAS:
            gerais.append(forma.format(n=rng.choice(["três", "cinco"]), t=t))
    gerais += REVISAR + CONVERSA
    vistos = set(gerais)
    contas = 0
    for _ in range(1500):
        if contas >= 200:
            break
        f, sorteio = rng.choice(CONTAS)
        p = f.format(**sorteio(rng))
        if p not in vistos:
            vistos.add(p)
            gerais.append(p)
            contas += 1
    return gerais, list(DOMINIO_SEM_FERRAMENTA)


def system_accessos(rng: random.Random) -> str:
    tpl = (SHARED / "system_prompt.md").read_text(encoding="utf-8")
    nome_fuso, off, _ = rng.choice(M.FUSOS)
    tz = timezone(timedelta(hours=off))
    agora = datetime(2026, rng.randint(1, 11), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59), tzinfo=tz)
    sinal = "-" if off < 0 else "+"
    agora_txt = f"{M.DIAS_SEMANA[agora.weekday()]}, {agora.strftime('%d/%m/%Y %H:%M')} ({agora.isoformat(timespec='seconds')})"
    site = rng.choice(M.SITES)[0]
    usuario = f"{rng.choice(M.PRENOMES)} {rng.choice(M.SOBRENOMES)} ({rng.choice(M.OPERADOR_PAPEIS)})"
    return (tpl.replace("{{agora}}", agora_txt)
            .replace("{{timezone}}", f"{nome_fuso} (UTC{sinal}{abs(off):02d}:00)")
            .replace("{{site}}", site).replace("{{usuario}}", usuario))


def planejar(n: int, frac_tools: float, seed: int) -> list[dict]:
    rng = random.Random(seed)
    gerais, dominio = montar_prompts(rng)
    rng.shuffle(gerais)
    n_tools = min(len(dominio) * 5, int(round(n * frac_tools)))
    n_ger = max(0, n - n_tools)
    if n_ger > len(gerais):
        print(f"aviso: só há {len(gerais)} prompts gerais distintos; pedidos {n_ger}", file=sys.stderr)
    plano = [{"tipo": "geral", "messages": [{"role": "user", "content": p}]} for p in gerais[:n_ger]]
    for i in range(n_tools):
        p = dominio[i % len(dominio)]
        plano.append({"tipo": "com_tools", "messages": [{"role": "system", "content": system_accessos(rng)},
                                                         {"role": "user", "content": p}]})
    rng.shuffle(plano)
    return plano


def chave(item: dict) -> str:
    return json.dumps([item.get("tipo"), item["messages"][-1]["content"],
                       item["messages"][0]["content"][-200:]], ensure_ascii=False)


def pedir(url: str, modelo: str, chave_api: str, item: dict, tools, temperatura: float, max_tokens: int) -> dict:
    corpo = {"model": modelo, "messages": item["messages"], "temperature": temperatura, "max_tokens": max_tokens,
             "chat_template_kwargs": {"enable_thinking": False}}
    if item["tipo"] == "com_tools":
        corpo["tools"] = tools
    cab = {"Content-Type": "application/json"}
    if chave_api:
        cab["Authorization"] = "Bearer " + chave_api
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions", data=json.dumps(corpo).encode(), headers=cab)
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)


def aceitar(resp: dict) -> tuple[str | None, str]:
    esc = resp["choices"][0]
    msg = esc.get("message") or {}
    if msg.get("tool_calls"):
        return None, "tool_calls"
    if esc.get("finish_reason") != "stop":
        return None, f"finish_reason={esc.get('finish_reason')}"
    txt = (msg.get("content") or "").strip()
    if not txt or len(txt) < 8:
        return None, "vazia"
    if "<think>" in txt or "</think>" in txt or "<tool_call>" in txt or "<|im_" in txt:
        return None, "marcadores"
    return txt, "ok"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=650)
    ap.add_argument("--saida", type=Path, required=False)
    ap.add_argument("--url", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--modelo", default="accessos-assistant", help="nome servido da BASE (nunca o do adaptador)")
    ap.add_argument("--seed", type=int, default=3407)
    ap.add_argument("--frac-com-tools", type=float, default=0.25,
                    help="fração com system prompt + tools (0,25 x 15%% de mistura = ~4%% do treino)")
    ap.add_argument("--temperatura", type=float, default=0.3)
    ap.add_argument("--max-tokens", type=int, default=700)
    ap.add_argument("--paralelo", type=int, default=4)
    ap.add_argument("--listar", action="store_true", help="só imprime os prompts planejados (sem HTTP)")
    args = ap.parse_args(argv)

    plano = planejar(args.n, args.frac_com_tools, args.seed)
    if args.listar:
        for it in plano:
            print(f"[{it['tipo']}] {it['messages'][-1]['content']}")
        print(f"total: {len(plano)}", file=sys.stderr)
        return 0
    if args.saida is None:
        ap.error("--saida é obrigatório (exceto com --listar)")
    if "lora" in args.modelo.lower():
        ap.error("--modelo deve ser a BASE servida (VLLM_SERVED_MODEL_NAME), não o adaptador")

    tools = json.loads((SHARED / "tools.json").read_text(encoding="utf-8"))
    chave_api = os.environ.get("VLLM_API_KEY", "")
    feitos: dict[str, dict] = {}
    if args.saida.exists():
        for linha in args.saida.read_text(encoding="utf-8").splitlines():
            if linha.strip():
                d = json.loads(linha)
                feitos[d["_chave"]] = d
    pendentes = [it for it in plano if chave(it) not in feitos]
    print(f"plano: {len(plano)} prompts | já respondidos: {len(plano) - len(pendentes)} | a pedir: {len(pendentes)}")

    descartes: dict[str, int] = {}
    novos: list[dict] = []
    with cf.ThreadPoolExecutor(max_workers=max(1, args.paralelo)) as ex:
        futs = {ex.submit(pedir, args.url, args.modelo, chave_api, it, tools, args.temperatura, args.max_tokens): it
                for it in pendentes}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            it = futs[fut]
            try:
                txt, motivo = aceitar(fut.result())
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
                txt, motivo = None, f"erro: {type(e).__name__}"
            if txt is None:
                descartes[motivo] = descartes.get(motivo, 0) + 1
            else:
                d = {"messages": it["messages"] + [{"role": "assistant", "content": txt}], "_chave": chave(it),
                     "_tipo": it["tipo"]}
                if it["tipo"] == "com_tools":
                    d["tools"] = tools
                novos.append(d)
            if i % 50 == 0:
                print(f"  {i}/{len(pendentes)} (aceitos {len(novos)})")

    if not feitos and not novos:
        print("ERRO: nenhum exemplo aceito; nada foi gravado. O vLLM está no ar (./deploy/scripts/subir.sh) "
              f"e servindo a base? Descartes: {descartes}", file=sys.stderr)
        return 1
    args.saida.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.saida.with_suffix(args.saida.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for d in list(feitos.values()) + novos:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    tmp.replace(args.saida)
    total = len(feitos) + len(novos)
    print(f"gravado {args.saida}: {total} exemplos ({len(novos)} novos); descartes: {descartes or 'nenhum'}")
    return 0 if total >= 0.8 * len(plano) else 2


if __name__ == "__main__":
    sys.exit(main())
