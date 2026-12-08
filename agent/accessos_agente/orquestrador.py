"""Laço do agente (docs/PROTOCOLO_AGENTE.md §3.7): mensagens → (modelo ↔ ferramentas)* → resposta.

- System prompt = shared/system_prompt.md preenchido como no treino; `mensagens` vem
  pronto do backend (histórico + pergunta, formato OpenAI, sem `system`).
- No máximo `cfg.max_passos` requisições ao vLLM; passou disso, erro LIMITE_PASSOS.
- Ferramentas: um lote por passo, argumentos crus (string) para o backend; os
  resultados entram no contexto em JSON compacto, na ordem dos tool_calls. Com a
  lista `ferramentas` do pedido (§3.10), só esses schemas vão ao modelo, na ordem
  de tools.json; sem ela, todos.
- `link_tela`: o último não nulo das ferramentas de dados; o de `consultar_ajuda`
  só vale sem link de dados no pedido. `link_ajuda`: escolhido pelo executor de
  ferramentas locais entre as ajudas do pedido (§3.9).
- Streaming: o texto só é repassado depois que o passo mostra ser de texto (1º
  caractere não branco de `content` sem nenhum delta de tool_calls). Se depois
  disso surgir ferramenta, `Eventos.ao_descartar` manda o PWA apagar o parcial.
- Prazo absoluto (o menor entre `prazo_abs` do backend e `cfg.prazo_total_s`) e
  cancelamento a qualquer momento.
- Erro de conexão ou 5xx do vLLM: uma nova tentativa (só se nada foi mostrado
  ainda no passo), depois MODELO_INDISPONIVEL. HTTP 400 de contexto: CONTEXTO_LONGO.
- O agente não guarda estado; o turno completo volta em `Resultado.mensagens_turno`.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .cliente_vllm import ClienteVLLM, ErroModelo
from .config import Config
from .contrato import ContextoSessao, Contrato, ErroContrato
from .executor import FERRAMENTAS_LOCAIS, ChamadaFerramenta, ErroExecutor, ExecutorDeFerramentas

# Textos usados só pelo CLI/testes; o PWA mostra os textos do backend (§5.2).
MSG_INDISPONIVEL = "O assistente está indisponível no momento. Tente novamente em instantes."
MSG_TEMPO = "A resposta demorou demais. Tente de novo."
MSG_SEM_RESPOSTA = "Não consegui responder agora."

_RE_THINK = re.compile(r"<think>.*?</think>\s*", re.S)
_MARCAS_INVALIDAS = ("<tool_call>", "</tool_call>", "<function=", "<think>", "</think>")

# Códigos de assistant:erro (§3.6) mais os internos CANCELADO, TEMPO_ESGOTADO e DESCARTADO,
# que não geram evento: o backend já encerrou o pedido.
CODIGOS_SEM_EVENTO = {"CANCELADO", "TEMPO_ESGOTADO", "DESCARTADO"}


def compacto(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


@dataclass
class Eventos:
    """Callbacks opcionais para a camada de transporte (rodam na thread do pedido)."""

    ao_delta: Optional[Callable[[str], None]] = None
    ao_descartar: Optional[Callable[[], None]] = None
    ao_ferramenta: Optional[Callable[[str, str, Dict[str, Any]], None]] = None  # (nome, "inicio"|"fim", info)


@dataclass
class Chamada:
    id: str
    nome: str
    argumentos_brutos: str
    passo: int
    resultado_resumo: Dict[str, Any]


@dataclass
class Resultado:
    texto: str                          # resposta final (vazia quando há erro)
    erro: Optional[Dict[str, str]]      # {codigo, mensagem_interna} quando não deu certo
    fontes: List[str]
    link_tela: Optional[str]
    mensagens_turno: List[dict]         # pergunta + assistant/tool + resposta final
    chamadas: List[Chamada]
    passos: int
    latencias_s: List[float]
    ttft_final_s: Optional[float]       # do início do pedido até o 1º texto repassado da resposta final
    duracao_s: float
    uso: Dict[str, int] = field(default_factory=dict)
    tool_call_em_texto: bool = False
    link_ajuda: Optional[str] = None     # link da Wiki escolhido entre as ajudas do pedido (§3.9)
    rotulos_inventados: int = 0          # negritos da resposta ausentes das ajudas (só métrica)
    ferramentas_oferecidas: Optional[int] = None  # quantas ferramentas foram ao modelo (None = todas)

    @property
    def ok(self) -> bool:
        return self.erro is None


# ----------------------------------------------------------------------
# Histórico
# ----------------------------------------------------------------------

def sanear_historico(historico: Optional[List[dict]], max_turnos: int) -> List[dict]:
    """Mantém só mensagens user/assistant/tool bem formadas, cortando nos últimos `max_turnos` turnos.

    O corte é sempre numa mensagem 'user', para nunca separar uma chamada do seu resultado.
    Histórico malformado (tool sem a chamada correspondente etc.) é descartado inteiro."""
    if not historico or max_turnos <= 0:
        return []
    limpo: List[dict] = []
    pendentes: set = set()
    for m in historico:
        if not isinstance(m, dict):
            return []
        papel = m.get("role")
        if papel == "user":
            if pendentes or not isinstance(m.get("content"), str):
                return []
            limpo.append({"role": "user", "content": m["content"]})
        elif papel == "assistant":
            if pendentes:
                return []
            tcs = m.get("tool_calls") or []
            msg: Dict[str, Any] = {"role": "assistant", "content": m.get("content") or ""}
            if not isinstance(msg["content"], str) or not isinstance(tcs, list):
                return []
            if tcs:
                novos = []
                for tc in tcs:
                    fn = (tc or {}).get("function") or {}
                    if not isinstance(tc, dict) or not tc.get("id") or not isinstance(fn.get("name"), str):
                        return []
                    novos.append({"id": str(tc["id"]), "type": "function",
                                  "function": {"name": fn["name"], "arguments": str(fn.get("arguments") or "")}})
                    pendentes.add(str(tc["id"]))
                msg["tool_calls"] = novos
            limpo.append(msg)
        elif papel == "tool":
            cid = str(m.get("tool_call_id") or "")
            if cid not in pendentes or not isinstance(m.get("content"), str):
                return []
            pendentes.discard(cid)
            limpo.append({"role": "tool", "tool_call_id": cid, "content": m["content"]})
        else:
            return []
    if pendentes:
        return []
    inicios = [i for i, m in enumerate(limpo) if m["role"] == "user"]
    if not inicios or inicios[0] != 0:
        return []
    if len(inicios) > max_turnos:
        limpo = limpo[inicios[-max_turnos]:]
    return limpo


def separar_pergunta(mensagens: List[dict]) -> Tuple[List[dict], Optional[str]]:
    """(histórico, pergunta) a partir de `mensagens` do protocolo (última = user)."""
    if not isinstance(mensagens, list) or not mensagens:
        return [], None
    ultima = mensagens[-1]
    if not isinstance(ultima, dict) or ultima.get("role") != "user" or not isinstance(ultima.get("content"), str):
        return [], None
    return mensagens[:-1], ultima["content"]


# ----------------------------------------------------------------------
# Laço
# ----------------------------------------------------------------------

def _limpar_final(texto: str) -> Tuple[str, bool]:
    t = _RE_THINK.sub("", texto or "").strip()
    return t, any(x in t for x in _MARCAS_INVALIDAS)


def _resumo_resultado(res: dict) -> Dict[str, Any]:
    if "erro" in res:
        return {"erro": (res.get("erro") or {}).get("codigo")}
    return {"total": res.get("total"), "fonte": res.get("fonte"), "truncado": res.get("truncado")}


class _Gate:
    """Libera o streaming só depois do 1º caractere não branco sem tool_calls no passo."""

    def __init__(self, ev: Eventos):
        self.ev, self.buffer, self.liberado, self.viu_tool = ev, "", False, False

    def texto(self, delta: str) -> None:
        if self.viu_tool:
            return
        if self.liberado:
            if self.ev.ao_delta:
                self.ev.ao_delta(delta)
            return
        self.buffer += delta
        if self.buffer.strip():
            self.liberado = True
            if self.ev.ao_delta:
                self.ev.ao_delta(self.buffer.lstrip())
            self.buffer = ""

    def tool(self) -> None:
        self.viu_tool = True

    def descartar_se_mostrou(self) -> None:
        if self.liberado and self.ev.ao_descartar:
            self.ev.ao_descartar()
        self.liberado = False


def responder(mensagens: List[dict], contexto: ContextoSessao, executor: ExecutorDeFerramentas, *,
              cfg: Config, contrato: Contrato, cliente: ClienteVLLM, eventos: Optional[Eventos] = None,
              cancelado: Optional[Callable[[], bool]] = None, prazo_abs: Optional[float] = None,
              cache_salt: Optional[str] = None, ferramentas: Optional[Sequence[str]] = None) -> Resultado:
    """`mensagens` = histórico + pergunta (formato OpenAI, sem system). `prazo_abs` em time.monotonic().
    `ferramentas`: nomes que o usuário pode usar neste site (None = todas, PROTOCOLO §3.10)."""
    ev = eventos or Eventos()
    t0 = time.monotonic()
    prazo = t0 + cfg.prazo_total_s
    if prazo_abs is not None:
        prazo = min(prazo, prazo_abs)
    chamadas: List[Chamada] = []
    latencias: List[float] = []
    uso: Dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0}
    fontes: List[str] = []
    link_tela: Optional[str] = None
    links_tela_ajuda: List[str] = []
    ajudas: List[dict] = []
    turno: List[dict] = []
    tools = contrato.tools_para(ferramentas)
    if not tools:
        tools = contrato.tools
    oferecidas = None if tools is contrato.tools else len(tools)

    def fim(texto: str, codigo: Optional[str], interna: str = "", passos: int = 0, ttft: Optional[float] = None,
            em_texto: bool = False) -> Resultado:
        link_ajuda, inventados = None, 0
        if codigo is None and ajudas:
            escolher = getattr(executor, "escolher_link_ajuda", None)
            link_ajuda = escolher(texto, ajudas) if callable(escolher) else None
            contar = getattr(executor, "rotulos_inventados", None)
            inventados = contar(texto, ajudas) if callable(contar) else 0
        return Resultado(texto=texto, erro=None if codigo is None else {"codigo": codigo, "mensagem_interna": interna[:200]},
                         fontes=list(fontes), link_tela=link_tela or (links_tela_ajuda[-1] if links_tela_ajuda else None),
                         mensagens_turno=turno, chamadas=chamadas,
                         passos=passos, latencias_s=latencias, ttft_final_s=ttft, duracao_s=time.monotonic() - t0,
                         uso=uso, tool_call_em_texto=em_texto, link_ajuda=link_ajuda, rotulos_inventados=inventados,
                         ferramentas_oferecidas=oferecidas)

    historico, pergunta = separar_pergunta(mensagens)
    if pergunta is None or not pergunta.strip():
        return fim("", "FALHA_INTERNA", "mensagens sem pergunta do usuário no fim")
    historico_ok = sanear_historico(historico, cfg.max_turnos_historico)
    try:
        sistema = contrato.prompt_sistema(contexto)
    except ErroContrato as e:
        return fim("", "FALHA_INTERNA", f"contexto inválido: {e}")

    turno.append({"role": "user", "content": pergunta})
    conversa = [{"role": "system", "content": sistema}] + historico_ok + [turno[0]]

    for passo in range(cfg.max_passos):
        ultimo = cfg.forcar_resposta_ultimo_passo and passo == cfg.max_passos - 1
        r = None
        for tentativa in range(2):
            gate = _Gate(ev)
            try:
                r = cliente.completar(conversa, tools, tool_choice="none" if ultimo else "auto",
                                      ao_texto=gate.texto, ao_tool=gate.tool, cancelado=cancelado, prazo=prazo,
                                      cache_salt=cache_salt)
                break
            except ErroModelo as e:
                mostrou = gate.liberado
                gate.descartar_se_mostrou()
                if e.codigo == "CANCELADO":
                    return fim("", "CANCELADO", e.mensagem, passo)
                if e.codigo == "TEMPO_ESGOTADO" and time.monotonic() >= prazo:
                    return fim("", "TEMPO_ESGOTADO", e.mensagem, passo)
                if e.codigo == "CONTEXTO_LONGO":
                    return fim("", "CONTEXTO_LONGO", e.mensagem, passo)
                if e.codigo == "RESPOSTA_INVALIDA":
                    return fim("", "RESPOSTA_INVALIDA", e.mensagem, passo)
                if tentativa == 0 and not mostrou and time.monotonic() < prazo:
                    continue  # uma nova tentativa para conexão/5xx/ociosidade
                return fim("", "MODELO_INDISPONIVEL", e.mensagem, passo)
        latencias.append(r.duracao_s)
        for k in ("prompt_tokens", "completion_tokens"):
            uso[k] += int(r.uso.get(k) or 0)

        if not r.tool_calls:
            texto, invalido = _limpar_final(r.conteudo)
            ttft = None if r.ttft_s is None else (time.monotonic() - t0) - (r.duracao_s - r.ttft_s)
            if not texto or invalido:
                gate.descartar_se_mostrou()
                return fim("", "RESPOSTA_INVALIDA",
                           "ferramenta escrita como texto" if invalido else "resposta vazia", passo + 1, ttft, invalido)
            texto = texto[: cfg.max_resposta_chars]
            turno.append({"role": "assistant", "content": texto})
            return fim(texto, None, "", passo + 1, ttft)

        gate.descartar_se_mostrou()
        if cancelado is not None and cancelado():
            return fim("", "CANCELADO", "cancelado antes das ferramentas", passo + 1)
        restante = prazo - time.monotonic()
        if restante <= 0:
            return fim("", "TEMPO_ESGOTADO", "prazo esgotado antes das ferramentas", passo + 1)
        lote = [ChamadaFerramenta(tc["id"], tc["function"]["name"], tc["function"]["arguments"] or "")
                for tc in r.tool_calls]
        assistente = {"role": "assistant", "content": "",
                      "tool_calls": [{"id": c.call_id, "type": "function",
                                      "function": {"name": c.nome, "arguments": c.argumentos}} for c in lote]}
        if ev.ao_ferramenta is not None:
            for c in lote:
                ev.ao_ferramenta(c.nome, "inicio", {"chamada_id": c.call_id})
        try:
            resultados = executor.executar_lote(lote, min(cfg.timeout_ferramenta_s, restante))
        except ErroExecutor as e:
            if e.codigo in ("CANCELADO", "PEDIDO_DESCONHECIDO", "DESCONECTADO"):
                return fim("", "DESCARTADO" if e.codigo != "CANCELADO" else "CANCELADO", e.mensagem, passo + 1)
            if e.codigo == "LIMITE_FERRAMENTAS":
                return fim("", "LIMITE_FERRAMENTAS", e.mensagem, passo + 1)
            return fim("", "FALHA_INTERNA", f"{e.codigo}: {e.mensagem}", passo + 1)
        if len(resultados) != len(lote):
            return fim("", "FALHA_INTERNA", "executor devolveu número errado de resultados", passo + 1)
        conversa.append(assistente)
        turno.append(assistente)
        for c, res in zip(lote, resultados):
            if not isinstance(res, dict):
                res = {"ferramenta": c.nome, "erro": {"codigo": "INDISPONIVEL",
                                                      "mensagem": "O serviço está indisponível no momento."}}
            if "erro" not in res:
                f = res.get("fonte")
                if isinstance(f, str) and f and f not in fontes:
                    fontes.append(f)
                if isinstance(res.get("link_tela"), str) and res["link_tela"]:
                    if c.nome in FERRAMENTAS_LOCAIS:
                        links_tela_ajuda.append(res["link_tela"])  # só vale sem link de ferramenta de dados
                    else:
                        link_tela = res["link_tela"]
                if c.nome in FERRAMENTAS_LOCAIS and res.get("ferramenta") == c.nome:
                    ajudas.append(res)
            resumo = _resumo_resultado(res)
            chamadas.append(Chamada(c.call_id, c.nome, c.argumentos, passo, resumo))
            if ev.ao_ferramenta is not None:
                ev.ao_ferramenta(c.nome, "fim", {"chamada_id": c.call_id, **resumo})
            msg_tool = {"role": "tool", "tool_call_id": c.call_id, "content": compacto(res)}
            conversa.append(msg_tool)
            turno.append(msg_tool)

    return fim("", "LIMITE_PASSOS", f"{cfg.max_passos} passos sem resposta final", cfg.max_passos)


def responder_pergunta(pergunta: str, contexto: ContextoSessao, executor: ExecutorDeFerramentas, *,
                       historico: Optional[List[dict]] = None, **kw) -> Resultado:
    """Atalho para CLI e testes: histórico + pergunta → responder()."""
    return responder(list(historico or []) + [{"role": "user", "content": (pergunta or "").strip()}],
                     contexto, executor, **kw)
