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
# Rodada 4 (designs: eventos §2.5/§3.5, operacao A.6/B.6, equipe §2.6/§3.8/§4.7, rtls §3.5/§4.5).
EVENTOS = "/porteiro/eventos"
AREAS_COMUNS = "/porteiro/areas-comuns"
ENTREGAS = "/porteiro/entregas"
PAINEL = "/porteiro/dashboard"
DISPOSITIVOS = "/porteiro/dispositivos"
VIDEO_MONITORAMENTO = "/porteiro/video-monitoramento"
COMUNICADOS = "/porteiro/comunicados"
PLANTA = "/porteiro/planta"
RASTREAMENTO = "/porteiro/rastreamento"
RTLS = "/porteiro/rtls"

CHAVES_DO_LINK: Dict[str, Tuple[str, ...]] = {
    HISTORICO: ("from", "to", "placa", "pessoa", "local", "dispositivo", "resultado", "sujeito", "acessos"),
    VIDEO_EVENTOS: ("from", "to", "dias", "camera", "tipo", "placa", "vel_min", "vel_max", "falso_alarme"),
    ALARMES: ("alarme", "visao", "severidade"),
    INCIDENTES: ("incident", "status", "minhas"),
    LIVRO: ("aba", "periodo", "tipo", "categoria"),
    VISITANTES: ("aba",),
    ESTACIONAMENTO: ("estadias", "zona"),
    PESSOAS: ("status",),
    VEICULOS: ("q",),
    EVENTOS: ("de", "ate", "situacao", "evento"),
    AREAS_COMUNS: ("aba", "de", "ate", "area", "situacao"),
    ENTREGAS: ("entrega", "status", "unidade", "from", "to"),
    PAINEL: ("vagas", "unidade"),
    DISPOSITIVOS: ("aba",),
    VIDEO_MONITORAMENTO: (),
    COMUNICADOS: ("comunicado",),
    PLANTA: ("viewport",),
    RASTREAMENTO: ("modo", "planta", "beacon", "pessoa", "from", "to"),
    RTLS: ("aba", "status", "from", "to"),
}

QUERY_DO_LINK = re.compile(r"^[A-Za-z0-9_=&:.+%-]{1,200}$")
MAX_QUERY_DO_LINK = 200
JANELA_MAXIMA_DIAS = {"historico": 92, "video_eventos": 31, "rastreamento": 31, "entregas": 92}

# Origem da leitura (contrato) -> tipo de veículo da tela de eventos (VEHICLE_KIND_DA_ORIGEM do backend).
TIPO_DA_ORIGEM = {"INTELLIGENCE_LPR": "intelligence", "HEIMDALL_LPR": "heimdall_lpr", "HEIMDALL_RADAR": "radar",
                  "HIKVISION_LPR": None}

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


def link_observacoes_lpr(args: Mapping, inicio: datetime, fim: datetime, com_leitores: bool = False) -> str:
    """linkObservacoesLpr: câmera em `camera`, origem vira o `tipo` da tela, velocidade em vel_min/vel_max.
    HIKVISION_LPR: a tela de câmeras não mostra os leitores, então Histórico sem query; resultado que mistura
    leitores com câmeras: tela de eventos sem query (design-placa §4.5.4)."""
    if args.get("origem") == "HIKVISION_LPR":
        return HISTORICO
    if com_leitores:
        return VIDEO_EVENTOS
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


# ------------------------------------------------------------------ rodada 4

def link_historico_placa(*, placa: str, local_id: Optional[int], agora: datetime,
                         acesso: Optional[dict], cameras: Optional[dict]) -> Optional[str]:
    """linkHistoricoPlaca (design-placa §4.6). Seção None = seção com erro (regra 0: nunca linkar para ela).
    Cada seção: {total, janela: (inicio, fim) | None, ultimo: datetime | None (só no modo ultima),
    hikvision: int (só câmeras)}."""
    if acesso is None and cameras is None:
        return None
    if acesso is not None and (acesso["total"] > 0 or cameras is None or cameras["total"] == 0):
        if "ultimo" in acesso:
            ult = acesso["ultimo"]
            if ult is not None:
                ini = ult.replace(second=0, microsecond=0)
                janela = (ini, min(agora, ini + timedelta(days=JANELA_MAXIMA_DIAS["historico"])))
            else:
                janela = None
        else:
            janela = acesso["janela"]
        return link_historico(inicio=janela[0] if janela else None, fim=janela[1] if janela else None,
                              placa=placa, local_id=local_id)
    if cameras is None:
        return None
    if cameras["hikvision"] > 0:
        return HISTORICO if cameras["hikvision"] >= cameras["total"] else VIDEO_EVENTOS
    if local_id:
        return VIDEO_EVENTOS
    janela = cameras["janela"]
    if "ultimo" in cameras and cameras["ultimo"] is not None:
        ini = cameras["ultimo"].replace(second=0, microsecond=0)
        janela = (ini, min(agora, ini + timedelta(days=JANELA_MAXIMA_DIAS["video_eventos"])))
    return link_video_eventos(inicio=janela[0] if janela else None, fim=janela[1] if janela else None, placa=placa)


