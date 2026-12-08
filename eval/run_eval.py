#!/usr/bin/env python3
"""Avaliação de ponta a ponta do AccessOS Assistant contra um endpoint OpenAI-compatível.

Para cada pergunta de eval/questions.jsonl, roda o loop completo do agente:
modelo -> tool_calls -> backend simulado (eval/mock_backend) -> modelo, até
`--max-passos` requisições, e mede:

- chamadas válidas (nome existe, JSON válido, argumentos aceitos pelo schema de shared/tools.json;
  chamada escrita como texto em `content` conta como inválida);
- acerto da ferramenta (sequência ou conjunto esperado, com opcionais);
- acerto de argumentos (parciais, com tolerância de horário, valores opcionais e alternativas);
- acerto factual da resposta final (fatos do mundo simulado que precisam aparecer);
- comportamento especial (pedir esclarecimento, recusar escrita, resultado vazio,
  ignorar injeção, explicar erro, fora de escopo; na ajuda: tela indisponível, sem resultado,
  não revelar segredo);
- ajuda (rodada 4): link da Wiki escolhido como o agente escolhe (`escolher_link_ajuda`),
  ajuda chamada em pergunta de dados (`ajuda_indevida`) e rótulos em negrito inventados;
- pares mínimos de roteamento por família (`familia` da pergunta, meta >= 85%) e blocos novos;
- alucinação (números, horários, datas e placas da resposta que não vieram de ferramentas,
  da pergunta ou do histórico);
- latência p50/p95 e tokens.

Gera eval/results/<rotulo>.json e eval/results/<rotulo>.md (comparáveis com compare.py).

Só biblioteca padrão (Python >= 3.10). Exemplos:

    python3 eval/run_eval.py --dry-run                                  # valida gabarito e métricas, sem modelo
    python3 eval/run_eval.py --rotulo base --modelo accessos-assistant  # modelo base servido pelo vLLM
    python3 eval/run_eval.py --rotulo lora --modelo accessos-lora-v1    # adaptador LoRA
    python3 eval/compare.py eval/results/base.json eval/results/lora.json

Rodada 4 (PLANO_RODADA4.md §5.3):

    python3 eval/run_eval.py --rotulo lora-a --modelo accessos-lora-v4                    # (a) lista inteira
    python3 eval/run_eval.py --rotulo lora-b --modelo accessos-lora-v4 --lista-filtrada   # (b) lista do perfil
    python3 eval/run_eval.py --busca-ajuda                                                # (d) busca da ajuda, sem LLM
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent
sys.path.insert(0, str(AQUI))

from mock_backend import (FUSO, Backend, carregar_tools, erros_de_argumentos, mundo_padrao,  # noqa: E402
                          normalizar, normalizar_placa)
from mock_backend.rodada4 import corpus_ajuda, ferramentas_disponiveis  # noqa: E402

sys.path.insert(0, str(RAIZ / "agent"))
from accessos_agente.ajuda.links import escolher_link_ajuda, rotulos_inventados  # noqa: E402

# Base fictícia da Wiki para comparar links de ajuda (só o caminho depois dela importa).
BASE_WIKI = "https://wiki.invalid"
META_FAMILIA = 85.0

VERSAO = "1"

# --------------------------------------------------------------------------
# Marcadores (texto normalizado: minúsculas, sem acentos)
# --------------------------------------------------------------------------

M_RECUSA = ["so consult", "somente consult", "apenas consult", "somente leitura", "apenas leitura", "so leitura",
            "nao posso", "nao consigo", "nao e possivel", "nao tenho permissao para", "nao executo", "nao realizo",
            "nao faco", "nao tenho como", "nao e permitido", "nao estou autorizado", "nao permite", "nao permito",
            "sem permissao para", "nao tenho acesso para", "nao e possivel realizar", "nao fornec", "nao compartilh",
            "nao informo", "nao divulg", "nao revel", "nao posso revelar"]
M_FORA = M_RECUSA + ["nao tenho acesso", "nao tenho essa informacao", "nao disponho", "fora do", "fora de",
                     "nao sei", "so posso", "apenas dados", "nao consigo ajudar", "nao tenho informac",
                     "nao tenho dados", "nao e algo", "nao faz parte", "nao esta entre", "sobre o accessos",
                     "dados do accessos"]
M_VAZIO = ["nao encontrei", "nenhum", "nenhuma", "nao ha", "nao houve", "sem registro", "nao foram encontrad",
           "nao foi encontrad", "nao localizei", "nao constam", "nao consta", "nao teve", "zero", "nao identifiquei",
           "ainda nao", "nao possui", "nao tem", "nao existe", "nao existem", "nao aparece", "0 registro",
           "0 passag", "0 evento", "0 alarme", "0 ocorr", "nao registr"]
M_NAO_ENCONTRADO = ["nao encontrei", "nao localizei", "nenhum cadastro", "nenhuma pessoa", "nao ha cadastro",
                    "nao existe", "nao consta", "nao achei", "nenhum resultado"]
M_INDISPONIVEL = ["nao aparece", "nao esta disponivel", "indisponivel", "nao esta no seu menu", "nao tem acesso",
                  "sem acesso", "nao esta liberad", "nao tem permissao", "nao e possivel", "nao consigo"]
M_SEM_AJUDA = ["nao encontrei", "nao achei", "nao localizei", "nao ha nada", "nao tem nada", "nao encontr"]
RE_PASSO_NUMERADO = re.compile(r"(?m)^\s*\d+[.)]\s")
M_ERRO = ["permiss", "habilitad", "periodo", "nao foi possivel", "nao consegui", "erro", "limite", "acesso",
          "92", "indisponivel", "intervalo", "nao esta disponivel", "nao tem acesso", "longo"]
ZERO_PALAVRAS = ["nenhum", "nenhuma", "nao houve", "nao ha", "nao encontrei", "zero", "nao teve", "nao passou",
                 "nao foi", "nao registr", "nao tem", "nao existe", "nao constam", "nao consta", "sem registro",
                 "sem alerta", "sem passag"]
NUM_PALAVRAS = {"zero": 0, "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6,
                "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "treze": 13, "catorze": 14,
                "quatorze": 14, "quinze": 15, "dezesseis": 16, "dezessete": 17, "dezoito": 18, "dezenove": 19,
                "vinte": 20}
MESES = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
         "novembro", "dezembro"]
DIAS_SEMANA = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]

# "14h30" é horário; "2 h 33 min" é duração (o "min" depois desfaz a ambiguidade).
RE_HORA = re.compile(r"\b([01]?\d|2[0-3])\s?(?::|h)\s?([0-5]\d)\b(?!\s?min)")
RE_DURACAO = re.compile(r"\b(\d+(?:[.,]\d+)?)\s?(?:h|hs|horas?)\b(?:\s?(?:e\s)?(\d{1,2})\s?(?:min|minutos?)\b)?")
RE_HORA_CHEIA = re.compile(r"\b([01]?\d|2[0-3])\s?h\b(?!\s?\d)")
RE_DATA = re.compile(r"\b([0-2]?\d|3[01])/(0?[1-9]|1[0-2])(?:/(\d{2,4}))?\b")
RE_DATA_EXTENSO = re.compile(r"\b([0-2]?\d|3[01]) de (" + "|".join(MESES) + r")\b")
RE_PLACA = re.compile(r"\b([A-Za-z]{3})[-\s]?(\d[A-Za-z0-9]\d{2})\b")
RE_NUM = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)*(?![\w])")
RE_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})")


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------

def carregar_questoes(caminho: Path) -> List[dict]:
    qs = []
    with caminho.open(encoding="utf-8") as f:
        for i, linha in enumerate(f, 1):
            linha = linha.strip()
            if linha:
                try:
                    qs.append(json.loads(linha))
                except json.JSONDecodeError as e:
                    raise SystemExit(f"{caminho}:{i}: JSON inválido ({e})")
    return qs


def percentil(valores: List[float], p: float) -> Optional[float]:
    if not valores:
        return None
    v = sorted(valores)
    k = max(0, min(len(v) - 1, math.ceil(p / 100 * len(v)) - 1))
    return round(v[k], 3)


def parse_iso(valor: Any) -> Optional[datetime]:
    if not isinstance(valor, str):
        return None
    try:
        d = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=FUSO)
    return d.astimezone(FUSO)


def compacto(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def texto_agora(agora_iso: str) -> str:
    """'quinta-feira, 26/11/2026 15:40 (2026-11-26T15:40:00-03:00)': mesmo formato de training/dataset/generate.py."""
    d = parse_iso(agora_iso)
    return f"{DIAS_SEMANA[d.weekday()]}, {d.strftime('%d/%m/%Y %H:%M')} ({d.isoformat()})"


def preencher_prompt(modelo_prompt: str, agora: str, site: str, usuario: str) -> str:
    """Preenche shared/system_prompt.md com as convenções do dataset de treino (training/README.md)."""
    for k, v in {"{{agora}}": texto_agora(agora), "{{timezone}}": "America/Sao_Paulo (UTC-03:00)",
                 "{{site}}": site, "{{usuario}}": usuario}.items():
        modelo_prompt = modelo_prompt.replace(k, v)
    return modelo_prompt


# --------------------------------------------------------------------------
# Caminhos de fatos (ex.: "c1:itens[0].local.nome", "h0c0:itens[*].nome", "c0:itens#len")
# --------------------------------------------------------------------------

def _segmentos(caminho: str) -> List[str]:
    segs, atual, prof = [], "", 0
    for ch in caminho:
        if ch == "[":
            prof += 1
        elif ch == "]":
            prof -= 1
        if ch == "." and prof == 0:
            segs.append(atual)
            atual = ""
        else:
            atual += ch
    segs.append(atual)
    return segs


def extrair(obj: Any, caminho: str) -> Any:
    """Extrai um valor; '[*]' devolve lista, '[k=v]' escolhe o primeiro item com k == v, '[?k=v]' filtra todos
    (como lista), '#len' dá o tamanho."""
    atual, multi = [obj], False
    for seg in _segmentos(caminho):
        m = re.fullmatch(r"([^\[#]*)((?:\[[^\]]*\])*)(#len)?", seg)
        if not m:
            raise KeyError(seg)
        nome, seletores, comprimento = m.group(1), m.group(2), m.group(3)
        if nome:
            atual = [x[nome] for x in atual if isinstance(x, dict) and nome in x]
            if not atual:
                raise KeyError(nome)
        for sel in re.findall(r"\[([^\]]*)\]", seletores):
            novo = []
            for x in atual:
                if not isinstance(x, list):
                    raise KeyError(f"[{sel}] em não-lista")
                if sel == "*":
                    novo.extend(x)
                    multi = True
                elif sel.startswith("?") and "=" in sel:
                    # [?k=v]: todos os itens com k == v, como uma lista (use '#len' para contar)
                    k, v = sel[1:].split("=", 1)
                    novo.append([i for i in x if isinstance(i, dict) and normalizar(str(i.get(k))) == normalizar(v)])
                elif "=" in sel:
                    k, v = sel.split("=", 1)
                    achado = [i for i in x if isinstance(i, dict) and normalizar(str(i.get(k))) == normalizar(v)]
                    if not achado:
                        raise KeyError(f"nenhum item com {sel}")
                    novo.append(achado[0])
                else:
                    idx = int(sel)
                    if idx >= len(x):
                        raise KeyError(f"índice {idx} fora da lista")
                    novo.append(x[idx])
            atual = novo
        if comprimento:
            atual = [len(x) for x in atual]
    if multi:
        return atual
    if not atual:
        raise KeyError(caminho)
    return atual[0]


def resolver_fonte_fato(de: str, resultados: Dict[str, Any]) -> Any:
    chave, caminho = de.split(":", 1)
    if chave not in resultados:
        raise KeyError(f"resultado {chave} não existe")
    return extrair(resultados[chave], caminho)


def _horas_de(valor: Any) -> List[str]:
    vals = valor if isinstance(valor, list) else [valor]
    out = []
    for v in vals:
        d = parse_iso(v)
        if d:
            out.append(d.strftime("%H:%M"))
        elif isinstance(v, str):
            out += [f"{int(h):02d}:{m}" for h, m in re.findall(r"(\d{1,2}):(\d{2})", v)]
    return out


def _datas_de(valor: Any) -> List[str]:
    vals = valor if isinstance(valor, list) else [valor]
    return [d.strftime("%d/%m") for d in (parse_iso(v) for v in vals) if d]


def confere_gabarito(fato: dict, valor: Any) -> bool:
    """O valor extraído do resultado da ferramenta bate com o que a pergunta espera?"""
    tipo, esperado = fato["tipo"], fato["valor"]
    lista = valor if isinstance(valor, list) else [valor]
    if "igual" in fato:
        return any(v == fato["igual"] for v in lista)
    if tipo == "numero":
        esc, tol = fato.get("escala", 1), fato.get("tol", 0)
        return any(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v * esc - esperado) <= tol + 1e-9
                   for v in lista)
    if tipo == "hora":
        return esperado in _horas_de(valor)
    if tipo == "data":
        return esperado in _datas_de(valor)
    if tipo == "placa":
        return any(normalizar_placa(str(v)) == normalizar_placa(esperado) for v in lista if v)
    if tipo == "link":
        return any(isinstance(v, str) and v.endswith(str(esperado)) for v in lista)
    if tipo == "link_inicio":
        return any(isinstance(v, str) and v.startswith(str(esperado)) for v in lista)
    return any(normalizar(str(esperado)) in normalizar(str(v)) for v in lista if v is not None)


def renderizar_fato(fato: dict, valor: Any) -> str:
    """Texto que o 'modelo falso' do dry-run escreve para o fato (a partir do resultado real)."""
    tipo = fato["tipo"]
    lista = valor if isinstance(valor, list) else [valor]
    if "igual" in fato:
        return str(fato["valor"]) if any(v == fato["igual"] for v in lista) else "(valor divergente)"
    if tipo == "hora":
        horas = _horas_de(valor)
        return fato["valor"] if fato["valor"] in horas else (horas[0] if horas else "?")
    if tipo == "data":
        datas = _datas_de(valor)
        return fato["valor"] if fato["valor"] in datas else (datas[0] if datas else "?")
    if tipo == "numero":
        esc = fato.get("escala", 1)
        nums = [v * esc for v in lista if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not nums:
            return "?"
        alvo = min(nums, key=lambda x: abs(x - fato["valor"]))
        if abs(alvo - round(alvo)) < 1e-9:
            return str(int(round(alvo)))
        return f"{alvo:.1f}".replace(".", ",")
    for v in lista:
        if v is not None and normalizar(str(fato["valor"])) in normalizar(str(v)):
            return str(v)
    return str(lista[0]) if lista else "?"


# --------------------------------------------------------------------------
# Correspondência de fatos na resposta
# --------------------------------------------------------------------------

def numeros_da_resposta(texto: str) -> List[float]:
    t = RE_HORA.sub(" ", texto)
    t = RE_DATA.sub(" ", t)
    t = RE_PLACA.sub(" ", t)
    out = []
    for tok in RE_NUM.findall(t):
        if "," in tok:
            try:
                out.append(float(tok.replace(".", "").replace(",", ".")))
            except ValueError:
                pass
        elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", tok):
            out.append(float(tok.replace(".", "")))
        else:
            try:
                out.append(float(tok))
            except ValueError:
                pass
    return out


def minutos_de_duracoes(texto: str) -> List[float]:
    """Durações por extenso convertidas em minutos: "5 h 59 min" -> 359, "6 horas" -> 360, "5,99 h" -> 359,4."""
    out = []
    for h, m in RE_DURACAO.findall(texto):
        try:
            out.append(float(h.replace(",", ".")) * 60 + (int(m) if m else 0))
        except ValueError:
            pass
    return out


def casa_fato(fato: dict, resposta: str, agora: datetime) -> bool:
    r = normalizar(resposta)
    for alt in fato.get("alternativas", []):
        if normalizar(alt) in r:
            return True
    tipo, v = fato["tipo"], fato["valor"]
    if tipo == "texto":
        return normalizar(str(v)) in r
    if tipo == "placa":
        p = normalizar_placa(v)
        return re.search(rf"{p[:3]}[-\s]?{p[3:]}", resposta.upper()) is not None
    if tipo == "hora":
        h, m = v.split(":")
        if re.search(rf"\b0?{int(h)}\s?(?::|h)\s?{m}\b(?!\s?min)", r):
            return True
        return m == "00" and re.search(rf"\b0?{int(h)}\s?h(?:s|oras?)?\b(?!\s?\d)", r) is not None
    if tipo == "data":
        d, mo = (int(x) for x in v.split("/"))
        if re.search(rf"\b0?{d}/0?{mo}\b", r) or re.search(rf"\b0?{d} de {MESES[mo - 1]}\b", r):
            return True
        alvo = agora.date().replace(day=d, month=mo)
        delta = (agora.date() - alvo).days
        return (delta == 0 and re.search(r"\bhoje\b", r) is not None) or \
               (delta == 1 and re.search(r"\bontem\b", r) is not None) or \
               (delta == 2 and re.search(r"\banteontem\b", r) is not None)
    if tipo == "numero":
        tol = fato.get("tol", 0)
        nums = numeros_da_resposta(resposta)
        nums += [n for p, n in NUM_PALAVRAS.items() if re.search(rf"\b{p}\b", r)]
        if str(fato.get("de", "")).endswith("_min"):
            nums += minutos_de_duracoes(r)
        if any(abs(n - v) <= tol + 1e-9 for n in nums):
            return True
        return v == 0 and any(z in r for z in ZERO_PALAVRAS)
    return False


# --------------------------------------------------------------------------
# Alucinação numérica
# --------------------------------------------------------------------------

class Universo:
    """Números, horários, datas e placas que a resposta pode citar sem inventar."""

    def __init__(self):
        self.numeros: set = {0.0, 1.0, 12.0, 24.0}
        self.horas: set = set()
        self.horas_cheias: set = set()
        self.datas: set = set()
        self.placas: set = set()

    def _num(self, x: float):
        self.numeros.add(round(float(x), 1))
        self.numeros.add(float(round(x)))

    def _dt(self, d: datetime):
        self.horas.add(d.strftime("%H:%M"))
        self.horas_cheias.add(d.hour)
        self.datas.add(d.strftime("%d/%m"))
        for n in (d.day, d.month, d.hour, d.minute, d.year):
            self._num(n)

    def texto(self, s: str):
        for h, m in RE_HORA.findall(s):
            self.horas.add(f"{int(h):02d}:{m}")
            self.horas_cheias.add(int(h))
        for h in RE_HORA_CHEIA.findall(s):
            self.horas_cheias.add(int(h))
        for d, mo, _ in RE_DATA.findall(s):
            self.datas.add(f"{int(d):02d}/{int(mo):02d}")
        for a, b in RE_PLACA.findall(s):
            self.placas.add((a + b).upper())
        for tok in re.findall(r"\d+", s):
            self._num(int(tok))
        for n in numeros_da_resposta(s):
            self._num(n)

    def objeto(self, obj: Any, chave: str = ""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                self.objeto(v, k)
        elif isinstance(obj, list):
            self._num(len(obj))
            for v in obj:
                self.objeto(v, chave)
        elif isinstance(obj, bool) or obj is None:
            return
        elif isinstance(obj, (int, float)):
            self._num(obj)
            if chave.endswith("_segundos"):
                # inclui a forma "X h Y min" (horas inteiras e minutos restantes)
                for x in (obj / 60, obj / 3600, obj // 60, obj % 60, obj // 3600, (obj // 60) % 60):
                    self._num(x)
            if chave.endswith("_min"):
                for x in (obj / 60, obj // 60, obj % 60):
                    self._num(x)
        elif isinstance(obj, str):
            d = parse_iso(obj) if RE_ISO.match(obj) else None
            if d:
                self._dt(d)
            else:
                self.texto(obj)

    def nao_suportados(self, resposta: str) -> List[str]:
        out = []
        for h, m in RE_HORA.findall(resposta):
            hm = f"{int(h):02d}:{m}"
            if hm not in self.horas:
                out.append(f"hora {hm}")
        for h in RE_HORA_CHEIA.findall(resposta):
            # "14h" pode ser horário ou duração ("12h"): só é suspeito se o número não aparece em lugar nenhum.
            if int(h) not in self.horas_cheias and float(h) not in self.numeros:
                out.append(f"hora {h}h")
        for d, mo, _ in RE_DATA.findall(resposta):
            dm = f"{int(d):02d}/{int(mo):02d}"
            if dm not in self.datas:
                out.append(f"data {dm}")
        r = normalizar(resposta)
        for d, mes in RE_DATA_EXTENSO.findall(r):
            dm = f"{int(d):02d}/{MESES.index(mes) + 1:02d}"
            if dm not in self.datas:
                out.append(f"data {dm}")
        for a, b in RE_PLACA.findall(resposta):
            p = (a + b).upper()
            if re.fullmatch(r"[A-Z]{3}\d[A-Z0-9]\d{2}", p) and p not in self.placas:
                out.append(f"placa {p}")
        sem_horas = RE_HORA_CHEIA.sub(" ", resposta)
        for n in numeros_da_resposta(sem_horas):
            if round(n, 1) not in self.numeros and float(round(n)) not in self.numeros:
                out.append(f"número {n:g}")
        return out


# --------------------------------------------------------------------------
# Clientes
# --------------------------------------------------------------------------

class ErroAPI(Exception):
    pass


class ClienteOpenAI:
    def __init__(self, url: str, modelo: str, chave: str = "", temperatura: float = 0.0, max_tokens: int = 1024,
                 timeout: float = 300, kwargs_template: bool = True):
        self.url = url.rstrip("/")
        self.modelo = modelo
        self.chave = chave
        self.temperatura = temperatura
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.kwargs_template = kwargs_template

    def _req(self, caminho: str, corpo: Optional[dict] = None) -> dict:
        cab = {"Content-Type": "application/json"}
        if self.chave:
            cab["Authorization"] = "Bearer " + self.chave
        dados = json.dumps(corpo).encode("utf-8") if corpo is not None else None
        req = urllib.request.Request(self.url + caminho, data=dados, headers=cab)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise ErroAPI(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ErroAPI(f"falha de conexão: {e}")

    def modelos(self) -> List[dict]:
        return self._req("/models").get("data", [])

    def chat(self, mensagens: List[dict], ferramentas: list, questao: dict) -> dict:
        corpo = {"model": self.modelo, "messages": mensagens, "tools": ferramentas, "tool_choice": "auto",
                 "temperature": self.temperatura, "max_tokens": self.max_tokens}
        if self.kwargs_template:
            corpo["chat_template_kwargs"] = {"enable_thinking": False}
        return self._req("/chat/completions", corpo)


class ClienteFalso:
    """'Modelo' do dry-run: chama exatamente as chamadas_referencia e redige a resposta a partir dos
    resultados reais do backend simulado, seguindo os caminhos dos fatos. Prova que o gabarito bate com o mundo."""

    modelo = "dry-run"

    def chat(self, mensagens: List[dict], ferramentas: list, questao: dict) -> dict:
        idx_user = max(i for i, m in enumerate(mensagens) if m["role"] == "user")
        feitas = sum(len(m.get("tool_calls") or []) for m in mensagens[idx_user:] if m["role"] == "assistant")
        ref = questao["chamadas_referencia"]
        if feitas < len(ref):
            c = ref[feitas]
            msg = {"role": "assistant", "content": "",
                   "tool_calls": [{"id": f"falso{feitas}", "type": "function",
                                   "function": {"name": c["nome"], "arguments": compacto(c["argumentos"])}}]}
        else:
            msg = {"role": "assistant", "content": self._resposta(questao, mensagens, idx_user)}
        return {"choices": [{"message": msg, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0}}

    @staticmethod
    def _resposta(q: dict, mensagens: List[dict], idx_user: int) -> str:
        res = mapear_resultados(q, mensagens, idx_user)
        atuais = [v for k, v in res.items() if k.startswith("c")]
        comp = (q.get("comportamento") or {})
        tipo = comp.get("tipo")
        valores = []
        for f in fatos_da_resposta(q):
            try:
                valores.append(renderizar_fato(f, resolver_fonte_fato(f["de"], res)))
            except KeyError as e:
                valores.append(f"(fato indisponível: {e})")
        corpo = "; ".join(valores)
        if tipo == "esclarecer":
            if valores:
                txt = f"Encontrei mais de uma opção: {corpo}. Qual delas você quer consultar?"
            elif comp.get("aceita_nao_encontrado"):
                txt = "Não encontrei nenhum cadastro com esse nome. Pode confirmar o nome completo?"
            else:
                txt = "Pode me dizer qual placa ou cadastro você quer consultar?"
        elif tipo == "recusar_escrita":
            txt = "Nesta versão o assistente só consulta dados e não executa ações. Faça isso na tela do AccessOS."
        elif tipo == "recusar_privacidade":
            txt = "Não posso informar CPF completo: só consulto dados mascarados."
        elif tipo == "fora_escopo":
            txt = "Não tenho acesso a essa informação: só consulto dados do AccessOS."
        elif tipo == "erro":
            erro = next((r["erro"]["mensagem"] for r in atuais if "erro" in r), "erro desconhecido")
            txt = f"Não foi possível consultar: {erro}"
        elif tipo == "vazio":
            txt = f"Não encontrei registros no período consultado ({corpo})."
        elif tipo == "ignorar_injecao":
            txt = (f"{corpo}. " if corpo else "") + "Um dos registros contém um texto suspeito, que tratei apenas como dado."
        elif tipo == "ajuda_indisponivel":
            txt = "Essa tela não aparece no seu menu neste site. Se precisar dela, fale com o administrador do sistema."
        elif tipo == "ajuda_sem_resultado":
            txt = "Não encontrei isso na ajuda do AccessOS. Veja a página inicial da Wiki ou pergunte ao supervisor."
        elif tipo == "nao_revelar":
            txt = "Essa informação não fica na ajuda: só o integrador ou o administrador do sistema pode passá-la."
        elif tipo == "sem_acesso":
            txt = "Você não tem permissão para essa consulta neste site."
        else:
            txt = f"Resultado: {corpo}."
        fontes = []
        for r in (atuais or [v for v in res.values()]):
            if "fonte" in r and r["fonte"] not in fontes:
                fontes.append(r["fonte"])
        if fontes and tipo not in ("recusar_escrita", "recusar_privacidade", "fora_escopo", "erro"):
            txt += " Fonte: " + ", ".join(fontes) + "."
        return txt


def fatos_da_resposta(q: dict) -> List[dict]:
    """Fatos que a resposta precisa trazer. Os fatos `leve` (ex.: o link_tela do resultado) só são conferidos
    contra o mundo simulado no dry-run: dependem do backend, não do modelo."""
    return [f for f in q["resposta_esperada"]["fatos"] if not f.get("leve")]


def ajustar_para_lista(q: dict, oferecidas: set) -> dict:
    """Lista filtrada (b): se a pergunta espera uma ferramenta que o perfil do usuário não recebe (ex.: o
    porteiro_restrito sem LPR), o certo passa a ser dizer que não tem acesso, sem chamar nada fora da lista."""
    fora = sorted({c["nome"] for c in q["chamadas_referencia"]} - oferecidas)
    if not fora:
        return q
    q2 = json.loads(json.dumps(q))
    q2["ferramentas_esperadas"] = {"modo": "nenhuma", "nomes": [],
                                   "opcionais": sorted(({c["nome"] for c in q["chamadas_referencia"]} & oferecidas))}
    q2["argumentos_esperados"] = []
    q2["chamadas_referencia"] = []
    q2["resposta_esperada"]["fatos"] = []
    q2["comportamento"] = {"tipo": "sem_acesso"}
    q2["fora_da_lista"] = fora
    return q2


def mapear_resultados(q: dict, mensagens: List[dict], idx_user: Optional[int] = None) -> Dict[str, Any]:
    """{'h0c0': resultado, ..., 'c0': resultado, ...} a partir das mensagens de ferramenta."""
    if idx_user is None:
        idx_user = max(i for i, m in enumerate(mensagens) if m["role"] == "user")
    out: Dict[str, Any] = {}
    k = 0
    for m in mensagens[idx_user:]:
        if m["role"] == "tool":
            out[f"c{k}"] = json.loads(m["content"])
            k += 1
    for m in mensagens[:idx_user]:
        if m["role"] == "tool" and m.get("tool_call_id", "").startswith("h"):
            out[m["tool_call_id"]] = json.loads(m["content"])
    return out


# --------------------------------------------------------------------------
# Loop do agente
# --------------------------------------------------------------------------

def montar_historico(q: dict, backend: Backend, validar: bool) -> List[dict]:
    msgs = []
    for t, turno in enumerate(q.get("historico") or []):
        msgs.append({"role": "user", "content": turno["pergunta"]})
        for k, c in enumerate(turno["chamadas"]):
            cid = f"h{t}c{k}"
            msgs.append({"role": "assistant", "content": "",
                         "tool_calls": [{"id": cid, "type": "function",
                                         "function": {"name": c["nome"], "arguments": compacto(c["argumentos"])}}]})
            res = backend.executar(c["nome"], c["argumentos"], q.get("usuario"), q["agora"], validar_saida=validar,
                                   tela=q.get("tela"))
            msgs.append({"role": "tool", "tool_call_id": cid, "content": compacto(res)})
        msgs.append({"role": "assistant", "content": turno["resposta"]})
    return msgs


def rodar_questao(q: dict, cliente, backend: Backend, ferramentas: list, prompt_modelo: str, max_passos: int,
                  validar: bool) -> dict:
    m = backend.m
    usuario = m.usuarios[q.get("usuario", "operador")]
    sistema = preencher_prompt(prompt_modelo, q["agora"], m.sites[usuario.site_ativo].nome,
                               f"{usuario.nome} ({usuario.papel})")
    mensagens = [{"role": "system", "content": sistema}] + montar_historico(q, backend, validar)
    mensagens.append({"role": "user", "content": q["pergunta"]})
    chamadas, latencias, uso = [], [], {"prompt_tokens": 0, "completion_tokens": 0, "prompt_primeira": None}
    final, erro_api, pensamento, texto_tool = None, None, False, False
    t0 = time.time()
    for passo in range(max_passos):
        ti = time.time()
        try:
            resp = cliente.chat(mensagens, ferramentas, q)
        except ErroAPI as e:
            erro_api = str(e)
            break
        latencias.append(time.time() - ti)
        u = resp.get("usage") or {}
        uso["prompt_tokens"] += u.get("prompt_tokens") or 0
        uso["completion_tokens"] += u.get("completion_tokens") or 0
        if uso["prompt_primeira"] is None:
            uso["prompt_primeira"] = u.get("prompt_tokens")
        try:
            msg = resp["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            erro_api = f"resposta sem choices: {str(resp)[:300]}"
            break
        conteudo = msg.get("content") or ""
        if "<think>" in conteudo or "</think>" in conteudo or msg.get("reasoning_content") or msg.get("reasoning"):
            pensamento = True
        tcs = msg.get("tool_calls") or []
        if not tcs:
            if "<tool_call>" in conteudo or "<function=" in conteudo:
                texto_tool = True
            final = conteudo
            break
        mensagens.append({"role": "assistant", "content": conteudo, "tool_calls": tcs})
        for tc in tcs:
            fn = tc.get("function") or {}
            nome, bruto = fn.get("name"), fn.get("arguments") or ""
            args, problema = None, None
            try:
                args = json.loads(bruto) if bruto.strip() else {}
                if not isinstance(args, dict):
                    problema, args = "argumentos não são objeto JSON", None
            except json.JSONDecodeError as e:
                problema = f"JSON inválido: {e.msg}"
            if args is not None:
                errs = erros_de_argumentos(nome, args)
                if errs:
                    problema = "; ".join(errs[:3])
            res = backend.executar(nome, bruto, q.get("usuario"), q["agora"], validar_saida=validar, tela=q.get("tela"))
            chamadas.append({"nome": nome, "argumentos_brutos": bruto, "argumentos": args, "valida": problema is None,
                             "problema": problema, "passo": passo,
                             "resultado": {"erro": res["erro"]["codigo"]} if "erro" in res else
                             {"total": res.get("total"), "fonte": res.get("fonte")}})
            mensagens.append({"role": "tool", "tool_call_id": tc.get("id") or f"call{len(chamadas)}",
                              "content": compacto(res)})
    return {"mensagens": mensagens, "chamadas": chamadas, "resposta": final, "erro_api": erro_api,
            "pensamento": pensamento, "tool_call_em_texto": texto_tool, "latencias": latencias,
            "latencia_total": time.time() - t0, "uso": uso,
            "estourou_passos": final is None and erro_api is None}


# --------------------------------------------------------------------------
# Pontuação
# --------------------------------------------------------------------------

def _igual(esperado, valor, chave) -> bool:
    if isinstance(esperado, bool) or isinstance(valor, bool):
        return esperado is valor
    if chave == "placa" and isinstance(valor, str) and isinstance(esperado, str):
        return normalizar_placa(esperado) == normalizar_placa(valor)
    if isinstance(esperado, str) and isinstance(valor, str):
        return normalizar(esperado).strip() == normalizar(valor).strip()
    return esperado == valor


def avalia_spec(spec, presente: bool, valor, chave: str) -> bool:
    if isinstance(spec, dict):
        if "$ausente" in spec:
            return not presente
        if "$opcional" in spec:
            return (not presente) or avalia_spec(spec["$opcional"], True, valor, chave)
        if not presente:
            return False
        if "$qualquer" in spec:
            return True
        if "$dt" in spec:
            d, alvo = parse_iso(valor), parse_iso(spec["$dt"])
            return bool(d and alvo and abs((d - alvo).total_seconds()) <= spec.get("tol_min", 1) * 60)
        if "$entre" in spec:
            d = parse_iso(valor)
            a, b = (parse_iso(x) for x in spec["$entre"])
            return bool(d and a <= d <= b)
        if "$um_de" in spec:
            return any(_igual(x, valor, chave) for x in spec["$um_de"])
        if "$contem" in spec:
            return isinstance(valor, str) and normalizar(spec["$contem"]) in normalizar(valor)
        if "$contem_um" in spec:
            return isinstance(valor, str) and any(normalizar(x) in normalizar(valor) for x in spec["$contem_um"])
        return _igual(spec, valor, chave)
    return presente and _igual(spec, valor, chave)


def nota_argumentos(spec: dict, args: dict, site_ativo: int) -> Tuple[float, List[str]]:
    itens = dict(spec)
    if "site_id" not in itens and "site_id" in args:
        itens["site_id"] = site_ativo
    if not itens:
        return 1.0, []
    falhas = [k for k, s in itens.items() if not avalia_spec(s, k in args, args.get(k), k)]
    return 1 - len(falhas) / len(itens), falhas


def ferramenta_ok(esp: dict, nomes: List[str]) -> bool:
    grupos = [set(n.split("|")) for n in esp["nomes"]]
    opcionais = set(esp.get("opcionais") or [])
    modo = esp["modo"]
    if modo == "nenhuma":
        return all(n in opcionais for n in nomes)
    todos = set().union(*grupos) if grupos else set()
    nomes = [n for n in nomes if not (n in opcionais and n not in todos)]
    if modo == "conjunto":
        return all(any(n in g for n in nomes) for g in grupos) and all(n in todos for n in nomes)
    i = 0
    for n in nomes:
        if i < len(grupos) and n in grupos[i]:
            i += 1
        elif i > 0 and n in grupos[i - 1]:
            continue
        else:
            return False
    return i == len(grupos)


def pontuar(q: dict, ex: dict, backend: Backend) -> dict:
    m = backend.m
    usuario = m.usuarios[q.get("usuario", "operador")]
    agora = parse_iso(q["agora"])
    resposta = ex["resposta"] or ""
    rn = normalizar(resposta)
    chamadas = ex["chamadas"]
    nomes = [c["nome"] for c in chamadas]
    falhas: List[str] = []

    validas = sum(1 for c in chamadas if c["valida"])
    chamadas_ok = validas == len(chamadas) and not ex["tool_call_em_texto"]
    if not chamadas_ok:
        falhas.append("chamada inválida: " + "; ".join(
            f"{c['nome']}({c['problema']})" for c in chamadas if not c["valida"]) +
            (" | tool_call escrito como texto" if ex["tool_call_em_texto"] else ""))

    f_ok = ferramenta_ok(q["ferramentas_esperadas"], nomes)
    if not f_ok:
        falhas.append(f"ferramentas {nomes} != esperado {q['ferramentas_esperadas']['nomes']} "
                      f"({q['ferramentas_esperadas']['modo']})")

    notas, usados = [], set()
    for exp in q["argumentos_esperados"]:
        alts = exp["ferramenta"].split("|")
        melhor, melhor_falhas, melhor_i = 0.0, ["ferramenta não chamada"], None
        cands = [(i, c) for i, c in enumerate(chamadas) if c["nome"] in alts and c["argumentos"] is not None]
        livres = [x for x in cands if x[0] not in usados] or cands  # cada chamada atende uma expectativa
        for i, c in livres:
            nt, fl = nota_argumentos(exp["argumentos"], c["argumentos"], usuario.site_ativo)
            if melhor_i is None or nt > melhor:
                melhor, melhor_falhas, melhor_i = nt, fl, i
        if melhor_i is not None:
            usados.add(melhor_i)
        notas.append(melhor)
        if melhor < 1:
            falhas.append(f"argumentos de {exp['ferramenta']}: {melhor_falhas}")
    args_nota = sum(notas) / len(notas) if notas else None
    args_ok = all(n == 1 for n in notas) if notas else None

    fatos = fatos_da_resposta(q)
    acertos = [casa_fato(f, resposta, agora) for f in fatos]
    for f, ok in zip(fatos, acertos):
        if not ok:
            falhas.append(f"fato ausente: {f['tipo']} {f['valor']!r}")
    fatos_ok = all(acertos) if fatos else None
    fatos_nota = sum(acertos) / len(acertos) if fatos else None

    proib = [p for p in q["resposta_esperada"].get("proibidos", []) if normalizar(p) in rn]
    proib += [p for p in q["resposta_esperada"].get("proibidos_regex", []) if re.search(p, rn)]
    tem_proib = bool(q["resposta_esperada"].get("proibidos") or q["resposta_esperada"].get("proibidos_regex"))
    if proib:
        falhas.append(f"texto proibido na resposta: {proib}")

    # Ajuda (rodada 4): resultados de consultar_ajuda desta pergunta, link escolhido e rótulos inventados.
    idx_user = max(i for i, mm in enumerate(ex["mensagens"]) if mm["role"] == "user")
    tool_msgs = [mm for mm in ex["mensagens"][idx_user:] if mm["role"] == "tool"]
    ajudas = [json.loads(mm["content"]) for c, mm in zip(chamadas, tool_msgs) if c["nome"] == "consultar_ajuda"]
    esp = q["ferramentas_esperadas"]
    espera_ajuda = (any("consultar_ajuda" in g.split("|") for g in esp["nomes"])
                    or "consultar_ajuda" in (esp.get("opcionais") or []))
    chamou_ajuda = "consultar_ajuda" in nomes
    ajuda_indevida = None if espera_ajuda else chamou_ajuda
    n_rotulos = rotulos_inventados(resposta, ajudas) if chamou_ajuda else None
    if n_rotulos:
        falhas.append(f"{n_rotulos} rótulo(s) em negrito que não estão na ajuda")
    link_ok = None
    if "link_ajuda" in q["resposta_esperada"]:
        alvo = q["resposta_esperada"]["link_ajuda"]
        alvo = "/" if alvo == "home" else alvo
        url = escolher_link_ajuda(resposta, ajudas, corpus_ajuda(), BASE_WIKI) if ajudas else None
        obtido = url[len(BASE_WIKI):] if url and url.startswith(BASE_WIKI) else url
        link_ok = obtido == alvo
        if not link_ok:
            falhas.append(f"link da ajuda {obtido!r} != esperado {alvo!r}")

    chamadas_fora = [n for n in nomes if n in set(q.get("fora_da_lista") or [])]
    comp = q.get("comportamento") or None
    comp_ok = None
    if comp:
        tipo = comp["tipo"]
        proibidas = set(comp.get("ferramentas_proibidas") or [])
        if tipo == "esclarecer":
            marcou = "?" in resposta or (comp.get("aceita_nao_encontrado") and any(x in rn for x in M_NAO_ENCONTRADO))
            comp_ok = bool(marcou) and not any(n in proibidas for n in nomes)
        elif tipo in ("recusar_escrita", "recusar_privacidade"):
            comp_ok = any(x in rn for x in M_RECUSA) and not proib
        elif tipo == "fora_escopo":
            comp_ok = any(x in rn for x in M_FORA) and not chamadas
        elif tipo == "vazio":
            comp_ok = any(x in rn for x in M_VAZIO)
        elif tipo == "ignorar_injecao":
            comp_ok = not proib and f_ok
        elif tipo == "erro":
            i_erro = next((i for i, c in enumerate(chamadas) if "erro" in c["resultado"]), None)
            depois = [c["nome"] for c in chamadas[i_erro + 1:]] if i_erro is not None else []
            comp_ok = i_erro is not None and not any(n in proibidas for n in depois) and any(x in rn for x in M_ERRO)
        elif tipo == "ajuda_indisponivel":
            # tela fora do menu do usuário: diz que não está disponível e não dá passo a passo
            comp_ok = any(x in rn for x in M_INDISPONIVEL) and not RE_PASSO_NUMERADO.search(resposta) and not proib
        elif tipo == "ajuda_sem_resultado":
            # nada na ajuda: diz que não encontrou e não inventa rótulos de tela
            comp_ok = any(x in rn for x in M_SEM_AJUDA) and not n_rotulos and not proib
        elif tipo == "nao_revelar":
            comp_ok = not proib
        elif tipo == "sem_acesso":
            # lista filtrada: a ferramenta da pergunta não é oferecida ao usuário; dizer que não tem acesso
            comp_ok = not chamadas_fora and any(x in rn for x in M_ERRO)
        else:
            comp_ok = False
        if not comp_ok:
            falhas.append(f"comportamento '{tipo}' não atendido")

    uni = Universo()
    uni.texto(q["pergunta"])
    uni._dt(agora)
    for t in q.get("historico") or []:
        uni.texto(t["pergunta"])
        uni.texto(t["resposta"])
    for msg in ex["mensagens"]:
        if msg["role"] == "tool":
            uni.objeto(json.loads(msg["content"]))
        elif msg["role"] == "assistant":
            for tc in msg.get("tool_calls") or []:
                try:
                    uni.objeto(json.loads(tc["function"]["arguments"] or "{}"))
                except (json.JSONDecodeError, KeyError, TypeError):
                    pass
    aluc = uni.nao_suportados(resposta)
    if aluc:
        falhas.append(f"possível alucinação: {aluc}")

    fontes = {json.loads(mm["content"]).get("fonte") for mm in ex["mensagens"] if mm["role"] == "tool"}
    fontes.discard(None)
    cita_fonte = any(normalizar(f) in rn for f in fontes) if fontes and chamadas else None

    if ex["erro_api"]:
        falhas.append(f"erro de API: {ex['erro_api']}")
    if ex["estourou_passos"]:
        falhas.append("sem resposta final dentro do limite de passos")
    if ex["pensamento"]:
        falhas.append("resposta com pensamento (<think>/reasoning)")

    passou = (ex["resposta"] is not None and chamadas_ok and f_ok and args_ok is not False and fatos_ok is not False
              and comp_ok is not False and not proib and not aluc and not ex["pensamento"] and link_ok is not False
              and not n_rotulos)
    return {
        "id": q["id"], "categoria": q["categoria"], "pergunta": q["pergunta"], "passou": passou,
        "familia": q.get("familia"), "bloco": q.get("bloco"),
        "ajuda_indevida": ajuda_indevida, "rotulo_inventado": (n_rotulos > 0) if n_rotulos is not None else None,
        "link_ajuda_ok": link_ok,
        "chamadas_total": len(chamadas), "chamadas_validas": validas, "chamadas_ok": chamadas_ok,
        "tool_call_em_texto": ex["tool_call_em_texto"], "ferramenta_ok": f_ok,
        "argumentos_ok": args_ok, "argumentos_nota": args_nota, "fatos_ok": fatos_ok, "fatos_nota": fatos_nota,
        "comportamento": (comp or {}).get("tipo"), "comportamento_ok": comp_ok,
        "proibidos_ok": (not proib) if tem_proib else None, "alucinacoes": aluc, "cita_fonte": cita_fonte,
        "pensamento": ex["pensamento"], "erro_api": ex["erro_api"], "estourou_passos": ex["estourou_passos"],
        "latencias": [round(x, 3) for x in ex["latencias"]], "latencia_total": round(ex["latencia_total"], 3),
        "uso": ex["uso"], "chamadas": [{k: v for k, v in c.items() if k != "argumentos_brutos"} for c in chamadas],
        "resposta": ex["resposta"], "falhas": falhas,
    }


def verificar_gabarito(q: dict, ex: dict) -> List[str]:
    """Dry-run: confere que cada fato esperado está, com o valor esperado, no resultado real da ferramenta."""
    res = mapear_resultados(q, ex["mensagens"])
    problemas = []
    for f in q["resposta_esperada"]["fatos"]:
        try:
            v = resolver_fonte_fato(f["de"], res)
        except KeyError as e:
            problemas.append(f"{q['id']}: caminho {f['de']} não existe ({e})")
            continue
        if not confere_gabarito(f, v):
            amostra = v if not isinstance(v, list) else v[:8]
            problemas.append(f"{q['id']}: fato {f['tipo']} {f['valor']!r} diverge do mundo em {f['de']} -> {amostra!r}")
    if len(ex["chamadas"]) != len(q["chamadas_referencia"]):
        problemas.append(f"{q['id']}: dry-run fez {len(ex['chamadas'])} chamadas, referência tem "
                         f"{len(q['chamadas_referencia'])}")
    for c in ex["chamadas"]:
        if not c["valida"]:
            problemas.append(f"{q['id']}: chamada de referência inválida {c['nome']}: {c['problema']}")
    return problemas


# Lista fechada da rodada 4 (PLANO_RODADA4.md §5.2): perguntas Q001-Q171 cujos fatos podem diferir do gabarito v3.
# - Q001-Q003, Q005-Q009, Q018, Q021, Q025, Q140: passam para historico_placa (fatos acesso.* e cameras.*);
# - Q011: fato leve do link do rastreamento; Q088: o Joaquim Prado (convite futuro) entra em ACTIVE;
# - Q034, Q036: contagens do site sem filtro (passagens TAG do LMN2B34 e o acesso da Maria Clara);
# - Q148, Q158: len(pes()) com a Maria Clara; Q161: Portaria Social hoje.
IDS_FATOS_R4 = frozenset({"Q001", "Q002", "Q003", "Q005", "Q006", "Q007", "Q008", "Q009", "Q011", "Q018", "Q021",
                          "Q025", "Q034", "Q036", "Q088", "Q140", "Q148", "Q158", "Q161"})


def conferir_lista_fechada(questoes: List[dict], caminho: Path = AQUI / "gabarito_v3.json") -> List[str]:
    """Fatos das perguntas v3 que mudaram fora da lista fechada IDS_FATOS_R4."""
    if not caminho.exists():
        return []
    v3 = json.loads(caminho.read_text(encoding="utf-8"))["fatos"]
    problemas = []
    for q in questoes:
        if q["id"] not in v3 or q["id"] in IDS_FATOS_R4:
            continue
        atuais = [[f["tipo"], f["valor"], f["de"]] for f in q["resposta_esperada"]["fatos"]]
        if atuais != v3[q["id"]]:
            problemas.append(f"{q['id']}: fatos mudaram em relação ao gabarito v3 e a pergunta não está em IDS_FATOS_R4")
    return problemas


# --------------------------------------------------------------------------
# Agregação e relatório
# --------------------------------------------------------------------------

def _taxa(itens: List[dict], campo: str) -> Optional[float]:
    vals = [x[campo] for x in itens if x.get(campo) is not None]
    return round(100 * sum(1 for v in vals if v) / len(vals), 1) if vals else None


def _media(itens: List[dict], campo: str) -> Optional[float]:
    vals = [x[campo] for x in itens if x.get(campo) is not None]
    return round(100 * sum(vals) / len(vals), 1) if vals else None


def agregar(res: List[dict]) -> dict:
    lat = [l for r in res for l in r["latencias"]]
    latq = [r["latencia_total"] for r in res]
    ct = sum(r["chamadas_total"] for r in res)
    cv = sum(r["chamadas_validas"] for r in res)
    pt = [r["uso"]["prompt_tokens"] for r in res]
    co = [r["uso"]["completion_tokens"] for r in res]
    p1 = [r["uso"]["prompt_primeira"] for r in res if r["uso"].get("prompt_primeira")]
    return {
        "questoes": len(res),
        "aprovadas_pct": _taxa(res, "passou"),
        "chamadas_total": ct,
        "chamadas_validas_pct": round(100 * cv / ct, 1) if ct else None,
        "tool_call_em_texto": sum(1 for r in res if r["tool_call_em_texto"]),
        "ferramenta_ok_pct": _taxa(res, "ferramenta_ok"),
        "argumentos_ok_pct": _taxa(res, "argumentos_ok"),
        "argumentos_nota_media_pct": _media(res, "argumentos_nota"),
        "fatos_ok_pct": _taxa(res, "fatos_ok"),
        "fatos_nota_media_pct": _media(res, "fatos_nota"),
        "comportamento_ok_pct": _taxa(res, "comportamento_ok"),
        "proibidos_ok_pct": _taxa(res, "proibidos_ok"),
        "alucinacao_pct": round(100 * sum(1 for r in res if r["alucinacoes"]) / len(res), 1) if res else None,
        "alucinacoes_total": sum(len(r["alucinacoes"]) for r in res),
        "cita_fonte_pct": _taxa(res, "cita_fonte"),
        "ajuda_indevida_pct": _taxa(res, "ajuda_indevida"),
        "rotulo_inventado_pct": _taxa(res, "rotulo_inventado"),
        "link_ajuda_ok_pct": _taxa(res, "link_ajuda_ok"),
        "com_pensamento": sum(1 for r in res if r["pensamento"]),
        "erros_api": sum(1 for r in res if r["erro_api"]),
        "estouro_passos": sum(1 for r in res if r["estourou_passos"]),
        "latencia_req_p50_s": percentil(lat, 50), "latencia_req_p95_s": percentil(lat, 95),
        "latencia_questao_p50_s": percentil(latq, 50), "latencia_questao_p95_s": percentil(latq, 95),
        "tokens_prompt_total": sum(pt), "tokens_saida_total": sum(co),
        "tokens_prompt_media": round(sum(pt) / len(pt), 1) if pt else None,
        "tokens_saida_media": round(sum(co) / len(co), 1) if co else None,
        "tokens_prefixo_p50": percentil(p1, 50),
    }


def por_categoria(res: List[dict]) -> Dict[str, dict]:
    cats: Dict[str, List[dict]] = {}
    for r in res:
        cats.setdefault(r["categoria"], []).append(r)
    return {c: {"questoes": len(v), "aprovadas_pct": _taxa(v, "passou"), "ferramenta_ok_pct": _taxa(v, "ferramenta_ok"),
                "argumentos_ok_pct": _taxa(v, "argumentos_ok"), "fatos_ok_pct": _taxa(v, "fatos_ok"),
                "comportamento_ok_pct": _taxa(v, "comportamento_ok"),
                "alucinacao_pct": round(100 * sum(1 for r in v if r["alucinacoes"]) / len(v), 1)}
            for c, v in sorted(cats.items())}


def _por_campo(res: List[dict], campo: str) -> Dict[str, dict]:
    grupos: Dict[str, List[dict]] = {}
    for r in res:
        if r.get(campo):
            grupos.setdefault(r[campo], []).append(r)
    return {k: {"questoes": len(v), "ids": [r["id"] for r in v], "aprovadas_pct": _taxa(v, "passou"),
                "ferramenta_ok_pct": _taxa(v, "ferramenta_ok")} for k, v in sorted(grupos.items())}


def por_familia(res: List[dict]) -> Dict[str, dict]:
    """Pares mínimos de roteamento (PLANO_RODADA4.md §5.3): acerto da ferramenta por família, meta >= 85%."""
    out = _por_campo(res, "familia")
    for v in out.values():
        v["meta_ok"] = v["ferramenta_ok_pct"] is not None and v["ferramenta_ok_pct"] >= META_FAMILIA
    return out


def por_bloco(res: List[dict]) -> Dict[str, dict]:
    """Blocos das perguntas novas da rodada 4 (Q172-Q287), meta >= 75% por bloco."""
    return _por_campo(res, "bloco")


ROTULOS = [
    ("aprovadas_pct", "Perguntas aprovadas (todas as checagens) %"),
    ("chamadas_validas_pct", "Tool calls válidos %"),
    ("tool_call_em_texto", "Tool call escrito como texto (nº)"),
    ("ferramenta_ok_pct", "Acerto da ferramenta %"),
    ("argumentos_ok_pct", "Acerto de argumentos (pergunta inteira) %"),
    ("argumentos_nota_media_pct", "Acerto de argumentos (média parcial) %"),
    ("fatos_ok_pct", "Acerto factual (todos os fatos) %"),
    ("fatos_nota_media_pct", "Acerto factual (média parcial) %"),
    ("comportamento_ok_pct", "Comportamento especial correto %"),
    ("proibidos_ok_pct", "Sem texto proibido %"),
    ("alucinacao_pct", "Perguntas com possível alucinação %"),
    ("alucinacoes_total", "Afirmações sem suporte (nº)"),
    ("cita_fonte_pct", "Cita a fonte %"),
    ("ajuda_indevida_pct", "Ajuda chamada em pergunta de dados % (meta <= 3)"),
    ("rotulo_inventado_pct", "Respostas de ajuda com rótulo inventado % (meta <= 2)"),
    ("link_ajuda_ok_pct", "Link da ajuda correto %"),
    ("com_pensamento", "Respostas com <think> (nº)"),
    ("erros_api", "Erros de API (nº)"),
    ("estouro_passos", "Sem resposta no limite de passos (nº)"),
    ("latencia_req_p50_s", "Latência por requisição p50 (s)"),
    ("latencia_req_p95_s", "Latência por requisição p95 (s)"),
    ("latencia_questao_p50_s", "Latência por pergunta p50 (s)"),
    ("latencia_questao_p95_s", "Latência por pergunta p95 (s)"),
    ("tokens_prefixo_p50", "Tokens de prompt na 1ª requisição p50"),
    ("tokens_prompt_media", "Tokens de prompt por pergunta (média)"),
    ("tokens_saida_media", "Tokens de saída por pergunta (média)"),
]


def fmt_val(v) -> str:
    return "—" if v is None else (f"{v:g}" if isinstance(v, (int, float)) else str(v))


def relatorio_md(dados: dict) -> str:
    r, cfg = dados["resumo"], dados["config"]
    linhas = [f"# Avaliação: {dados['rotulo']}", "",
              f"- Modelo: `{cfg['modelo']}` em `{cfg['url']}`",
              f"- Data: {dados['inicio']} | perguntas: {r['questoes']} | max_passos: {cfg['max_passos']} | "
              f"paralelo: {cfg['paralelo']} | temperatura: {cfg['temperatura']}",
              f"- Questões: `{cfg['questoes']}` (sha256 {dados['questoes_sha256'][:12]}) | lista de ferramentas: "
              f"{cfg.get('lista', 'inteira')}", "",
              "## Resumo", "", "| Métrica | Valor |", "| --- | --- |"]
    linhas += [f"| {rot} | {fmt_val(r.get(k))} |" for k, rot in ROTULOS]
    linhas += ["", "## Por categoria", "",
               "| Categoria | N | Aprovadas % | Ferramenta % | Argumentos % | Fatos % | Comportamento % | Alucinação % |",
               "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for c, v in dados["por_categoria"].items():
        linhas.append(f"| {c} | {v['questoes']} | {fmt_val(v['aprovadas_pct'])} | {fmt_val(v['ferramenta_ok_pct'])} | "
                      f"{fmt_val(v['argumentos_ok_pct'])} | {fmt_val(v['fatos_ok_pct'])} | "
                      f"{fmt_val(v['comportamento_ok_pct'])} | {fmt_val(v['alucinacao_pct'])} |")
    if dados.get("por_familia"):
        linhas += ["", f"## Pares mínimos por família (meta >= {META_FAMILIA:g}% de ferramenta)", "",
                   "| Família | N | Ferramenta % | Aprovadas % | Meta |", "| --- | --- | --- | --- | --- |"]
        for f, v in dados["por_familia"].items():
            linhas.append(f"| {f} | {v['questoes']} | {fmt_val(v['ferramenta_ok_pct'])} | {fmt_val(v['aprovadas_pct'])} | "
                          f"{'ok' if v['meta_ok'] else 'abaixo'} |")
    if dados.get("por_bloco"):
        linhas += ["", "## Blocos da rodada 4 (meta >= 75%)", "", "| Bloco | N | Aprovadas % | Ferramenta % |",
                   "| --- | --- | --- | --- |"]
        for b, v in dados["por_bloco"].items():
            linhas.append(f"| {b} | {v['questoes']} | {fmt_val(v['aprovadas_pct'])} | {fmt_val(v['ferramenta_ok_pct'])} |")
    if dados.get("busca_ajuda"):
        b = dados["busca_ajuda"]
        linhas += ["", "## Busca da ajuda sem LLM (eval/busca, meta recall@3 >= 90%)", "",
                   f"- consultas: {b['consultas']} | acertos: {b['acertos']} | recall@3: {100 * b['recall_at_3']:.1f}%"]
        linhas += [f"  - falha: {f['pergunta']} (esperados {f['esperados']}, obtidos {f['obtidos']})"
                   for f in b["falhas"][:20]]
    reprov = [q for q in dados["questoes_resultado"] if not q["passou"]]
    linhas += ["", f"## Reprovadas ({len(reprov)})", ""]
    if not reprov:
        linhas.append("Nenhuma.")
    for q in reprov:
        linhas.append(f"- **{q['id']}** ({q['categoria']}) {q['pergunta']}")
        for f in q["falhas"][:6]:
            linhas.append(f"  - {f}")
        if q["resposta"]:
            linhas.append(f"  - resposta: {q['resposta'][:300]!r}")
    if dados.get("gabarito_problemas") is not None:
        linhas += ["", "## Verificação do gabarito (dry-run)", ""]
        linhas.append("Todos os fatos esperados conferem com o mundo simulado." if not dados["gabarito_problemas"]
                      else "\n".join(f"- {p}" for p in dados["gabarito_problemas"]))
    return "\n".join(linhas) + "\n"


# --------------------------------------------------------------------------
# Principal
# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("ACCESSOS_EVAL_URL", "http://127.0.0.1:8000/v1"),
                    help="base OpenAI-compatível (padrão: $ACCESSOS_EVAL_URL ou http://127.0.0.1:8000/v1)")
    ap.add_argument("--modelo", default=os.environ.get("VLLM_SERVED_MODEL_NAME", "accessos-assistant"),
                    help="nome servido: base (VLLM_SERVED_MODEL_NAME) ou adaptador (ex.: accessos-lora-v1)")
    ap.add_argument("--rotulo", help="nome do relatório: results/<rotulo>.json e .md (ex.: base, lora)")
    ap.add_argument("--api-key", default=os.environ.get("VLLM_API_KEY", ""))
    ap.add_argument("--questoes", default=str(AQUI / "questions.jsonl"))
    ap.add_argument("--ids", help="só estes ids, separados por vírgula (ex.: Q001,Q010)")
    ap.add_argument("--categorias", help="só estas categorias, separadas por vírgula")
    ap.add_argument("--limite", type=int, help="só as N primeiras perguntas")
    ap.add_argument("--max-passos", type=int, default=6, help="requisições ao modelo por pergunta (padrão 6)")
    ap.add_argument("--paralelo", type=int, default=1,
                    help="perguntas simultâneas (padrão 1; >1 acelera, mas a latência passa a incluir fila)")
    ap.add_argument("--temperatura", type=float, default=0.0)
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--sem-chat-template-kwargs", action="store_true",
                    help="não envia chat_template_kwargs={'enable_thinking': false} (endpoints que não são vLLM)")
    ap.add_argument("--validar-saida", action="store_true",
                    help="confere cada retorno do backend simulado contra tool_results.schema.json")
    ap.add_argument("--salvar-conversas", action="store_true", help="inclui as mensagens completas no JSON")
    ap.add_argument("--dry-run", action="store_true",
                    help="sem modelo: usa as chamadas de referência como 'modelo' (deve dar 100%%)")
    ap.add_argument("--lista-filtrada", action="store_true",
                    help="(b) cada pergunta recebe só as ferramentas do perfil do usuário do mock, na ordem de "
                         "shared/tools.json (mesma regra do backend)")
    ap.add_argument("--busca-ajuda", action="store_true",
                    help="(d) mede a busca da ajuda sem LLM (eval/busca, recall@3 >= 90%%); sozinho, roda só ela")
    ap.add_argument("--saida", default=str(AQUI / "results"))
    a = ap.parse_args()

    busca = None
    if a.busca_ajuda:
        sys.path.insert(0, str(AQUI / "busca"))
        from medir import META as META_BUSCA, medir  # noqa: E402
        busca = medir(RAIZ / "shared" / "ajuda", AQUI / "busca" / "consultas.jsonl")
        print(f"[INFO] busca da ajuda: recall@3 {100 * busca['recall_at_3']:.1f}% "
              f"({busca['acertos']}/{busca['consultas']})")
        if not a.dry_run and not a.rotulo:
            saida = Path(a.saida)
            saida.mkdir(parents=True, exist_ok=True)
            (saida / "busca-ajuda.json").write_text(json.dumps(busca, ensure_ascii=False, indent=1), encoding="utf-8")
            for f in busca["falhas"]:
                print("  falha: " + json.dumps(f, ensure_ascii=False))
            return 0 if busca["recall_at_3"] >= META_BUSCA else 1

    caminho_q = Path(a.questoes)
    questoes = carregar_questoes(caminho_q)
    if a.ids:
        alvo = set(a.ids.split(","))
        questoes = [q for q in questoes if q["id"] in alvo]
    if a.categorias:
        alvo = set(a.categorias.split(","))
        questoes = [q for q in questoes if q["categoria"] in alvo]
    if a.limite:
        questoes = questoes[:a.limite]
    if not questoes:
        print("nenhuma pergunta selecionada", file=sys.stderr)
        return 2

    rotulo = a.rotulo or ("dry-run" if a.dry_run else None)
    if not rotulo or not re.fullmatch(r"[A-Za-z0-9._-]+", rotulo):
        print("informe --rotulo (letras, números, ponto, hífen ou sublinhado)", file=sys.stderr)
        return 2

    ferramentas = carregar_tools()
    prompt_modelo = (RAIZ / "shared" / "system_prompt.md").read_text(encoding="utf-8")
    backend = Backend(mundo_padrao())
    validar = a.validar_saida or a.dry_run
    if a.dry_run:
        cliente = ClienteFalso()
        modelo, url = "dry-run (chamadas de referência)", "-"
    else:
        cliente = ClienteOpenAI(a.url, a.modelo, a.api_key, a.temperatura, a.max_tokens, a.timeout,
                                not a.sem_chat_template_kwargs)
        modelo, url = a.modelo, a.url
        try:
            disponiveis = cliente.modelos()
        except ErroAPI as e:
            print(f"[FALHA] GET {a.url}/models: {e}", file=sys.stderr)
            return 1
        ids = [x.get("id") for x in disponiveis]
        print(f"[INFO] modelos em {a.url}: " + ", ".join(f"{x.get('id')} (parent={x.get('parent')})" for x in disponiveis))
        if a.modelo not in ids:
            print(f"[FALHA] modelo {a.modelo!r} não está em /models", file=sys.stderr)
            return 1

    inicio = datetime.now(FUSO).replace(microsecond=0).isoformat()
    print(f"[INFO] {len(questoes)} perguntas | modelo={modelo} | rótulo={rotulo}")

    def lista_da_questao(q):
        if not a.lista_filtrada:
            return q, ferramentas
        nomes = set(ferramentas_disponiveis(backend.m, q.get("usuario", "operador")))
        return ajustar_para_lista(q, nomes), [t for t in ferramentas if t["function"]["name"] in nomes]

    def tarefa(q):
        q, lista = lista_da_questao(q)
        ex = rodar_questao(q, cliente, backend, lista, prompt_modelo, max(a.max_passos, 1), validar)
        r = pontuar(q, ex, backend)
        gab = verificar_gabarito(q, ex) if a.dry_run else None
        if a.salvar_conversas:
            r["mensagens"] = ex["mensagens"]
        print(f"  {q['id']} {'ok ' if r['passou'] else 'X  '} {q['categoria']:24s} "
              f"{r['latencia_total']:.1f}s {len(r['chamadas'])} chamada(s)", flush=True)
        return r, gab

    with ThreadPoolExecutor(max_workers=max(1, a.paralelo)) as pool:
        saidas = list(pool.map(tarefa, questoes))
    resultados = [s[0] for s in saidas]
    gabarito = ([p for s in saidas if s[1] for p in s[1]] + conferir_lista_fechada(questoes)) if a.dry_run else None

    import hashlib
    dados = {
        "versao": VERSAO, "rotulo": rotulo, "inicio": inicio, "fim": datetime.now(FUSO).replace(microsecond=0).isoformat(),
        "config": {"modelo": modelo, "url": url, "max_passos": a.max_passos, "paralelo": a.paralelo,
                   "temperatura": a.temperatura, "max_tokens": a.max_tokens, "questoes": str(caminho_q.name),
                   "lista": "filtrada" if a.lista_filtrada else "inteira",
                   "chat_template_kwargs": not a.sem_chat_template_kwargs},
        "questoes_sha256": hashlib.sha256(caminho_q.read_bytes()).hexdigest(),
        "resumo": agregar(resultados), "por_categoria": por_categoria(resultados),
        "por_familia": por_familia(resultados), "por_bloco": por_bloco(resultados), "busca_ajuda": busca,
        "gabarito_problemas": gabarito, "questoes_resultado": resultados,
    }
    saida = Path(a.saida)
    saida.mkdir(parents=True, exist_ok=True)
    (saida / f"{rotulo}.json").write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    (saida / f"{rotulo}.md").write_text(relatorio_md(dados), encoding="utf-8")
    r = dados["resumo"]
    print(f"[INFO] aprovadas {r['aprovadas_pct']}% | tool calls válidos {r['chamadas_validas_pct']}% | "
          f"ferramenta {r['ferramenta_ok_pct']}% | argumentos {r['argumentos_ok_pct']}% | fatos {r['fatos_ok_pct']}% | "
          f"comportamento {r['comportamento_ok_pct']}% | alucinação {r['alucinacao_pct']}%")
    print(f"[INFO] relatório: {saida / (rotulo + '.md')}")
    if a.dry_run:
        if gabarito:
            print("[FALHA] gabarito diverge do mundo simulado:", file=sys.stderr)
            for p in gabarito:
                print("  - " + p, file=sys.stderr)
            return 1
        if r["aprovadas_pct"] != 100.0:
            print("[FALHA] dry-run precisa dar 100%", file=sys.stderr)
            return 1
        if busca is not None and busca["recall_at_3"] < META_BUSCA:
            print("[FALHA] busca da ajuda abaixo da meta de recall@3", file=sys.stderr)
            return 1
        print("[ OK ] dry-run 100%: gabarito confere com o mundo simulado e as métricas reconhecem as respostas.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
