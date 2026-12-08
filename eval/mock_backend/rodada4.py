"""Ferramentas da rodada 4 no backend simulado (PLANO_RODADA4.md §5 e docs/rodada4/design-*.md).

Mixin de `ferramentas.Backend`: historico_placa, agenda, visitas_abertas (TODOS e datas), encomendas,
estacionamento, status_dispositivos, comunicados, plantas, rastreamento, consultar_ajuda (executada pelo
pacote do agente, sobre o índice real em shared/ajuda), resolver_entidade(beacon), alarmes no modo
procedimento e resumo_turno no modo equipe. Tudo só lê o mundo simulado.

Permissões: `chave_da_politica` espelha o chaveDaPolitica do backend; `executar` confere o nome e a chave
contra `Usuario.sem_permissao` e `Site.modulos_desabilitados`. As seções das ferramentas compostas
(placa, agenda, dispositivos) são avaliadas aqui dentro, como no backend.
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

from . import ferramentas as F
from . import links as L
from .mundo import FUSO, FUSO_NOME, MOTIVOS, Mundo, Usuario

# --------------------------------------------------------------------------
# Políticas
# --------------------------------------------------------------------------


def modo_alarmes(args: dict) -> str:
    """Como normalizarArgumentos do backend (operacao C.3): modo omitido com termo ou alarme_id = procedimento."""
    modo = args.get("modo")
    if modo is None and ("termo" in args or "alarme_id" in args):
        return "procedimento"
    return modo or "lista"


def chave_da_politica(nome: str, args: dict) -> str:
    """Porte de chaveDaPolitica (assistant-tool-policies.ts) com as chaves dos designs da rodada 4."""
    if nome == "resolver_entidade":
        return f"resolver_entidade:{args.get('tipo')}"
    if nome == "ultima_passagem":
        return ("ultima_passagem:presenca" if "pessoa_id" in args and args.get("apenas_concedidas") is not True
                else "ultima_passagem:eventos")
    if nome == "eventos_camera":
        return "eventos_camera:resumo" if args.get("modo") == "resumo" else "eventos_camera:lista"
    if nome == "ocorrencias":
        return "ocorrencias:metricas" if args.get("modo") == "metricas" else "ocorrencias:lista"
    if nome == "alarmes":
        return f"alarmes:{modo_alarmes(args)}"
    if nome == "agenda":
        return f"agenda:{args['tipo']}" if args.get("tipo") in ("eventos", "reservas") else "agenda"
    if nome == "status_dispositivos":
        return f"status_dispositivos:{args['tipo']}" if args.get("tipo") else "status_dispositivos"
    if nome in ("observacoes_lpr", "contar_observacoes_lpr"):
        return f"{nome}:hikvision" if args.get("origem") == "HIKVISION_LPR" else nome
    if nome == "resumo_turno":
        return "resumo_turno:equipe" if args.get("modo") == "equipe" else "resumo_turno"
    if nome == "rastreamento":
        return "rastreamento:pessoa" if args.get("modo") == "trajeto" and "pessoa_id" in args else "rastreamento"
    return nome


# Políticas de cada ferramenta para a lista por pedido (PLANO_RODADA4.md §2.4): disponível quando alguma passa.
# Composta: basta uma seção; com modo ou tipo: basta um modo ou tipo.
POLITICAS_DA_FERRAMENTA: Dict[str, List[str]] = {
    "ultima_passagem": ["ultima_passagem:presenca", "ultima_passagem:eventos"],
    "historico_placa": ["buscar_passagens", "observacoes_lpr"],
    "eventos_camera": ["eventos_camera:resumo", "eventos_camera:lista"],
    "ocorrencias": ["ocorrencias:metricas", "ocorrencias:lista"],
    "alarmes": ["alarmes:lista", "alarmes:metricas", "alarmes:procedimento"],
    "agenda": ["agenda:eventos", "agenda:reservas"],
    "status_dispositivos": ["status_dispositivos:leitora", "status_dispositivos:camera",
                            "status_dispositivos:controladora"],
    "resumo_turno": ["resumo_turno", "resumo_turno:equipe"],
    "rastreamento": ["rastreamento", "rastreamento:pessoa"],
}
SEMPRE_OFERECIDAS = ("resolver_entidade", "consultar_ajuda")


def ferramentas_disponiveis(mundo: Mundo, usuario: Union[Usuario, str], site_id: Optional[int] = None) -> List[str]:
    """Nomes na ordem canônica de shared/tools.json, pela regra do backend (§2.4)."""
    if isinstance(usuario, str):
        usuario = mundo.usuarios[usuario]
    site = mundo.sites[site_id or usuario.site_ativo]
    bloqueada = lambda k: k in usuario.sem_permissao or k in site.modulos_desabilitados
    saida = []
    for t in F.carregar_tools():
        nome = t["function"]["name"]
        if nome in SEMPRE_OFERECIDAS:
            saida.append(nome)
            continue
        if bloqueada(nome):
            continue
        if nome == "historico_placa":
            # Seções: acesso (logs) e câmeras; o nome da ferramenta já foi conferido acima.
            if all(bloqueada(k) for k in POLITICAS_DA_FERRAMENTA[nome]):
                continue
        elif any(not bloqueada(k) for k in POLITICAS_DA_FERRAMENTA.get(nome, [nome])):
            pass
        else:
            continue
        saida.append(nome)
    return saida


MSG_SEM_PERMISSAO_R4 = {
    "buscar_passagens": "Você não tem permissão para consultar os logs de acesso neste site.",
    "contar_passagens": "Você não tem permissão para consultar os logs de acesso neste site.",
    "ultima_passagem": "Você não tem permissão para consultar os logs de acesso neste site.",
    "agenda:reservas": "Você não tem permissão para consultar as reservas de áreas comuns neste site.",
    "agenda:eventos": "Você não tem permissão para consultar os eventos neste site.",
    "estacionamento": "Você não tem permissão para consultar o estacionamento neste site.",
    "status_dispositivos:camera": "Você não tem permissão para consultar o estado das câmeras neste site.",
    "status_dispositivos:leitora": "Você não tem permissão para consultar o estado das leitoras neste site.",
    "status_dispositivos:controladora": "Você não tem permissão para consultar a controladora neste site.",
    "resolver_entidade:beacon": "Você não tem permissão para consultar o rastreamento (RTLS) neste site.",
    "rastreamento": "Você não tem permissão para consultar o rastreamento (RTLS) neste site.",
    "rastreamento:pessoa": "Você não tem permissão para consultar o trajeto de pessoas neste site.",
}
MSG_MODULO_R4 = {
    "agenda:reservas": "O módulo Áreas comuns não está habilitado neste site.",
    "agenda:eventos": "O módulo Eventos não está habilitado neste site.",
    "encomendas": "O módulo Entregas não está ativado neste site.",
    "comunicados": "O mural de comunicados está desligado neste site.",
}
AVISO_SEM_LEITORES_HIKVISION = "Leituras dos leitores de placa ligados às controladoras não incluídas: sem permissão."


class _Leitura:
    """Leitura de placa do leitor Hikvision (evento lpr_plate + UNKNOWN), no formato de ObservacaoLPR."""

    origem = "HIKVISION_LPR"
    camera_id = None
    velocidade = None
    cadastro = None
    triagem = None

    def __init__(self, e):
        self.t, self.site_id, self.placa, self.sentido = e.t, e.site_id, e.placa_lida, e.sentido
        self.id, self.dispositivo_id, self.local_id = e.id, e.dispositivo_id, e.local_id


ROTULOS_STATUS_AGENDA = {"ACTIVE": "Ativo", "FULL": "Lotado", "INACTIVE": "Encerrado", "CANCELED": "Cancelado",
                         "PENDING_APPROVAL": "Pendente", "CONFIRMED": "Confirmada", "REJECTED": "Rejeitada",
                         "CANCELLED": "Cancelada", "COMPLETED": "Concluída"}
STATUS_EVENTOS = {"validos": ["ACTIVE", "FULL", "INACTIVE"], "pendentes": [],
                  "todos": ["ACTIVE", "FULL", "INACTIVE", "CANCELED"]}
STATUS_RESERVAS = {"validos": ["PENDING_APPROVAL", "CONFIRMED", "COMPLETED"], "pendentes": ["PENDING_APPROVAL"],
                   "todos": ["PENDING_APPROVAL", "CONFIRMED", "REJECTED", "CANCELLED", "COMPLETED"]}
SITUACAO_ENCOMENDA = {"ARRIVED": "aguardando", "OPERATOR_DELIVERED": "retirada", "RESIDENT_CONFIRMED": "retirada",
                      "CONTESTED": "contestada"}
TIPO_ALERTA_RTLS = {"FORBIDDEN_AREA": "Área proibida", "EXPECTED_AREA": "Fora da área esperada",
                    "DWELL_TIME": "Permanência longa", "CAPACITY_THRESHOLD": "Lotação acima do limite",
                    "LOW_BATTERY": "Bateria baixa", "GATEWAY_OFFLINE": "Gateway offline", "OUTRO": "Outro"}
ORDEM_SITUACAO = {"OFFLINE": 0, "INSTAVEL": 1, "DESCONHECIDO": 2, "ONLINE": 3}
PALAVRAS_GENERICAS_ZONA = {"garagem", "garagens", "estacionamento", "estacionamentos", "vaga", "vagas"}
# Palavras de tipo que não fazem parte do nome da tag ("tag 017" acha "Crachá 017").
PALAVRAS_GENERICAS_BEACON = {"tag", "tags", "beacon", "beacons", "cracha", "crachas", "etiqueta"}

# --- casaUnidade (assistant-projections/common.ts) -------------------------
_PALAVRAS_IGNORADAS = {"a", "o", "as", "os", "de", "do", "da", "dos", "das", "no", "na", "em", "apto", "ap", "apt",
                       "apartamento", "unidade", "und", "un", "n", "numero", "num", "casa", "sala"}
_PALAVRAS_DE_BLOCO = {"bloco", "bl", "torre", "tr", "predio"}


def normalizar_busca(valor) -> str:
    return re.sub(r"[^a-z0-9]+", " ", F.normalizar(str(valor or ""))).strip()


def _separar(texto: str) -> str:
    return re.sub(r"\b([a-z]{1,2})(\d+)\b", r"\1 \2", texto)


def _mesmo(a: str, b: str) -> bool:
    return a == b or (a.isdigit() and b.isdigit() and a.lstrip("0") == b.lstrip("0"))


def casa_unidade(rotulo, termo: str) -> bool:
    palavras = [p for p in _separar(normalizar_busca(rotulo)).split(" ") if p]
    if not palavras:
        return False
    toks = [t for t in _separar(normalizar_busca(termo)).split(" ") if t]
    ib = next((k for k, p in enumerate(palavras) if p in _PALAVRAS_DE_BLOCO), -1)
    bloco_rot = palavras[ib + 1] if ib >= 0 and ib + 1 < len(palavras) else None
    efetivos, i = 0, 0
    while i < len(toks):
        t = toks[i]
        if t in _PALAVRAS_DE_BLOCO:
            if i + 1 >= len(toks):
                i += 1
                continue
            bloco = toks[i + 1]
            i += 2
            efetivos += 1
            ok = (bloco_rot is not None and _mesmo(bloco, bloco_rot)) if ib >= 0 else any(_mesmo(p, bloco) for p in palavras)
            if not ok:
                return False
            continue
        i += 1
        if t in _PALAVRAS_IGNORADAS:
            continue
        efetivos += 1
        if t.isdigit() or len(t) <= 2:
            ok = any(_mesmo(p, t) for p in palavras)
        else:
            ok = any(p.startswith(t) for p in palavras)
        if not ok:
            return False
    return efetivos > 0


def casa_termo(rotulo, termo: str) -> bool:
    """casaTermo do backend: números inteiros, palavras por prefixo, palavras genéricas ignoradas."""
    palavras = [p for p in normalizar_busca(rotulo).split(" ") if p]
    if not palavras:
        return False
    toks = [t for t in normalizar_busca(termo).split(" ") if t and t not in _PALAVRAS_IGNORADAS]
    toks = toks or [t for t in normalizar_busca(termo).split(" ") if t]
    if not toks:
        return False
    return all(any(_mesmo(p, t) for p in palavras) if t.isdigit() else any(p.startswith(t) for p in palavras)
               for t in toks)


# --- procedimentos (operacao C.5) --------------------------------------------
_STOP_PROCEDIMENTO = {"de", "do", "da", "para", "pra", "com", "o", "a", "os", "as", "um", "uma", "que", "faco",
                      "fazer", "alarme", "alarmes", "procedimento", "procedimentos", "caso", "quando", "em", "no",
                      "na", "tipo", "agir", "devo", "por", "muito", "deu", "teve"}
_SINONIMOS_PROCEDIMENTO = {"arrombamento": ["forca"], "invasao": ["intru"], "coacao": ["coaca", "panic"],
                           "fogo": ["incen"]}


def tokens_procedimento(termo: str) -> List[str]:
    saida: List[str] = []
    for p in normalizar_busca(termo).split(" "):
        if not p or p in _STOP_PROCEDIMENTO:
            continue
        for t in _SINONIMOS_PROCEDIMENTO.get(p, [p[:5]]):
            if t not in saida:
                saida.append(t)
    return saida


def _ini_dia(dt: datetime) -> datetime:
    return dt.astimezone(FUSO).replace(hour=0, minute=0, second=0, microsecond=0)


def _per(i: datetime, f: datetime, padrao: bool) -> dict:
    return {"inicio": F.fmt(i), "fim": F.fmt(f), "fuso": FUSO_NOME, "padrao_aplicado": padrao}


# --------------------------------------------------------------------------
# Ajuda (consultar_ajuda executada pelo pacote do agente, índice real)
# --------------------------------------------------------------------------

RAIZ = Path(__file__).resolve().parents[2]
_CORPUS = None
_TELAS: Optional[list] = None


def _pacote_ajuda():
    agente = str(RAIZ / "agent")
    if agente not in sys.path:
        sys.path.insert(0, agente)
    from accessos_agente.ajuda import ferramenta as ajuda_ferramenta  # noqa: E402
    from accessos_agente.ajuda.corpus import CorpusAjuda  # noqa: E402
    return ajuda_ferramenta, CorpusAjuda


def corpus_ajuda():
    global _CORPUS
    if _CORPUS is None:
        _, CorpusAjuda = _pacote_ajuda()
        _CORPUS = CorpusAjuda.carregar(RAIZ / "shared" / "ajuda")
    return _CORPUS


def _telas() -> list:
    global _TELAS
    if _TELAS is None:
        import json
        _TELAS = json.loads((RAIZ / "shared" / "ajuda" / "telas.json").read_text(encoding="utf-8"))["telas"]
    return _TELAS


# Telas que o menu de cada usuário do mock não mostra (design-ajuda §10.1).
MENU_SEM = {"porteiro_restrito": {"/porteiro/veiculos", "/porteiro/estacionamento", "/porteiro/analytics"}}


def menu_do_usuario(chave: str, layout: Optional[str]) -> List[dict]:
    """Fixtures menu_desktop / menu_celular, montadas de shared/ajuda/telas.json."""
    fora = MENU_SEM.get(chave, set())
    celular = layout == "celular"
    menu = []
    for t in _telas():
        if t["rota"] in fora or not t["rota"].startswith("/porteiro/"):
            continue
        if celular:
            if "celular" not in t["no_menu"] or not t.get("rotulo_celular"):
                continue
            menu.append({"rota": t["rota"], "grupo": t.get("grupo_celular"),
                         "grupo_tipo": t.get("grupo_tipo_celular") or "grupo", "item": t["rotulo_celular"]})
        else:
            if "desktop" not in t["no_menu"]:
                continue
            menu.append({"rota": t["rota"], "grupo": t.get("grupo_padrao"), "grupo_tipo": "grupo",
                         "item": t["rotulo"]})
    return menu[:60]


# --------------------------------------------------------------------------
# Mixin
# --------------------------------------------------------------------------

class FerramentasRodada4:
    m: Mundo

    def despachos_rodada4(self) -> dict:
        return {
            "historico_placa": self._historico_placa,
            "agenda": self._agenda,
            "visitas_abertas": self._visitas_abertas,
            "encomendas": self._encomendas,
            "estacionamento": self._estacionamento,
            "status_dispositivos": self._status_dispositivos,
            "comunicados": self._comunicados,
            "plantas": self._plantas,
            "rastreamento": self._rastreamento,
            "consultar_ajuda": self._consultar_ajuda,
        }

    # ------------------------------------------------------------ apoio
    @staticmethod
    def _recusa(ctx, chave: str) -> Optional[Tuple[str, str]]:
        if chave in ctx.usuario.sem_permissao:
            return "SEM_PERMISSAO", F._MSG_SEM_PERMISSAO.get(chave, "Você não tem permissão para esta consulta neste site.")
        if chave in ctx.site.modulos_desabilitados:
            return "MODULO_DESABILITADO", F._MSG_MODULO.get(chave, "Este módulo não está habilitado neste site.")
        return None

    def _permite(self, ctx, chave: str) -> bool:
        return self._recusa(ctx, chave) is None

    def _leitores_hikvision(self, ctx, nome: str, aplicavel: bool, i: datetime, f: datetime):
        """leitoresHikvision do backend: subfonte = câmeras + logs de acesso; janela até 31 dias."""
        if not aplicavel:
            return False, []
        if not self._permite(ctx, "buscar_passagens") or not self._permite(ctx, f"{nome}:hikvision"):
            return False, [AVISO_SEM_LEITORES_HIKVISION]
        if f - i > timedelta(days=31):
            return False, ["Leituras dos leitores de placa ligados às controladoras não incluídas: consulte no "
                           "máximo 31 dias."]
        return True, []

    def _leituras_hikvision(self, sid: int, i: datetime, f: datetime, placa: Optional[str],
                            local_id: Optional[int] = None) -> List[_Leitura]:
        return [_Leitura(e) for e in self.m.eventos
                if e.so_observacao and e.site_id == sid and i <= e.t <= f
                and (not placa or e.placa_lida == placa) and (local_id is None or e.local_id == local_id)]

    def _alvo_do_vinculo(self, v) -> dict:
        if v is None:
            return {"tipo": None, "pessoa": None, "rotulo": None}
        return {"tipo": v.tipo, "pessoa": self._pessoa_ref(v.pessoa_id), "rotulo": v.rotulo}

    @staticmethod
    def _vinculo_em(beacon, t: datetime):
        for v in beacon.vinculos:
            if v.inicio <= t and (v.fim is None or t <= v.fim):
                return v
        return None

    def _planta_do_local(self, local_id: Optional[int], site_id: int):
        for p in sorted(self.m.plantas.values(), key=lambda p: p.id):
            if p.site_id == site_id and local_id in p.local_ids:
                return p
        return None

    def _planta_ref(self, local_id, site_id):
        p = self._planta_do_local(local_id, site_id)
        return {"id": p.id, "nome": p.nome} if p else None

    # ============================================================ historico_placa
    def _historico_placa(self, args, ctx):
        modo = args.get("modo", "contar")
        if "agrupar_por" in args and modo != "contar":
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "agrupar_por só vale no modo contar.")
        placa = F.normalizar_placa(args["placa"])
        sid = ctx.site.id
        local_id = args.get("local_id")
        self._checa_id(self.m.locais, local_id, sid, "Local")
        avisos: List[str] = []
        if modo == "ultima":
            if "inicio" in args or "fim" in args:
                avisos.append("O modo ultima não usa período.")
            i = f = None
        else:
            i, f, _ = self._periodo(args, ctx)
        recusa_acesso = self._recusa(ctx, "buscar_passagens")
        recusa_cameras = self._recusa(ctx, "observacoes_lpr")
        if recusa_acesso and recusa_cameras:
            raise F.ErroFerramenta(*recusa_acesso)
        com_hik = False
        if not recusa_cameras:
            com_hik = not recusa_acesso and self._permite(ctx, "historico_placa:hikvision")
            if not com_hik:
                avisos.append(AVISO_SEM_LEITORES_HIKVISION)
        lim = args.get("limite", 5)
        agrupar = args.get("agrupar_por")

        # ---- acesso
        link_acesso = None
        if recusa_acesso:
            acesso = {"erro": {"codigo": recusa_acesso[0], "mensagem": recusa_acesso[1]}}
        else:
            if modo == "ultima":
                evs = [e for e in self.m.eventos if e.site_id == sid and e.placa_lida == placa and not e.so_observacao
                       and e.t <= ctx.agora and (local_id is None or e.local_id == local_id)]
                evs = evs[-1:]
            else:
                a = dict(placa=placa)
                if local_id:
                    a["local_id"] = local_id
                evs = self._filtra_eventos(a, ctx, i, f)
            itens = [] if modo == "contar" else [self._passagem_placa(e) for e in reversed(evs[-(1 if modo == "ultima" else lim):])]
            grupos = self._grupos_placa(evs, agrupar, lambda e: e.local_id) if agrupar else []
            acesso = {"fonte": "Logs de acesso",
                      "periodo": None if modo == "ultima" else _per(i, f, "inicio" not in args and "fim" not in args),
                      "total": len(evs), "concedidos": sum(e.decisao == "GRANTED" for e in evs),
                      "negados": sum(e.decisao == "DENIED" for e in evs),
                      "truncado": (len(evs) > len(itens)) if modo == "listar" else len(grupos) > 50,
                      "grupos": grupos[:50], "itens": itens}
            if modo == "ultima":
                acesso["desatualizado"] = bool(evs) and ctx.agora - evs[-1].t > timedelta(hours=24)
            link_acesso = {"total": len(evs), "janela": (i, f) if modo != "ultima" else None}
            if modo == "ultima":
                link_acesso["ultimo"] = evs[-1].t if evs else None

        # ---- câmeras
        link_cameras = None
        if recusa_cameras:
            cameras = {"erro": {"codigo": recusa_cameras[0], "mensagem": recusa_cameras[1]}}
        elif modo != "ultima" and f - i > timedelta(days=31):
            cameras = {"erro": {"codigo": "PERIODO_MUITO_LONGO",
                                "mensagem": "Leituras de câmera: consulte no máximo 31 dias."}}
        else:
            ci, cf = (ctx.agora - timedelta(days=31), ctx.agora) if modo == "ultima" else (i, f)
            cf_corte = min(cf, ctx.agora)
            obs = []
            for o in self.m.observacoes:
                if o.site_id != sid or o.placa != placa or not (ci <= o.t <= cf_corte) or o.triagem == "FALSE_ALARM":
                    continue
                if local_id is not None and self.m.cameras[o.camera_id].local_id != local_id:
                    continue
                obs.append(o)
            hik = self._leituras_hikvision(sid, ci, cf_corte, placa, local_id) if com_hik else []
            obs = sorted(obs + hik, key=lambda o: o.t)
            if modo == "ultima":
                obs = obs[-1:]
            itens = [] if modo == "contar" else [self._leitura_placa(o) for o in reversed(obs[-(1 if modo == "ultima" else lim):])]
            loc = lambda o: o.local_id if o.origem == "HIKVISION_LPR" else self.m.cameras[o.camera_id].local_id
            grupos = self._grupos_placa(obs, agrupar, loc) if agrupar else []
            cameras = {"fonte": "Analytics LPR",
                       "periodo": _per(ci, cf, modo == "ultima" or ("inicio" not in args and "fim" not in args)),
                       "total": len(obs), "truncado": (len(obs) > len(itens)) if modo == "listar" else len(grupos) > 50,
                       "grupos": grupos[:50], "itens": itens}
            if modo == "ultima":
                cameras["desatualizado"] = bool(obs) and ctx.agora - obs[-1].t > timedelta(hours=24)
            link_cameras = {"total": len(obs), "hikvision": sum(1 for o in obs if o.origem == "HIKVISION_LPR"),
                            "janela": (ci, cf) if modo != "ultima" else None}
            if modo == "ultima":
                link_cameras["ultimo"] = obs[-1].t if obs else None
        fontes = [s["fonte"] for s in (acesso, cameras) if "erro" not in s]
        link = L.link_historico_placa(placa=placa, local_id=local_id, agora=ctx.agora,
                                      acesso=link_acesso, cameras=link_cameras)
        out = {"ferramenta": "historico_placa", "fonte": " e ".join(fontes), "site": {"id": sid, "nome": ctx.site.nome},
               "placa": placa, "modo": modo, "link_tela": link}
        if avisos:
            out["avisos"] = avisos[:5]
        # Cadastro único da placa no site (mesma regra de veiculo_por_placa); vale para as duas seções.
        veiculo = self._veiculos_cadastrados(ctx, [placa])
        if veiculo:
            out["veiculo"] = veiculo[0]
        out["acesso"] = acesso
        out["cameras"] = cameras
        return out

    def _passagem_placa(self, e) -> dict:
        return {"evento_id": e.id, "ocorrido_em": F.fmt(e.t), "concedido": e.decisao == "GRANTED",
                "motivo_descricao": MOTIVOS.get(e.motivo, e.motivo), "sentido": e.sentido,
                "local": self._local_ref(e.local_id), "dispositivo": self._disp_ref(e.dispositivo_id)}

    def _leitura_placa(self, o) -> dict:
        if o.origem == "HIKVISION_LPR":
            d = self.m.dispositivos[o.dispositivo_id]
            return {"observado_em": F.fmt(o.t), "origem": o.origem, "camera": None, "leitor": self._disp_ref(d.id),
                    "local": self._local_ref(o.local_id),
                    "sentido": d.tipo if d.tipo in ("ENTRADA", "SAIDA") else None, "velocidade_kmh": None}
        cam = self.m.cameras[o.camera_id]
        return {"observado_em": F.fmt(o.t), "origem": o.origem, "camera": {"id": cam.id, "nome": cam.nome},
                "leitor": None, "local": self._local_ref(cam.local_id), "sentido": o.sentido,
                "velocidade_kmh": o.velocidade if o.origem == "HEIMDALL_RADAR" else None}

    def _grupos_placa(self, lista, agrupar, local_de) -> List[dict]:
        grupos: Dict[str, dict] = {}
        for x in lista:
            if agrupar == "dia":
                k, r = x.t.strftime("%Y-%m-%d"), x.t.strftime("%d/%m")
            else:
                lid = local_de(x)
                k = str(lid) if lid is not None else "sem_local"
                r = self.m.locais[lid].nome if lid is not None else "Sem local identificado"
            g = grupos.setdefault(k, {"chave": k, "rotulo": r, "total": 0})
            g["total"] += 1
        if agrupar == "dia":
            return sorted(grupos.values(), key=lambda g: g["chave"])
        return sorted(grupos.values(), key=lambda g: (-g["total"], g["rotulo"]))

    # ============================================================ agenda
    def _janela_agenda(self, args, ctx, max_dias=31, msg=None):
        ini, fim = args.get("inicio"), args.get("fim")
        hoje = _ini_dia(ctx.agora)
        i = F.parse_dt(ini, "inicio") if ini else hoje
        f = F.parse_dt(fim, "fim") if fim else i + timedelta(days=max_dias) - timedelta(seconds=1)
        if i > f:
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "O início do período é posterior ao fim.")
        if f - i > timedelta(days=max_dias):
            raise F.ErroFerramenta("PERIODO_MUITO_LONGO", msg or f"O período máximo é de {max_dias} dias.")
        return i, f, _per(i, f, not ini)  # resolverJanelaAFrente: padrão = sem `inicio`

    def _agenda(self, args, ctx):
        sid = ctx.site.id
        i, f, per = self._janela_agenda(args, ctx, 31, "O período máximo da agenda é de 31 dias. Reduza o intervalo.")
        situacao = args.get("situacao", "validos")
        tipo = args.get("tipo")
        pedidas = [tipo] if tipo else ["eventos", "reservas"]
        consultadas, avisos, erros = [], [], []
        nomes_secao = {"eventos": ("Eventos não incluídos", "Eventos"),
                       "reservas": ("Reservas de áreas comuns não incluídas", "Áreas comuns")}
        for sec in pedidas:
            r = self._recusa(ctx, f"agenda:{sec}") if not tipo else None
            if r:
                erros.append(r)
                prefixo, modulo = nomes_secao[sec]
                avisos.append(f"{prefixo}: sem permissão neste site." if r[0] == "SEM_PERMISSAO"
                              else f"{prefixo}: módulo {modulo} desabilitado neste site.")
            else:
                consultadas.append(sec)
        if not consultadas:
            raise F.ErroFerramenta(*erros[0])
        termo = args.get("termo")
        areas = {a.id for a in self.m.areas_comuns.values() if a.site_id == sid and termo and casa_termo(a.nome, termo)}
        lista = []
        n_ev = n_res = None
        if "reservas" in consultadas:
            sel = []
            for r in self.m.reservas.values():
                if r.site_id != sid or r.status not in STATUS_RESERVAS[situacao]:
                    continue
                if not (r.fim >= i and r.inicio < f):
                    continue
                area = self.m.areas_comuns[r.area_id]
                if termo:
                    if areas and r.area_id not in areas:
                        continue
                    if not areas and not casa_termo(r.titulo or area.nome, termo):
                        continue
                sel.append(r)
            n_res = len(sel)
            for r in sel:
                area = self.m.areas_comuns[r.area_id]
                ev = self.m.eventos_agendados.get(r.evento_id) if r.evento_id else None
                lista.append({"tipo": "RESERVA", "id": r.id, "titulo": (r.titulo or area.nome)[:500],
                              "area": {"id": area.id, "nome": area.nome}, "inicio": F.fmt(r.inicio),
                              "fim": F.fmt(r.fim), "status": r.status, "status_descricao": ROTULOS_STATUS_AGENDA[r.status],
                              "inscritos": ev.inscritos if ev else None, "capacidade": None,
                              "convidados_previstos": r.convidados_previstos,
                              "responsavel": self._pessoa_ref(r.responsavel_id),
                              "unidade": self._unidade_ref(self.m.pessoas[r.responsavel_id].unidade_id)
                              if r.responsavel_id else None, "_t": r.inicio})
        if "eventos" in consultadas:
            com_reserva = {r.evento_id for r in self.m.reservas.values() if r.evento_id}
            sel = []
            for e in self.m.eventos_agendados.values():
                if e.site_id != sid or e.status not in STATUS_EVENTOS[situacao]:
                    continue
                if not (e.inicio < f and e.fim > i):
                    continue
                if "reservas" in consultadas and e.id in com_reserva:
                    continue
                if termo:
                    if areas and e.area_id not in areas and not casa_termo(e.nome, termo):
                        continue
                    if not areas and not casa_termo(e.nome, termo):
                        continue
                sel.append(e)
            n_ev = len(sel)
            for e in sel:
                area = self.m.areas_comuns.get(e.area_id) if e.area_id else None
                lista.append({"tipo": "EVENTO", "id": e.id, "titulo": e.nome[:500],
                              "area": {"id": area.id, "nome": area.nome} if area else None,
                              "inicio": F.fmt(e.inicio), "fim": F.fmt(e.fim), "status": e.status,
                              "status_descricao": ROTULOS_STATUS_AGENDA[e.status], "inscritos": e.inscritos,
                              "capacidade": e.capacidade, "convidados_previstos": None, "responsavel": None,
                              "unidade": None, "_t": e.inicio})
        lista.sort(key=lambda x: (x["_t"], x["tipo"], x["id"]))
        for x in lista:
            del x["_t"]
        lim = args.get("limite", 20)
        itens = lista[:lim]
        eventos_itens = [x for x in lista if x["tipo"] == "EVENTO"]
        link = L.link_agenda(consultadas=consultadas, n_eventos=n_ev or 0, n_reservas=n_res or 0, inicio=i, fim=f,
                             situacao=situacao, area_id=next(iter(areas)) if len(areas) == 1 else None,
                             evento_unico=eventos_itens[0]["id"] if len(eventos_itens) == 1 else None,
                             termo_so_titulo=bool(termo) and not areas)
        fonte = {("eventos",): "Eventos", ("reservas",): "Áreas comuns"}.get(tuple(consultadas), "Eventos e Áreas comuns")
        return self._envelope("agenda", fonte, ctx, per, itens, len(lista), link, avisos,
                              totais={"eventos": n_ev, "reservas": n_res})

    # ============================================================ visitas_abertas
    def _visitas_abertas(self, args, ctx):
        sid = ctx.site.id
        grupo = args.get("status", "ACTIVE")
        data_de = args.get("data_de", "visita")
        per = None
        i = f = None
        if "inicio" in args or "fim" in args:
            msg = "O período máximo de convites é de 31 dias. Reduza o intervalo."
            if data_de == "criacao":
                i, f, per = self._periodo(args, ctx)
                if f - i > timedelta(days=31):
                    raise F.ErroFerramenta("PERIODO_MUITO_LONGO", msg)
            else:
                i, f, per = self._janela_agenda(args, ctx, 31, msg)
        tt = F.tokens(args["termo"]) if args.get("termo") else None
        agora = ctx.agora
        sel = []
        for c in self.m.convites.values():
            if c.site_id != sid:
                continue
            vencido = c.status in ("PENDING", "PENDING_APPROVAL", "ACTIVE") and c.valido_ate <= agora
            efetivo = "EXPIRED" if vencido else c.status
            if grupo == "ACTIVE" and not (c.status == "ACTIVE" and not vencido):
                continue
            if grupo == "PENDING" and not (c.status in F.STATUS_PENDENTES and not vencido):
                continue
            if "tipo" in args and c.tipo != args["tipo"]:
                continue
            if i is not None:
                if data_de == "criacao":
                    if not (c.criado_em and i <= c.criado_em < f):
                        continue
                elif not (c.data_visita < f and c.valido_ate > i):
                    continue
            if tt:
                alvo = c.convidado_nome
                if c.anfitriao_id:
                    alvo += " " + self.m.pessoas[c.anfitriao_id].nome
                if c.unidade_id:
                    alvo += " " + self.m.unidades[c.unidade_id].nome
                if not F.casa_tokens(tt, F.tokens(alvo, F._STOP_UNIDADE)):
                    continue
            sel.append((c, efetivo))
        if data_de == "criacao" and i is not None:
            sel.sort(key=lambda x: (x[0].criado_em, x[0].id), reverse=True)
        else:
            sel.sort(key=lambda x: (x[0].data_visita, x[0].id))
        lim = args.get("limite", 20)
        itens = []
        for c, efetivo in sel[:lim]:
            ult = None
            if c.pessoa_id:
                evs = [e for e in self.m.eventos if e.pessoa_id == c.pessoa_id and e.site_id == sid and e.t <= agora]
                if evs:
                    e = evs[-1]
                    ult = {"ocorrido_em": F.fmt(e.t), "concedido": e.decisao == "GRANTED",
                           "motivo_descricao": MOTIVOS.get(e.motivo, e.motivo), "local": self._local_ref(e.local_id)}
            itens.append({"convite_id": c.id, "convidado_nome": c.convidado_nome, "tipo": c.tipo, "status": efetivo,
                          "anfitriao": self._pessoa_ref(c.anfitriao_id), "unidade": self._unidade_ref(c.unidade_id),
                          "data_visita": F.fmt(c.data_visita), "valido_ate": F.fmt(c.valido_ate),
                          "criado_em": F.fmt(c.criado_em), "origem": c.origem,
                          "janela_diaria": c.janela, "ultimo_acesso": ult})
        link = L.link_visitantes_r4(status=grupo, tipo=args.get("tipo"), com_datas=i is not None, com_termo=bool(tt))
        return self._envelope("visitas_abertas", "Visitantes", ctx, per, itens, len(sel), link)

    # ============================================================ encomendas
    def _encomendas(self, args, ctx):
        sid = ctx.site.id
        situacao = args.get("situacao")
        avisos = []
        explicita = "inicio" in args or "fim" in args
        per = None
        i = f = None
        desde = None
        if explicita:
            i, f, per = self._periodo(args, ctx)
        elif situacao in (None, "retirada"):
            desde = ctx.agora - timedelta(days=7)
            per = _per(desde, ctx.agora, True)
            # Como no backend: o aviso vale sem situação e com "retirada" (design-operacao A.4).
            avisos.append("Aguardando e contestadas: todas, de qualquer data; retiradas: últimos 7 dias.")
        termo = normalizar_busca(args["termo"]) if args.get("termo") else None
        base = []
        for e in self.m.encomendas.values():
            if e.site_id != sid or e.chegou > ctx.agora:
                continue
            if termo and termo not in normalizar_busca(e.descricao):
                continue
            if explicita and not (i <= e.chegou <= f):
                continue
            if desde is not None and not (e.status in ("ARRIVED", "CONTESTED") or e.chegou >= desde):
                continue
            base.append(e)
        rot = lambda e: self.m.unidades[e.unidade_id].nome if e.unidade_id else None
        unidades = []
        if args.get("unidade"):
            unidades = sorted({rot(e) for e in base if rot(e) and casa_unidade(rot(e), args["unidade"])})
            base = [e for e in base if rot(e) in unidades]
        cont = {"aguardando": 0, "retirada": 0, "contestada": 0}
        for e in base:
            cont[SITUACAO_ENCOMENDA[e.status]] += 1
        sel = [e for e in base if situacao is None or SITUACAO_ENCOMENDA[e.status] == situacao]
        sel.sort(key=lambda e: (e.chegou, e.id), reverse=True)
        lim = args.get("limite", 20)
        itens = [{"id": e.id, "situacao": SITUACAO_ENCOMENDA[e.status],
                  "confirmada_pelo_morador": e.status == "RESIDENT_CONFIRMED", "unidade": rot(e),
                  "destinatario": self._pessoa_ref(e.pessoa_id) if e.escopo == "PERSON" else None,
                  "descricao": e.descricao[:500], "chegou_em": F.fmt(e.chegou), "retirada_em": F.fmt(e.retirada),
                  "retirada_por": e.retirada_por} for e in sel[:lim]]
        link = L.link_entregas(total=len(sel), item_unico=itens[0]["id"] if len(sel) == 1 and itens else None,
                               situacao=situacao, com_termo=bool(termo), inicio=i, fim=f,
                               com_unidade=bool(args.get("unidade")))
        return self._envelope("encomendas", "Entregas", ctx, per, itens, len(sel), link, avisos,
                              contagem_por_situacao=cont, unidades_consultadas=unidades[:10])

    # ============================================================ estacionamento
    def _estacionamento(self, args, ctx):
        sid = ctx.site.id
        if "zona" in args and "unidade" in args:
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "Use zona ou unidade, não as duas.")
        modo = args.get("modo") or ("veiculos" if "placa" in args else "unidades" if "unidade" in args else "lotacao")
        avisos = []
        zonas_site = sorted((z for z in self.m.zonas.values() if z.site_id == sid), key=lambda z: z.id)
        zonas = zonas_site
        filtro_zona = False
        if "zona" in args:
            palavras = [p for p in normalizar_busca(args["zona"]).split(" ") if p]
            if palavras and all(p in PALAVRAS_GENERICAS_ZONA or p in _PALAVRAS_IGNORADAS for p in palavras):
                avisos.append(f"'{args['zona']}' não é nome de zona; considerei todas as zonas.")
            else:
                zonas = [z for z in zonas_site if casa_termo(z.nome, args["zona"])]
                filtro_zona = True
                if not zonas:
                    raise F.ErroFerramenta("ENTIDADE_NAO_ENCONTRADA",
                                           f"Nenhuma zona '{args['zona']}' neste site. Zonas: "
                                           + ", ".join(z.nome for z in zonas_site) + ".")
        ids_zonas = {z.id for z in zonas}
        abertas = [e for e in self.m.estadias if e.site_id == sid and e.saiu is None and e.entrou <= ctx.agora]
        ocup = {z.id: sum(1 for e in abertas if e.zona_id == z.id) for z in zonas_site}
        controles = [c for c in self.m.controles_vagas.values() if self.m.unidades[c.unidade_id].site_id == sid]
        if "unidade" in args:
            controles = [c for c in controles if casa_unidade(self.m.unidades[c.unidade_id].nome, args["unidade"])]
            if not controles:
                raise F.ErroFerramenta("ENTIDADE_NAO_ENCONTRADA",
                                       f"Nenhuma unidade com controle de vagas casa com '{args['unidade']}'.")
        controles.sort(key=lambda c: self.m.unidades[c.unidade_id].nome)

        def linha_unidade(c):
            ocupadas = len(c.ocupantes) if c.ativo else 0
            return {"unidade": self._unidade_ref(c.unidade_id), "controle_ativo": c.ativo, "capacidade": c.capacidade,
                    "ocupadas": ocupadas, "reservadas": 0, "livres": max(c.capacidade - ocupadas, 0),
                    "excesso": max(ocupadas - c.capacidade, 0), "em_reconciliacao": False,
                    "placas": [p for p, _, _ in c.ocupantes][:5] if c.ativo else []}

        ativas = [z for z in zonas if z.ativa]
        resumo_zonas = None
        if modo != "unidades" and ativas:
            cap = sum(z.capacidade for z in ativas)
            oc = sum(ocup[z.id] for z in ativas)
            resumo_zonas = {"capacidade": cap, "ocupadas": oc, "livres": max(cap - oc, 0)}
        resumo_unidades = None
        ctl_ativos = [linha_unidade(c) for c in controles if c.ativo]
        if not filtro_zona and ctl_ativos:
            resumo_unidades = {"controladas": len(ctl_ativos), "capacidade": sum(u["capacidade"] for u in ctl_ativos),
                               "ocupadas": sum(u["ocupadas"] for u in ctl_ativos), "reservadas": 0,
                               "livres": sum(u["livres"] for u in ctl_ativos),
                               "com_excesso": sum(1 for u in ctl_ativos if u["excesso"] > 0)}
        lim = args.get("limite", 20)
        placa = F.normalizar_placa(args.get("placa"))
        com_ocupante = False
        if modo == "lotacao":
            lista = [{"zona": {"id": z.id, "nome": z.nome}, "ativa": z.ativa, "capacidade": z.capacidade,
                      "ocupadas": ocup[z.id], "livres": max(z.capacidade - ocup[z.id], 0)} for z in zonas]
        elif modo == "unidades":
            lista = sorted((linha_unidade(c) for c in controles), key=lambda u: (-u["excesso"], u["unidade"]["nome"]))
        else:
            lista = []
            for e in abertas:
                if e.zona_id in ids_zonas and (not placa or e.placa == placa):
                    z = self.m.zonas[e.zona_id]
                    lista.append({"placa": e.placa, "zona": {"id": z.id, "nome": z.nome}, "unidade": None,
                                  "entrou_em": F.fmt(e.entrou), "origem": "MANUAL", "_t": e.entrou})
            if not filtro_zona:
                for c in controles:
                    if not c.ativo:
                        continue
                    for p, t, origem in c.ocupantes:
                        if placa and p != placa:
                            continue
                        com_ocupante = True
                        lista.append({"placa": p, "zona": None, "unidade": self._unidade_ref(c.unidade_id),
                                      "entrou_em": F.fmt(t), "origem": origem, "_t": t})
            lista.sort(key=lambda x: x["_t"], reverse=True)
            for x in lista:
                del x["_t"]
        if modo != "unidades" and "unidade" not in args and resumo_unidades is None and modo == "unidades":
            pass
        link = L.link_estacionamento(modo=modo, zonas_casadas=len(zonas) if filtro_zona else None,
                                     zona_id=zonas[0].id if filtro_zona and len(zonas) == 1 else None,
                                     com_placa=bool(placa), com_ocupante_de_unidade=com_ocupante,
                                     com_unidade="unidade" in args,
                                     unidade_unica=controles[0].unidade_id if "unidade" in args and len(controles) == 1
                                     else None)
        return self._envelope("estacionamento", "Estacionamento", ctx, None, lista[:lim], len(lista), link, avisos,
                              modo=modo, consultado_em=F.fmt(ctx.agora),
                              resumo={"zonas": resumo_zonas, "unidades": resumo_unidades})

    # ============================================================ status_dispositivos
    def _status_dispositivos(self, args, ctx):
        sid = ctx.site.id
        tipo = args.get("tipo")
        termo = args.get("termo")
        if termo and tipo == "controladora":
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "A controladora do site não tem filtro por nome.")
        secoes = {"leitora": tipo in (None, "leitora"), "camera": tipo in (None, "camera"),
                  "controladora": tipo in (None, "controladora")}
        avisos = []
        rotulos = {"leitora": "Leitoras não incluídas: sem permissão de leitoras neste site.",
                   "camera": "Câmeras não incluídas: sem permissão de câmeras neste site.",
                   "controladora": "Controladora não incluída: sem permissão neste site."}
        permitidas = {}
        for sec, pedida in secoes.items():
            ok = pedida and self._permite(ctx, f"status_dispositivos:{sec}")
            permitidas[sec] = ok
            if pedida and not ok and tipo is None:
                avisos.append(rotulos[sec])
        if tipo is None and not any(permitidas.values()):
            raise F.ErroFerramenta("SEM_PERMISSAO", "Você não tem permissão para consultar o estado dos dispositivos "
                                                    "neste site.")
        tt = F.tokens(termo) if termo else None
        linhas = []
        contagem = {"leitoras": None, "cameras": None}

        def conta(lista):
            c = {"online": 0, "offline": 0, "instavel": 0, "desconhecido": 0}
            for x in lista:
                c[x["situacao"].lower()] += 1
            return c
        if permitidas["leitora"]:
            ls = []
            for d in self.m.dispositivos.values():
                if d.site_id != sid or not d.acs:
                    continue
                if tt and not F.casa_tokens(tt, F.tokens(d.nome + " " + self.m.locais[d.local_id].nome)):
                    continue
                ls.append({"tipo": "LEITORA", "id": d.id, "nome": d.nome, "local": self._local_ref(d.local_id),
                           "situacao": d.status, "motivo": d.motivo if d.status != "ONLINE" else None,
                           "ultimo_contato_em": F.fmt(d.ultimo_contato)})
            contagem["leitoras"] = conta(ls)
            linhas += ls
        if permitidas["camera"]:
            cs = []
            for c in self.m.cameras.values():
                if c.site_id != sid:
                    continue
                alvo = c.nome + (" " + self.m.locais[c.local_id].nome if c.local_id else "")
                if tt and not F.casa_tokens(tt, F.tokens(alvo)):
                    continue
                cs.append({"tipo": "CAMERA", "id": c.id, "nome": c.nome, "local": self._local_ref(c.local_id),
                           "situacao": c.situacao, "motivo": c.motivo if c.situacao != "ONLINE" else None,
                           "ultimo_contato_em": F.fmt(c.ultimo_contato)})
            contagem["cameras"] = conta(cs)
            linhas += cs
        if not tt:
            linhas = [x for x in linhas if x["situacao"] != "ONLINE"]
        linhas.sort(key=lambda x: (ORDEM_SITUACAO[x["situacao"]], x["nome"]))
        controladora = None
        if permitidas["controladora"]:
            c = ctx.site.controladora or {"nome": "Controladora", "situacao": "SEM_CONTROLADORA",
                                          "visto_por_ultimo_em": None}
            controladora = {"nome": c["nome"], "situacao": c["situacao"],
                            "visto_por_ultimo_em": F.fmt(c["visto_por_ultimo_em"])}
        leitora_ok = self._permite(ctx, "status_dispositivos:leitora")
        camera_ok = self._permite(ctx, "status_dispositivos:camera")
        if tipo == "controladora":
            link = None
        elif tipo == "leitora":
            link = L.link_tela(L.DISPOSITIVOS, {"aba": "leitoras"})
        elif tipo == "camera":
            link = L.link_tela(L.DISPOSITIVOS, {"aba": "cameras"}) if leitora_ok else L.VIDEO_MONITORAMENTO
        elif leitora_ok:
            so_cameras = bool(linhas) and all(x["tipo"] == "CAMERA" for x in linhas)
            link = L.link_tela(L.DISPOSITIVOS, {"aba": "cameras" if so_cameras and camera_ok else "leitoras"})
        elif camera_ok:
            link = L.VIDEO_MONITORAMENTO
        else:
            link = None
        return self._envelope("status_dispositivos", "Dispositivos", ctx, None, linhas[:50], len(linhas), link, avisos,
                              consultado_em=F.fmt(ctx.agora), controladora=controladora, contagem=contagem)

    # ============================================================ comunicados
    def _comunicados(self, args, ctx):
        sid = ctx.site.id
        sel = [c for c in self.m.comunicados.values() if c.site_id == sid and c.publicado <= ctx.agora
               and (c.expira is None or c.expira > ctx.agora)]
        if args.get("urgentes"):
            sel = [c for c in sel if c.tipo == "URGENTE"]
        sel.sort(key=lambda c: (c.publicado, c.id), reverse=True)
        lim = args.get("limite", 10)
        itens = [{"id": c.id, "titulo": c.titulo[:500], "tipo": c.tipo if c.tipo in ("URGENTE", "NOTIFICACAO", "AVISO")
                  else "AVISO", "fixado": c.fixado, "publicado_em": F.fmt(c.publicado), "expira_em": F.fmt(c.expira),
                  "autor": c.autor[:80], "texto": c.texto[:300]} for c in sel[:lim]]
        # linkComunicados do backend: `comunicado=<id>` só quando o filtro deixou exatamente um.
        link = L.link_tela(L.COMUNICADOS, {"comunicado": itens[0]["id"]}) if len(sel) == 1 and itens else L.COMUNICADOS
        return self._envelope("comunicados", "Mural de comunicados", ctx, None, itens, len(sel), link,
                              consultado_em=F.fmt(ctx.agora))

    # ============================================================ plantas
    def _plantas(self, args, ctx):
        sid = ctx.site.id
        self._checa_id(self.m.locais, args.get("local_id"), sid, "Local")
        termo = args.get("termo")
        sel = []
        for p in sorted(self.m.plantas.values(), key=lambda p: p.id):
            if p.site_id != sid:
                continue
            if "local_id" in args and args["local_id"] not in p.local_ids:
                continue
            if termo:
                alvos = [p.nome, p.vista_nome or ""] + [self.m.locais[l].nome for l in p.local_ids]
                if not any(casa_termo(a, termo) for a in alvos) and not casa_termo(" ".join(alvos), termo):
                    continue
            sel.append(p)
        itens = [{"id": p.id, "nome": p.nome,
                  "vista": {"id": p.vista_id, "nome": p.vista_nome} if p.vista_id else None,
                  "locais": [self._local_ref(l) for l in p.local_ids[:10]], "mais_locais": max(len(p.local_ids) - 10, 0)}
                 for p in sel]
        vistas = {p.vista_id for p in sel}
        link = L.link_planta(next(iter(vistas)) if len(vistas) == 1 and None not in vistas else None)
        return self._envelope("plantas", "Planta baixa", ctx, None, itens[:50], len(sel), link)

    # ============================================================ resolver_entidade(beacon)
    def _candidatos_beacon(self, tt, termo, ctx, item):
        sid = ctx.site.id
        resto = [t for t in tt if t not in PALAVRAS_GENERICAS_BEACON]
        tt = resto or tt
        cands = []
        for b in sorted(self.m.beacons.values(), key=lambda b: (b.nome, b.id)):
            if b.site_id != sid:
                continue
            v = self._vinculo_em(b, ctx.agora)
            alvo = b.nome + (" " + (v.rotulo or "") if v is not None and v.tipo != "PERSON" else "")
            if not F.casa_tokens(tt, F.tokens(alvo)):
                continue
            if v is None:
                det = "Tag RTLS · sem vínculo"
            else:
                quem = self.m.pessoas[v.pessoa_id].nome if v.pessoa_id else v.rotulo
                det = f"Tag RTLS · vinculada a {quem}"
            cands.append((b.nome, item(b.id, b.nome, det, "ACTIVE", sid)))
        return cands

    # ============================================================ rastreamento
    def _rastreamento(self, args, ctx):
        sid = ctx.site.id
        modo = args["modo"]
        tem = lambda k: k in args
        if tem("pessoa_id") and modo != "trajeto":
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "pessoa_id só vale no modo trajeto.")
        if tem("beacon_id") and modo not in ("posicao", "trajeto"):
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "beacon_id só vale nos modos posicao e trajeto.")
        if tem("local_id") and modo not in ("ocupacao", "alertas"):
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "local_id só vale nos modos ocupacao e alertas.")
        if tem("status") and modo != "alertas":
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "status só vale no modo alertas.")
        if modo == "posicao" and not tem("beacon_id"):
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "O modo posicao precisa de beacon_id.")
        if modo == "trajeto" and tem("pessoa_id") == tem("beacon_id"):
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "Informe exatamente um entre pessoa_id e beacon_id.")
        beacon = None
        if tem("beacon_id"):
            beacon = self.m.beacons.get(args["beacon_id"])
            if beacon is None or beacon.site_id != sid:
                raise F.ErroFerramenta("ENTIDADE_NAO_ENCONTRADA", f"Tag {args['beacon_id']} não encontrada neste site.")
        self._checa_id(self.m.locais, args.get("local_id"), sid, "Local")
        lim = args.get("limite", 20)
        tag = lambda b: {"id": b.id, "nome": b.nome} if b else None
        if modo == "posicao":
            pos = next((p for p in self.m.posicoes_rtls if p.beacon_id == beacon.id), None)
            status = "SEM_POSICAO" if pos is None else ("LAST_SEEN" if pos.obsoleta else "LIVE")
            planta = self._planta_do_local(pos.local_id, sid) if pos else None
            item = {"tag": tag(beacon), "alvo": self._alvo_do_vinculo(self._vinculo_em(beacon, ctx.agora)),
                    "status": status, "visto_em": F.fmt(pos.visto) if pos else None,
                    "local": self._local_ref(pos.local_id) if pos else None,
                    "gateway": self._disp_ref(pos.gateway_id) if pos and pos.gateway_id else None,
                    "planta": {"id": planta.id, "nome": planta.nome} if planta else None}
            link = L.link_rastreamento(modo="ao_vivo", planta=planta.id if planta else None, beacon=beacon.id)
            return self._envelope("rastreamento", "Rastreamento RTLS", ctx, None, [item], 1, link, modo="posicao")
        if modo == "trajeto":
            i, f, per = self._periodo(args, ctx)
            if f - i > timedelta(days=7):
                raise F.ErroFerramenta("PERIODO_MUITO_LONGO", "O trajeto aceita no máximo 7 dias. Reduza o intervalo.")
            corte = min(f, ctx.agora)
            pessoa = self._checa_id(self.m.pessoas, args.get("pessoa_id"), sid, "Pessoa") if tem("pessoa_id") else None
            sess = []
            for s in self.m.sessoes_rtls:
                if s.site_id != sid:
                    continue
                fim_s = s.fim or ctx.agora
                if not (s.inicio <= corte and fim_s >= i):
                    continue
                b = self.m.beacons[s.beacon_id]
                if beacon is not None and s.beacon_id != beacon.id:
                    continue
                if pessoa is not None:
                    v = self._vinculo_em(b, s.inicio)
                    if v is None or v.pessoa_id != pessoa.id:
                        continue
                sess.append(s)
            sess.sort(key=lambda s: s.inicio)
            beacons_usados = sorted({s.beacon_id for s in sess})
            vinculos_na_janela = lambda b: [v for v in b.vinculos if v.inicio <= corte and (v.fim is None or v.fim >= i)]
            avisos = []
            if beacon is not None and len(vinculos_na_janela(beacon)) > 1:
                avisos.append("A tag teve mais de um vínculo no período; o trajeto inclui outro portador.")
            itens, por_local, total_seg = [], {}, 0
            for s in sess:
                ini_c, fim_c = max(s.inicio, i), min(s.fim or ctx.agora, corte)
                dur = int((fim_c - ini_c).total_seconds())
                total_seg += dur
                aberta = s.fim is None and corte >= ctx.agora
                pl = por_local.setdefault(s.local_id, {"local": self._local_ref(s.local_id), "passagens": 0,
                                                       "duracao_segundos": 0})
                pl["passagens"] += 1
                pl["duracao_segundos"] += dur
                itens.append({"local": self._local_ref(s.local_id),
                              "gateway": self._disp_ref(s.gateway_id) if s.gateway_id else None,
                              "inicio": F.fmt(ini_c), "fim": None if aberta else F.fmt(fim_c), "duracao_segundos": dur,
                              "planta": self._planta_ref(s.local_id, sid)})
            if pessoa is not None:
                alvo = {"tipo": "PERSON", "pessoa": self._pessoa_ref(pessoa.id), "rotulo": pessoa.nome}
                b_tag = self.m.beacons[beacons_usados[0]] if len(beacons_usados) == 1 else None
            else:
                alvo = self._alvo_do_vinculo(self._vinculo_em(beacon, ctx.agora))
                b_tag = beacon
            um = b_tag is not None and len(vinculos_na_janela(b_tag)) == 1 and (beacon is not None or len(beacons_usados) == 1)
            link = (L.link_rastreamento(modo="trajetoria", beacon=b_tag.id, **{"from": L.iso_utc(i), "to": L.iso_utc(f)})
                    if um else L.link_rastreamento(modo="trajetoria"))
            por = sorted(por_local.values(), key=lambda x: -x["duracao_segundos"])[:10]
            return self._envelope("rastreamento", "Rastreamento RTLS", ctx, per, itens[-lim:], len(itens), link, avisos,
                                  modo="trajeto", alvo=alvo, tag=tag(b_tag), duracao_total_segundos=total_seg,
                                  por_local=por)
        if modo == "alertas":
            status = args.get("status", "OPEN")
            com_periodo = tem("inicio") or tem("fim")
            per = None
            i = f = None
            if status != "OPEN" or com_periodo:
                i, f, per = self._periodo(args, ctx)
                if f - i > timedelta(days=31):
                    raise F.ErroFerramenta("PERIODO_MUITO_LONGO", "Alertas: consulte no máximo 31 dias.")
            sel = [a for a in self.m.alertas_rtls if a.site_id == sid and a.status == status
                   and (not tem("local_id") or a.local_id == args["local_id"])
                   and (i is None or (a.primeira >= i and a.ultima <= f))]
            sel.sort(key=lambda a: a.ultima, reverse=True)
            itens = []
            for a in sel[:lim]:
                b = self.m.beacons.get(a.beacon_id) if a.beacon_id else None
                alvo = None
                if a.pessoa_id:
                    alvo = {"tipo": "PERSON", "pessoa": self._pessoa_ref(a.pessoa_id),
                            "rotulo": self.m.pessoas[a.pessoa_id].nome}
                itens.append({"id": a.id, "tipo": a.tipo, "tipo_descricao": TIPO_ALERTA_RTLS.get(a.tipo, a.tipo),
                              "severidade": a.severidade, "status": a.status, "alvo": alvo, "tag": tag(b),
                              "local": self._local_ref(a.local_id), "politica": a.politica,
                              "primeira_em": F.fmt(a.primeira), "ultima_em": F.fmt(a.ultima),
                              "reconhecido_em": F.fmt(a.reconhecido), "encerrado_em": F.fmt(a.encerrado)})
            link = L.link_rtls_alertas(status=status, com_periodo=com_periodo, inicio=i, fim=f)
            return self._envelope("rastreamento", "Rastreamento RTLS", ctx, per, itens, len(sel), link, modo="alertas")
        if modo == "emergencia":
            per = None
            chamadas = [c for c in self.m.chamadas if c.site_id == sid]
            if tem("inicio") or tem("fim"):
                i, f, per = self._periodo(args, ctx)
                if f - i > timedelta(days=31):
                    raise F.ErroFerramenta("PERIODO_MUITO_LONGO", "Chamadas de emergência: consulte no máximo 31 dias.")
                chamadas = [c for c in chamadas if i <= c.inicio <= f]
                chamadas.sort(key=lambda c: c.inicio, reverse=True)
            else:
                chamadas = [c for c in chamadas if c.status == "OPEN" or c.inicio >= ctx.agora - timedelta(days=31)]
                chamadas.sort(key=lambda c: (c.status == "OPEN", c.inicio), reverse=True)
            if not chamadas:
                return self._envelope("rastreamento", "Rastreamento RTLS", ctx, per, [], 0, None, modo="emergencia",
                                      chamada=None)
            ch = chamadas[0]
            ausentes = []
            seguros = 0
            for bid, chegou in ch.snapshot:
                pos = next((p for p in self.m.posicoes_rtls if p.beacon_id == bid), None)
                seguro = chegou or (ch.status != "CLOSED" and pos is not None and not pos.obsoleta
                                    and pos.local_id == ch.ponto_encontro_id)
                if seguro:
                    seguros += 1
                    continue
                b = self.m.beacons[bid]
                ausentes.append({"alvo": self._alvo_do_vinculo(self._vinculo_em(b, ch.inicio)), "tag": tag(b),
                                 "ultimo_local": self._local_ref(pos.local_id) if pos else None,
                                 "visto_em": F.fmt(pos.visto) if pos else None,
                                 "sem_sinal": pos is None or pos.obsoleta})
            chamada = {"id": ch.id, "nome": ch.nome, "status": ch.status,
                       "ponto_encontro": self._local_ref(ch.ponto_encontro_id), "iniciada_em": F.fmt(ch.inicio),
                       "encerrada_em": F.fmt(ch.fim), "total_inicial": len(ch.snapshot), "seguros": seguros,
                       "ausentes": len(ausentes)}
            return self._envelope("rastreamento", "Rastreamento RTLS", ctx, per, ausentes[:lim], len(ausentes), None,
                                  modo="emergencia", chamada=chamada)
        # ocupacao
        vivas = [p for p in self.m.posicoes_rtls if not p.obsoleta and self.m.locais[p.local_id].site_id == sid
                 and (not tem("local_id") or p.local_id == args["local_id"])]
        pessoas, por_local, outras = [], {}, 0
        for p in sorted(vivas, key=lambda p: p.visto, reverse=True):
            v = self._vinculo_em(self.m.beacons[p.beacon_id], ctx.agora)
            pl = por_local.setdefault(p.local_id, {"local": self._local_ref(p.local_id), "pessoas": 0, "outras_tags": 0})
            if v is not None and v.tipo == "PERSON":
                pl["pessoas"] += 1
                pessoas.append({"alvo": self._alvo_do_vinculo(v), "local": self._local_ref(p.local_id),
                                "visto_em": F.fmt(p.visto)})
            else:
                pl["outras_tags"] += 1
                outras += 1
        for lid, pl in por_local.items():
            cap = self.m.capacidades_rtls.get(lid)
            pl["capacidade"] = cap
            pl["lotacao_percentual"] = round(pl["pessoas"] * 100 / cap) if cap else None
        por = sorted(por_local.values(), key=lambda x: (-x["pessoas"], x["local"]["nome"]))[:20]
        planta = None
        if tem("local_id"):
            ps = [p for p in self.m.plantas.values() if p.site_id == sid and args["local_id"] in p.local_ids]
            planta = ps[0].id if len(ps) == 1 else None
        link = L.link_rastreamento(modo="ao_vivo", planta=planta) if planta else L.RASTREAMENTO
        return self._envelope("rastreamento", "Rastreamento RTLS", ctx, None, pessoas[:lim], len(pessoas), link,
                              modo="ocupacao", outras_tags=outras, por_local=por)

    # ============================================================ alarmes(procedimento)
    def _alarmes_procedimento(self, args, ctx):
        sid = ctx.site.id
        termo = args.get("termo")
        origem = args.get("origem")
        toks = tokens_procedimento(termo) if termo else []
        if termo and not toks and "alarme_id" not in args and not origem:
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "Diga o tipo de alarme (ex.: porta forçada, pânico).")
        procs = [p for p in self.m.procedimentos.values() if p.site_id in (sid, None)]
        avisos = []
        link = None
        resolvido = None
        escolhido = None
        candidatos: List[Tuple[int, object]] = []

        def ordenar(lista):
            return sorted(lista, key=lambda x: (-x[0], x[1].site_id is None, -x[1].atualizado.timestamp(), -x[1].versao))

        def por_origem(mod):
            return ordenar([(0, p) for p in procs if p.origem and p.origem.upper() == mod])

        if "alarme_id" in args:
            alarme = next((a for a in self.m.alarmes if a.id == args["alarme_id"]), None)
            if alarme is None or alarme.site_id != sid:
                raise F.ErroFerramenta("ENTIDADE_NAO_ENCONTRADA", "Alarme não encontrado neste site.")
            link = L.ALARMES
            if alarme.procedimento_id:
                p = self.m.procedimentos.get(alarme.procedimento_id)
                if p is not None and p.site_id in (sid, None):
                    candidatos, escolhido, resolvido = [(0, p)], p, "alarme"
            else:
                candidatos = por_origem(alarme.origem)
                if candidatos:
                    escolhido, resolvido = candidatos[0][1], "origem"
        elif toks:
            fold = lambda p: normalizar_busca(p.titulo + " " + (p.categoria or ""))
            for p in procs:
                if origem and (p.origem or "").upper() != origem:
                    continue
                score = sum(1 for t in toks if re.search(r"(^|[^a-z])" + re.escape(t), fold(p)))
                if score > 0:
                    candidatos.append((score, p))
            candidatos = ordenar(candidatos)
            if candidatos and candidatos[0][0] == len(toks):
                escolhido, resolvido = candidatos[0][1], "termo"
            elif candidatos:
                avisos.append("Nenhum procedimento casa com todo o tipo pedido; títulos parecidos em itens.")
        elif origem:
            candidatos = por_origem(origem)
            if candidatos:
                escolhido, resolvido = candidatos[0][1], "origem"
        candidatos = candidatos[:5]
        itens = [{"id": p.id, "titulo": p.titulo, "origem": p.origem,
                  "abrangencia": "site" if p.site_id else "ambiente"} for _, p in candidatos]
        proc = None
        if escolhido is not None:
            passos = [s[:300] for s in escolhido.passos if s.strip()]
            proc = {"id": escolhido.id, "titulo": escolhido.titulo, "categoria": escolhido.categoria,
                    "origem": escolhido.origem, "abrangencia": "site" if escolhido.site_id else "ambiente",
                    "versao": escolhido.versao, "atualizado_em": F.fmt(escolhido.atualizado),
                    "resolvido_por": resolvido, "passos": passos[:20], "passos_truncado": len(passos) > 20}
        return self._envelope("alarmes", "Central de alarmes", ctx, None, itens, len(itens), link, avisos,
                              modo="procedimento", metricas=None, procedimento=proc)

    # ============================================================ resumo_turno(equipe)
    def _resumo_turno_equipe(self, args, ctx):
        if "categoria" in args:
            raise F.ErroFerramenta("PARAMETRO_INVALIDO", "categoria só vale no modo livro.")
        sid = ctx.site.id
        agora = ctx.agora
        gestao = ctx.usuario.gestao_turnos
        com_janela = "inicio" in args or "fim" in args
        if com_janela and not gestao:
            raise F.ErroFerramenta("SEM_PERMISSAO", "Histórico e escala de turnos são só para gestão de turnos. Sem "
                                                    "período, mostro quem está de turno agora.")
        turnos = [t for t in self.m.turnos if t.site_id == sid and t.iniciado <= agora]
        escalas = [] if gestao else None
        if not com_janela:
            per = _per(agora, agora, True)
            sel = [t for t in turnos if t.status == "OPEN" and (t.previsto_fim is None or t.previsto_fim > agora)]
        else:
            i = F.parse_dt(args["inicio"], "inicio") if "inicio" in args else agora - timedelta(hours=12)
            if "fim" in args:
                f = F.parse_dt(args["fim"], "fim")
            else:
                f = i + timedelta(hours=12) if i > agora else agora
            if i > f:
                raise F.ErroFerramenta("PARAMETRO_INVALIDO", "O início do período é posterior ao fim.")
            if i > agora + timedelta(days=7):
                raise F.ErroFerramenta("PARAMETRO_INVALIDO", "Consulte no máximo 7 dias à frente.")
            if f - i > timedelta(days=7):
                raise F.ErroFerramenta("PERIODO_MUITO_LONGO", "O período máximo da equipe de turno é de 7 dias.")
            per = _per(i, f, False)
            if i >= agora:
                sel = [t for t in turnos if t.status == "OPEN" and t.previsto_fim is not None and t.previsto_fim > i]
            else:
                def fim_efetivo(t):
                    if t.encerrado is not None:
                        return t.encerrado
                    if t.previsto_fim is not None and t.previsto_fim <= agora:
                        return t.previsto_fim
                    return agora
                sel = [t for t in turnos if t.iniciado < f and fim_efetivo(t) > i]
            if f > agora:
                escalas = self._escalas_no_periodo(sid, max(i, agora), f)
        sel.sort(key=lambda t: t.iniciado, reverse=True)

        def situacao(t):
            if t.status == "CANCELLED":
                return "CANCELADO"
            if t.status == "CLOSED" or (t.previsto_fim is not None and t.previsto_fim <= agora):
                return "ENCERRADO"
            return "EM_PAUSA" if t.em_pausa else "EM_TURNO"
        itens = []
        for t in sel[:50]:
            st = situacao(t)
            enc = t.encerrado or (t.previsto_fim if st == "ENCERRADO" else None)
            itens.append({"id": t.id, "operador_nome": t.operador_nome, "situacao": st, "iniciado_em": F.fmt(t.iniciado),
                          "previsto_fim_em": F.fmt(t.previsto_fim), "encerrado_em": F.fmt(enc),
                          "voce": t.usuario_id == ctx.usuario.id})
        return self._envelope("resumo_turno", "Livro do posto e Turnos", ctx, per, itens, len(sel), L.link_turnos(),
                              modo="equipe", escalas=escalas)

    def _escalas_no_periodo(self, sid, i, f) -> List[dict]:
        saida = []
        for e in self.m.escalas:
            if e.site_id != sid:
                continue
            hi, mi = map(int, e.inicio.split(":"))
            hf, mf = map(int, e.fim.split(":"))
            d = (i - timedelta(days=1)).date()
            casou = False
            while d <= f.date() and not casou:
                if d.isoweekday() in e.dias_semana:
                    ini = datetime(d.year, d.month, d.day, hi, mi, tzinfo=FUSO)
                    fim = datetime(d.year, d.month, d.day, hf, mf, tzinfo=FUSO)
                    if fim <= ini:
                        fim += timedelta(days=1)
                    casou = fim > i and ini < f
                d += timedelta(days=1)
            if casou:
                saida.append({"nome": e.nome, "equipe": e.equipe, "inicio": e.inicio, "fim": e.fim,
                              "membros": e.membros[:10]})
        return saida[:10]

    # ============================================================ consultar_ajuda
    def _consultar_ajuda(self, args, ctx):
        """Executada pelo pacote do agente (como em produção, local no agente) sobre o índice real."""
        import json
        ajuda_ferramenta, _ = _pacote_ajuda()
        tela = getattr(ctx, "tela", None) or {}
        chave = next((k for k, u in self.m.usuarios.items() if u.id == ctx.usuario.id), "operador")
        layout = tela.get("layout")
        ctx_ajuda = ajuda_ferramenta.ContextoAjuda(
            site={"id": ctx.site.id, "nome": ctx.site.nome}, rota=tela.get("rota"), layout=layout,
            menu=tuple(menu_do_usuario(chave, layout)))
        params = next(t["function"]["parameters"] for t in F.carregar_tools()
                      if t["function"]["name"] == "consultar_ajuda")
        out = ajuda_ferramenta.executar(json.dumps(args, ensure_ascii=False), ctx_ajuda, corpus_ajuda(), params)
        if "erro" in out:
            raise F.ErroFerramenta(out["erro"]["codigo"], out["erro"]["mensagem"])
        return out