def _datas_locais(inicio: datetime, fim: datetime) -> Optional[Dict[str, str]]:
    """de/ate (datas locais) só quando a janela cobre dias inteiros (00:00 até 23:59:59 ou 00:00 seguinte)."""
    if inicio.hour or inicio.minute or inicio.second:
        return None
    if (fim.hour, fim.minute, fim.second) == (23, 59, 59):
        ate = fim.date()
    elif (fim.hour, fim.minute, fim.second) == (0, 0, 0) and fim > inicio:
        ate = (fim - timedelta(days=1)).date()
    else:
        return None
    return {"de": inicio.date().isoformat(), "ate": ate.isoformat()}


def link_agenda(*, consultadas: Sequence[str], n_eventos: int, n_reservas: int, inicio: datetime, fim: datetime,
                situacao: str, area_id: Optional[int], evento_unico: Optional[int],
                termo_so_titulo: bool) -> Optional[str]:
    """linkAgenda (design-eventos §2.5). `consultadas`: seções consultadas ('eventos', 'reservas')."""
    if not consultadas:
        return None
    if "eventos" in consultadas and "reservas" in consultadas:
        if n_eventos and n_reservas:
            return EVENTOS if n_eventos > n_reservas else AREAS_COMUNS
        secao = "eventos" if n_eventos else "reservas"
    else:
        secao = consultadas[0]
    if termo_so_titulo:
        return EVENTOS if secao == "eventos" else AREAS_COMUNS
    datas = _datas_locais(inicio, fim)
    if datas is None:
        return EVENTOS if secao == "eventos" else AREAS_COMUNS
    if secao == "eventos":
        return link_tela(EVENTOS, {**datas, "situacao": situacao if situacao != "pendentes" else None,
                                   "evento": evento_unico})
    return link_tela(AREAS_COMUNS, {"aba": "reservas", **datas, "area": area_id, "situacao": situacao})


def link_visitantes_r4(*, status: str, tipo: Optional[str], com_datas: bool, com_termo: bool) -> str:
    """linkVisitantes (design-eventos §3.5): aba só quando a aba reproduz a lista."""
    if com_datas or com_termo:
        return VISITANTES
    if status == "ACTIVE" and not tipo:
        return link_tela(VISITANTES, {"aba": "ativos"})
    if status == "PENDING" and not tipo:
        return link_tela(VISITANTES, {"aba": "pendentes"})
    if status == "TODOS" and tipo == "SERVICE_PROVIDER":
        return link_tela(VISITANTES, {"aba": "terceirizados"})
    return VISITANTES


STATUS_ENTREGA_DA_SITUACAO = {"aguardando": "ARRIVED", "contestada": "CONTESTED"}


def link_entregas(*, total: int, item_unico: Optional[int], situacao: Optional[str], com_termo: bool,
                  inicio: Optional[datetime], fim: Optional[datetime], com_unidade: bool = False) -> str:
    """linkEntregas (design-operacao A.6). O mock não tem a árvore do condomínio: o id do apartamento
    nunca é achado, então unidade pedida dá a rota sem query, como no backend sem `unidadeId`."""
    if total == 1 and item_unico is not None:
        return link_tela(ENTREGAS, {"entrega": item_unico})
    if com_termo or com_unidade:
        return ENTREGAS
    janela = _janela(inicio, fim, JANELA_MAXIMA_DIAS["entregas"]) if inicio is not None else {}
    if situacao in STATUS_ENTREGA_DA_SITUACAO:
        return link_tela(ENTREGAS, {"status": STATUS_ENTREGA_DA_SITUACAO[situacao], **(janela or {})})
    if situacao is None and inicio is not None and janela:
        return link_tela(ENTREGAS, janela)
    return ENTREGAS


def link_estacionamento(*, modo: str, zonas_casadas: Optional[int], zona_id: Optional[int], com_placa: bool,
                        com_ocupante_de_unidade: bool, unidade_unica: Optional[int], com_unidade: bool = False) -> str:
    """Tabela B.6 do design-operacao."""
    if modo == "lotacao":
        return ESTACIONAMENTO
    if modo == "unidades":
        return link_tela(PAINEL, {"vagas": True, "unidade": unidade_unica})
    if com_placa or com_unidade or com_ocupante_de_unidade:
        return ESTACIONAMENTO
    if zonas_casadas is None:
        return link_tela(ESTACIONAMENTO, {"estadias": "abertas"})
    if zonas_casadas == 1:
        return link_tela(ESTACIONAMENTO, {"estadias": "abertas", "zona": zona_id})
    return ESTACIONAMENTO


def link_planta(vista_id: Optional[int]) -> str:
    return link_tela(PLANTA, {"viewport": vista_id})


def link_rastreamento(**params) -> str:
    return link_tela(RASTREAMENTO, params)


def link_rtls_alertas(*, status: str, com_periodo: bool, inicio: Optional[datetime] = None,
                      fim: Optional[datetime] = None) -> str:
    if status == "OPEN":
        return link_tela(RTLS, {"aba": "alertas", "status": None if com_periodo else "OPEN"})
    janela = _janela(inicio, fim, JANELA_MAXIMA_DIAS["rastreamento"]) or {}
    return link_tela(RTLS, {"aba": "alertas", "status": status, **janela})


def link_turnos() -> str:
    return link_tela(LIVRO, {"aba": "turnos"})
