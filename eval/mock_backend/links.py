"""`link_tela` do backend simulado: porte de src/module/assistant/assistant-tool-links.ts (AccessOS-backend).

As rotas e as chaves são as do PWA (src/lib/assistant-deep-link.ts). Regras, iguais às do backend:

- query com um conjunto FIXO de chaves por tela, na ordem da tabela (chave fora da lista é ignorada);
- valores vazios, None e False são omitidos; True vira "1"; número só inteiro >= 0;
- instantes em UTC com 'Z' e milissegundos (toISOString), nunca '+hh:mm';
- só os caracteres do LINK_PATTERN do PWA ([A-Za-z0-9_=&:.+%-]) e query de até 200 caracteres: o par que
  sai do padrão cai sozinho e, acima do limite, os parâmetros do fim saem primeiro;
- nunca nome de pessoa, CPF, e-mail ou texto livre: só placa, ids, enumerações e instantes.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Dict, Mapping, Optional, Sequence, Tuple, Union

HISTORICO = "/porteiro/historico"
VIDEO_EVENTOS = "/porteiro/video-monitoramento/eventos"
ALARMES = "/porteiro/alarmes"
INCIDENTES = "/porteiro/incidentes"
LIVRO = "/porteiro/livro-de-turnos"
VISITANTES = "/porteiro/visitantes"
ESTACIONAMENTO = "/porteiro/estacionamento"
PESSOAS = "/porteiro/pessoas"
VEICULOS = "/porteiro/veiculos"

CHAVES_DO_LINK: Dict[str, Tuple[str, ...]] = {
    HISTORICO: ("from", "to", "placa", "pessoa", "local", "dispositivo", "resultado", "sujeito", "acessos"),
    VIDEO_EVENTOS: ("from", "to", "dias", "camera", "tipo", "placa", "vel_min", "vel_max", "falso_alarme"),
    ALARMES: ("alarme", "visao", "severidade"),
    INCIDENTES: ("incident", "status", "minhas"),
    LIVRO: ("aba", "periodo", "tipo", "categoria"),
    VISITANTES: ("aba",),
    ESTACIONAMENTO: ("estadias",),
    PESSOAS: ("status",),
    VEICULOS: ("q",),
}

QUERY_DO_LINK = re.compile(r"^[A-Za-z0-9_=&:.+%-]{1,200}$")
MAX_QUERY_DO_LINK = 200
JANELA_MAXIMA_DIAS = {"historico": 92, "video_eventos": 31}

# Origem da leitura (contrato) -> tipo de veículo da tela de eventos (VEHICLE_KIND_DA_ORIGEM do backend).
TIPO_DA_ORIGEM = {"INTELLIGENCE_LPR": "intelligence", "HEIMDALL_LPR": "heimdall_lpr", "HEIMDALL_RADAR": "radar"}

_PLACA = re.compile(r"^[A-Z]{3}[0-9][A-Z0-9][0-9]{2}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_MAX_INTEIRO_SEGURO = 2 ** 53 - 1
_SEGURO_NA_QUERY = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789*-._")

Valor = Union[str, int, float, bool, None]


def normalizar_placa(valor) -> Optional[str]:
    """normalizarPlaca do backend: só placa brasileira válida (senão None)."""
    if not isinstance(valor, str):
        return None
    placa = re.sub(r"[-\s]", "", valor.strip().upper())
    return placa if _PLACA.match(placa) else None


def iso_utc(dt: datetime) -> str:
    """Date.toISOString(): UTC, milissegundos e 'Z'."""
    u = dt.astimezone(timezone.utc)
    return u.strftime("%Y-%m-%dT%H:%M:%S.") + f"{u.microsecond // 1000:03d}Z"


def _codificar(texto: str) -> str:
    """application/x-www-form-urlencoded como o URLSearchParams do JS (espaço vira '+', '*' não escapa)."""
    out = []
    for byte in texto.encode("utf-8"):
        ch = chr(byte)
        if ch in _SEGURO_NA_QUERY:
            out.append(ch)
        elif ch == " ":
            out.append("+")
        else:
            out.append(f"%{byte:02X}")
    return "".join(out)


def _query(pares: Sequence[Tuple[str, str]]) -> str:
    # ':' é seguro na query e está no padrão do PWA: deixa o instante legível.
    return "&".join(f"{_codificar(k)}={_codificar(v)}" for k, v in pares).replace("%3A", ":")


def _serializar(valor: Valor) -> Optional[str]:
    if valor is None or valor is False:
        return None
    if valor is True:
        return "1"
    if isinstance(valor, (int, float)):
        if isinstance(valor, float) and not valor.is_integer():
            return None
        n = int(valor)
        return str(n) if 0 <= n <= _MAX_INTEIRO_SEGURO else None
    texto = str(valor).strip()
    return texto or None


def link_tela(base: str, params: Optional[Mapping[str, Valor]] = None) -> str:
    """linkTela do backend: só as chaves de CHAVES_DO_LINK[base], na ordem da tabela."""
    params = params or {}
    pares = []
    for chave in CHAVES_DO_LINK[base]:
        valor = _serializar(params.get(chave))
        if valor is None:
            continue
        # Valor com caractere fora do padrão do PWA derrubaria o link inteiro.
        if QUERY_DO_LINK.match(_query([(chave, valor)])):
            pares.append((chave, valor))
    while pares:
        query = _query(pares)
        if len(query) <= MAX_QUERY_DO_LINK:
            return f"{base}?{query}"
        pares.pop()
    return base


def _janela(inicio: Optional[datetime], fim: Optional[datetime], max_dias: int) -> Optional[Dict[str, str]]:
    """{} sem janela; None quando há janela mas a tela não a representa (larga demais ou invertida)."""
    if inicio is None and fim is None:
        return {}
    if inicio is None or fim is None:
        return None
    if inicio > fim or fim - inicio > timedelta(days=max_dias):
        return None
    return {"from": iso_utc(inicio), "to": iso_utc(fim)}


# ------------------------------------------------------------------ telas

def link_historico(*, inicio: Optional[datetime] = None, fim: Optional[datetime] = None, placa=None,
                   pessoa_id: Optional[int] = None, local_id: Optional[int] = None,
                   dispositivo_id: Optional[int] = None, concedido: Optional[bool] = None,
                   tipo_sujeito: Optional[str] = None, apenas_acessos: bool = True) -> str:
    """linkHistorico sobre a consulta de consultaDePassagens (que sempre tem access_only=true)."""
    janela = _janela(inicio, fim, JANELA_MAXIMA_DIAS["historico"])
    if janela is None:
        return HISTORICO
    return link_tela(HISTORICO, {
        **janela,
        "placa": normalizar_placa(placa),
        "pessoa": pessoa_id,
        "local": local_id,
        "dispositivo": dispositivo_id,
        "resultado": None if concedido is None else ("liberado" if concedido else "negado"),
        "sujeito": tipo_sujeito,
        "acessos": apenas_acessos,
    })


def link_video_eventos(*, inicio: Optional[datetime] = None, fim: Optional[datetime] = None,
                       dias: Optional[int] = None, camera_id: Optional[int] = None, tipo: Optional[str] = None,
                       placa=None, velocidade_min: Optional[int] = None, velocidade_max: Optional[int] = None,
                       falso_alarme: bool = False) -> str:
    """linkVideoEventos: from/to até 31 dias (acima disso, sem filtro); `dias` só 1, 7 ou 30 e sem from/to."""
    janela = _janela(inicio, fim, JANELA_MAXIMA_DIAS["video_eventos"])
    if janela is None:
        return VIDEO_EVENTOS
    valida = velocidade_min is None or velocidade_max is None or velocidade_min <= velocidade_max
    return link_tela(VIDEO_EVENTOS, {
        **janela,
        "dias": dias if not janela and dias in (1, 7, 30) else None,
        "camera": camera_id,
        "tipo": tipo,
        "placa": normalizar_placa(placa),
        "vel_min": velocidade_min if valida else None,
        "vel_max": velocidade_max if valida else None,
        "falso_alarme": falso_alarme,
    })


def _inteiro(valor) -> Optional[int]:
    return valor if isinstance(valor, int) and not isinstance(valor, bool) else None


def link_observacoes_lpr(args: Mapping, inicio: datetime, fim: datetime) -> str:
    """linkObservacoesLpr: câmera em `camera`, origem vira o `tipo` da tela, velocidade em vel_min/vel_max."""
    tipo = TIPO_DA_ORIGEM.get(args.get("origem")) if isinstance(args.get("origem"), str) else None
    if tipo is None and args.get("apenas_cadastrados") is True:
        tipo = "intelligence"
    return link_video_eventos(inicio=inicio, fim=fim, camera_id=_inteiro(args.get("camera_id")), tipo=tipo,
                              placa=args.get("placa") if isinstance(args.get("placa"), str) else None,
                              velocidade_min=_inteiro(args.get("velocidade_min_kmh")),
                              velocidade_max=_inteiro(args.get("velocidade_max_kmh")))


def link_incidentes(*, status: Optional[str] = None, minhas: bool = False,
                    incidente_unico: Optional[int] = None) -> str:
    return link_tela(INCIDENTES, {"incident": incidente_unico, "status": status, "minhas": minhas is True})


_ALARME_ATIVO = {"OPEN", "ACKNOWLEDGED", "IN_PROGRESS"}
_ALARME_HISTORICO = {"RESOLVED", "CLOSED"}


def link_alarmes(*, minha_fila: bool, status: Optional[str] = None, severidade: Optional[str] = None,
                 alarme_unico: Optional[str] = None) -> str:
    """linkAlarmes: a tela só mostra a fila do próprio operador, então filtros só com minha_fila."""
    if not minha_fila:
        return ALARMES
    visao = None
    if status in _ALARME_ATIVO:
        visao = "ativos"
    elif status in _ALARME_HISTORICO:
        visao = "historico"
    uuid = alarme_unico.lower() if isinstance(alarme_unico, str) and _UUID.match(alarme_unico) else None
    return link_tela(ALARMES, {"alarme": uuid, "visao": visao,
                               "severidade": None if visao == "historico" else severidade})


CATEGORIAS_DO_LIVRO = {"OCORRENCIA", "ORIENTACAO", "MANUTENCAO", "RONDA", "OUTRO", "ALARME", "INCIDENTE",
                       "ENTREGA", "CAMERA", "ACESSO"}


def link_livro(*, inicio: datetime, fim: datetime, agora: datetime, inicio_do_dia_local: datetime,
               categoria: Optional[str] = None) -> str:
    """linkLivro: período `today` (desde 00:00 local), `24h` ou `7d` até agora; outra janela fica fora."""
    perto = lambda a, b: abs((a - b).total_seconds()) <= 60
    periodo = None
    if perto(fim, agora):
        largura = fim - inicio
        if perto(inicio, inicio_do_dia_local):
            periodo = "today"
        elif abs((largura - timedelta(days=1)).total_seconds()) <= 60:
            periodo = "24h"
        elif abs((largura - timedelta(days=7)).total_seconds()) <= 60:
            periodo = "7d"
    return link_tela(LIVRO, {"aba": "livro", "periodo": periodo,
                             "categoria": categoria if categoria in CATEGORIAS_DO_LIVRO else None})


def link_visitantes(*, status: Optional[str] = None, tipo: Optional[str] = None) -> str:
    """linkVisitantes: a aba que mostra a lista consultada."""
    aba = "pendentes" if status == "PENDING" else ("terceirizados" if tipo == "SERVICE_PROVIDER" else "ativos")
    return link_tela(VISITANTES, {"aba": aba})


def link_veiculos(placa) -> str:
    """linkVeiculos: `q` é só a placa normalizada (nunca outro texto)."""
    return link_tela(VEICULOS, {"q": normalizar_placa(placa)})


def link_pessoas(*, situacao: Optional[str], por_termo: bool, por_tipo: bool, por_unidade: bool) -> str:
    """linkPessoas: só `status` pela URL; com termo, tipo ou unidade, sem query (o termo nunca vai)."""
    if por_termo or por_tipo or por_unidade:
        return PESSOAS
    return link_tela(PESSOAS, {"status": situacao if situacao in ("ACTIVE", "INACTIVE") else None})
