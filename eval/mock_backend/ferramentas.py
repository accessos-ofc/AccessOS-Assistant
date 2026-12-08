"""Implementação simulada das ferramentas de shared/tools.json sobre o mundo sintético.

Ponto de entrada: `executar(nome_ferramenta, argumentos, usuario, agora=None)`.

Comportamento espelha o contrato (shared/README.md):
- valida os argumentos contra o JSON Schema de shared/tools.json e devolve
  `PARAMETRO_INVALIDO` quando não batem (como o adaptador do backend faria);
- aplica site ativo, permissões e módulo desabilitado antes de consultar;
- aplica os padrões de período (últimas 24 h; 12 h no livro sem turno aberto);
- devolve o envelope `{ferramenta, fonte, site, periodo, total, itens, truncado}`
  com no máximo 50 itens e `total` real, no formato de
  shared/tool_results.schema.json (conferido em `validar_saida=True`);
- monta `link_tela` com as rotas reais do PWA, como o backend (links.py é o porte de
  assistant-tool-links.ts), e devolve null quando não há tela que reproduza a resposta.
"""

from __future__ import annotations

import json
import re
import unicodedata
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from . import links as L
from .esquema import Validador
from .mundo import (FUSO, FUSO_NOME, MOTIVOS, TIPOS_CAMERA_PT, Evento, Mundo, Usuario,
                    mundo_padrao)
from .rodada4 import FerramentasRodada4, chave_da_politica, modo_alarmes, MSG_SEM_PERMISSAO_R4, MSG_MODULO_R4

RAIZ_REPO = Path(__file__).resolve().parents[2]
CAMINHO_TOOLS = RAIZ_REPO / "shared" / "tools.json"
CAMINHO_SCHEMA_RESULTADOS = RAIZ_REPO / "shared" / "tool_results.schema.json"

PERIODO_MAXIMO = timedelta(days=92)
# Convites que o filtro PENDING devolve (projetados como PENDING): aguardando cadastro ou aprovação.
STATUS_PENDENTES = ("PENDING", "PENDING_APPROVAL")
LIMITE_MAXIMO = 50


class ErroFerramenta(Exception):
    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


# --------------------------------------------------------------------------
# Contrato
# --------------------------------------------------------------------------

_TOOLS: Optional[list] = None
_VALIDADORES: Optional[Dict[str, Validador]] = None
_VALIDADOR_SAIDA: Optional[Validador] = None


def carregar_tools() -> list:
    global _TOOLS, _VALIDADORES
    if _TOOLS is None:
        _TOOLS = json.loads(CAMINHO_TOOLS.read_text(encoding="utf-8"))
        _VALIDADORES = {t["function"]["name"]: Validador(t["function"]["parameters"]) for t in _TOOLS}
    return _TOOLS


def validadores_argumentos() -> Dict[str, Validador]:
    carregar_tools()
    assert _VALIDADORES is not None
    return _VALIDADORES


def validador_saida() -> Validador:
    global _VALIDADOR_SAIDA
    if _VALIDADOR_SAIDA is None:
        _VALIDADOR_SAIDA = Validador(json.loads(CAMINHO_SCHEMA_RESULTADOS.read_text(encoding="utf-8")))
    return _VALIDADOR_SAIDA


def erros_de_argumentos(nome: str, argumentos: Any) -> List[str]:
    """Lista de erros de schema (vazia quando os argumentos são válidos)."""
    v = validadores_argumentos().get(nome)
    if v is None:
        return [f"ferramenta desconhecida: {nome}"]
    if not isinstance(argumentos, dict):
        return ["argumentos precisam ser um objeto JSON"]
    return list(v.erros(argumentos))


# --------------------------------------------------------------------------
# Texto
# --------------------------------------------------------------------------

_STOP = {"o", "a", "os", "as", "do", "da", "dos", "das", "de", "e", "no", "na", "nos", "nas", "em",
         "sr", "sra", "seu", "dona", "pelo", "pela", "ao", "um", "uma"}
# Na unidade, letras isoladas são o bloco ("Bloco A"): não podem ser descartadas como artigo.
_STOP_UNIDADE = {"do", "da", "de", "no", "na", "bloco", "apto", "apartamento", "ap", "unidade", "sala", "casa",
                 "torre", "n"}


def normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return t.lower()


def tokens(texto: str, stop=_STOP) -> List[str]:
    return [t for t in re.findall(r"[a-z]+|\d+", normalizar(texto)) if t not in stop]


def casa_tokens(termo: List[str], alvo: List[str]) -> bool:
    if not termo:
        return False
    for t in termo:
        if t.isdigit():
            if t not in alvo:
                return False
        elif not any(a.startswith(t) for a in alvo):
            return False
    return True


def normalizar_placa(p: Optional[str]) -> Optional[str]:
    if p is None:
        return None
    return re.sub(r"[^A-Za-z0-9]", "", p).upper()


def fmt(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(FUSO).isoformat() if dt else None


def parse_dt(valor: str, campo: str) -> datetime:
    try:
        dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except ValueError:
        raise ErroFerramenta("PARAMETRO_INVALIDO", f"'{campo}' não está em ISO-8601 com fuso: {valor}")
    if dt.tzinfo is None:
        raise ErroFerramenta("PARAMETRO_INVALIDO", f"'{campo}' precisa informar o fuso (ex.: -03:00).")
    return dt.astimezone(FUSO)


# --------------------------------------------------------------------------
# Execução
# --------------------------------------------------------------------------

class Backend(FerramentasRodada4):
    """Backend simulado. Use `executar` (função de módulo) para a instância padrão."""

    def __init__(self, mundo: Optional[Mundo] = None):
        self.m = mundo or mundo_padrao()
        self._tempos = [e.t for e in self.m.eventos]
        self._placas_site: Dict[int, Dict[str, list]] = {}
        for v in self.m.veiculos.values():
            self._placas_site.setdefault(v.site_id, {}).setdefault(v.placa, []).append(v)
        self.despachos = {
            "resolver_entidade": self._resolver_entidade,
            "buscar_passagens": self._buscar_passagens,
            "contar_passagens": self._contar_passagens,
            "ultima_passagem": self._ultima_passagem,
            "observacoes_lpr": self._observacoes_lpr,
            "contar_observacoes_lpr": self._contar_observacoes_lpr,
            "veiculo_por_placa": self._veiculo_por_placa,
            "eventos_camera": self._eventos_camera,
            "ocorrencias": self._ocorrencias,
            "alarmes": self._alarmes,
            "resumo_turno": self._resumo_turno,
            "visitas_abertas": self._visitas_abertas,
            "consultar_pessoas": self._consultar_pessoas,
        }
        self.despachos.update(self.despachos_rodada4())

    # ------------------------------------------------------------ público
    def executar(self, nome: str, argumentos: Union[dict, str, None], usuario: Union[str, dict, Usuario, None] = None,
                 agora: Union[str, datetime, None] = None, validar_saida: bool = False,
                 tela: Optional[dict] = None) -> dict:
        try:
            if nome not in self.despachos:
                raise ErroFerramenta("PARAMETRO_INVALIDO", f"Ferramenta desconhecida: {nome}.")
            if argumentos is None or argumentos == "":
                argumentos = {}
            if isinstance(argumentos, str):
                try:
                    argumentos = json.loads(argumentos)
                except json.JSONDecodeError as e:
                    raise ErroFerramenta("PARAMETRO_INVALIDO", f"Argumentos não são JSON válido ({e.msg}).")
            erros = erros_de_argumentos(nome, argumentos)
            if erros:
                raise ErroFerramenta("PARAMETRO_INVALIDO", "Parâmetro inválido: " + re.sub(r"^\$\.?:? ?", "", erros[0]))
            u = self._usuario(usuario)
            ag = self.m.agora if agora is None else (parse_dt(agora, "agora") if isinstance(agora, str) else agora)
            ctx = _Contexto(self.m, u, ag)
            ctx.tela = tela
            if nome != "resolver_entidade" or argumentos.get("tipo") != "site":
                ctx.site = self._site_permitido(argumentos.get("site_id"), u)
                # Como o backend (PLANO_RODADA4.md §5.1): a política da chamada é o nome e a chave de
                # chaveDaPolitica; as seções (placa, agenda, dispositivos) são avaliadas dentro da ferramenta.
                chave = chave_da_politica(nome, argumentos)
                for k in (nome, chave):
                    if k in u.sem_permissao:
                        raise ErroFerramenta("SEM_PERMISSAO", _MSG_SEM_PERMISSAO.get(
                            k, "Você não tem permissão para esta consulta neste site."))
                for k in (nome, chave):
                    if k in ctx.site.modulos_desabilitados:
                        raise ErroFerramenta("MODULO_DESABILITADO", _MSG_MODULO.get(
                            k, "Este módulo não está habilitado neste site."))
            else:
                ctx.site = self.m.sites[u.site_ativo]
            resultado = self.despachos[nome](argumentos, ctx)
        except ErroFerramenta as e:
            resultado = {"ferramenta": nome, "erro": {"codigo": e.codigo, "mensagem": e.mensagem}}
        if validar_saida:
            erros = list(validador_saida().erros(resultado))
            if erros:
                raise AssertionError(f"retorno de {nome} fora do schema: {erros[:5]}")
        return resultado

    # ------------------------------------------------------------ apoio
    def _usuario(self, usuario) -> Usuario:
        if usuario is None:
            return self.m.usuarios["operador"]
        if isinstance(usuario, Usuario):
            return usuario
        if isinstance(usuario, str):
            if usuario not in self.m.usuarios:
                raise ErroFerramenta("SEM_PERMISSAO", "Usuário desconhecido.")
            return self.m.usuarios[usuario]
        if isinstance(usuario, dict):
            base = self.m.usuarios.get(usuario.get("chave", "operador"), self.m.usuarios["operador"])
            return Usuario(usuario.get("id", base.id), usuario.get("nome", base.nome), usuario.get("papel", base.papel),
                           usuario.get("sites", base.sites), usuario.get("site_ativo", base.site_ativo),
                           usuario.get("sem_permissao", base.sem_permissao),
                           usuario.get("gestao_turnos", base.gestao_turnos))
        raise ErroFerramenta("SEM_PERMISSAO", "Usuário inválido.")

    def _site_permitido(self, site_id: Optional[int], u: Usuario):
        sid = site_id if site_id is not None else u.site_ativo
        if sid not in self.m.sites:
            raise ErroFerramenta("ENTIDADE_NAO_ENCONTRADA", f"Site {sid} não encontrado.")
        if sid not in u.sites:
            raise ErroFerramenta("SEM_PERMISSAO", "Você não tem acesso ao site informado.")
        return self.m.sites[sid]

    def _periodo(self, args: dict, ctx: "_Contexto", horas_padrao: float = 24,
                 inicio_padrao: Optional[datetime] = None):
        ini, fim = args.get("inicio"), args.get("fim")
        f = parse_dt(fim, "fim") if fim else ctx.agora
        if ini:
            i = parse_dt(ini, "inicio")
        elif inicio_padrao is not None and not fim:
            i = inicio_padrao
        else:
            i = f - timedelta(hours=horas_padrao)
        if i > f:
            raise ErroFerramenta("PARAMETRO_INVALIDO", "O início do período é posterior ao fim.")
        if f - i > PERIODO_MAXIMO:
            raise ErroFerramenta("PERIODO_MUITO_LONGO",
                                 "O período máximo de consulta é de 92 dias. Reduza o intervalo.")
        return i, f, {"inicio": fmt(i), "fim": fmt(f), "fuso": FUSO_NOME, "padrao_aplicado": not ini and not fim}

    def _envelope(self, nome, fonte, ctx, periodo, itens, total, link=None, avisos=None, **extra):
        out = {"ferramenta": nome, "fonte": fonte, "site": {"id": ctx.site.id, "nome": ctx.site.nome},
               "periodo": periodo, "total": total}
        out.update(extra)
        out["itens"] = itens
        out["truncado"] = total > len(itens)
        # Como o backend: toda resposta de sucesso traz link_tela (null quando não há tela que reproduza).
        out["link_tela"] = link
        if avisos:
            out["avisos"] = avisos[:5]
        return out

    def _checa_id(self, tabela: dict, chave: Optional[int], site_id: int, rotulo: str):
        if chave is None:
            return None
        obj = tabela.get(chave)
        if obj is None or obj.site_id != site_id:
            raise ErroFerramenta("ENTIDADE_NAO_ENCONTRADA", f"{rotulo} {chave} não encontrado(a) neste site.")
        return obj

    # refs
    def _pessoa_ref(self, pid):
        if pid is None:
            return None
        p = self.m.pessoas[pid]
        return {"id": p.id, "nome": p.nome, "tipo_pessoa": p.tipo_pessoa}

    def _unidade_ref(self, uid):
        if uid is None:
            return None
        u = self.m.unidades[uid]
        return {"id": u.id, "nome": u.nome}

    def _local_ref(self, lid):
        if lid is None:
            return None
        l = self.m.locais[lid]
        return {"id": l.id, "nome": l.nome}

    def _disp_ref(self, did):
        d = self.m.dispositivos[did]
        return {"id": d.id, "nome": d.nome, "tipo": d.tipo}

    def _veiculo_ref(self, vid):
        if vid is None:
            return None
        v = self.m.veiculos[vid]
        return {"id": v.id, "descricao": v.descricao, "placa": v.placa, "tag_mascarada": v.tag_mascarada,
                "unidade": self._unidade_ref(v.unidade_id), "titular": self._pessoa_ref(v.titular_id)}

    def _veiculos_cadastrados(self, ctx, placas) -> list:
        """Resumo do cadastro ($defs/veiculo_cadastrado) das placas com exatamente um cadastro ATIVO no site, como
        veiculosCadastrados do backend (ParkingService.findVehiclesByPlates só conta status ACTIVE, o critério do
        REGISTERED das câmeras): cadastro INACTIVE ou BLOCKED nunca vira titular atual. Uma consulta só para todas
        as placas, sem TAG; [] sem permissão de ver placas do estacionamento (política de veiculo_por_placa)."""
        if self._recusa(ctx, "veiculo_por_placa"):
            return []
        out = []
        for placa in placas:
            vs = [v for v in self._placas_site.get(ctx.site.id, {}).get(placa, []) if v.status == "ACTIVE"]
            if len(vs) == 1:
                v = vs[0]
                out.append({"placa": v.placa, "descricao": v.descricao, "unidade": self._unidade_ref(v.unidade_id),
                            "titular": self._pessoa_ref(v.titular_id)})
        return out

    def _passagem(self, e: Evento) -> dict:
        return {
            "evento_id": e.id,
            "ocorrido_em": fmt(e.t),
            "concedido": e.decisao == "GRANTED",
            "decisao": e.decisao,
            "motivo": e.motivo,
            "motivo_descricao": MOTIVOS.get(e.motivo, e.motivo),
            "sentido": e.sentido,
            "tipo_sujeito": e.tipo_sujeito,
            "pessoa": self._pessoa_ref(e.pessoa_id),
            "veiculo": self._veiculo_ref(e.veiculo_id),
            "placa_lida": e.placa_lida,
            "credencial": {"tipo": e.cred_tipo, "valor_mascarado": e.cred_valor},
            "local": self._local_ref(e.local_id),
            "dispositivo": self._disp_ref(e.dispositivo_id),
            "unidade": self._unidade_ref(e.unidade_id),
            "origem": e.origem,
        }

    # ------------------------------------------------ passagens (filtro comum)
    @staticmethod
    def _link_passagens(args: dict, inicio: Optional[datetime], fim: Optional[datetime]) -> str:
        """linkHistorico sobre consultaDePassagens: janela inteira (sem cortar em agora), sempre acessos=1;
        `unidade` e `motivo` não têm filtro na tela e ficam fora."""
        inteiro = lambda k: args[k] if isinstance(args.get(k), int) and args[k] else None
        return L.link_historico(inicio=inicio, fim=fim, placa=args.get("placa"), pessoa_id=inteiro("pessoa_id"),
                                local_id=inteiro("local_id"), dispositivo_id=inteiro("dispositivo_id"),
                                concedido=args.get("concedido") if isinstance(args.get("concedido"), bool) else None,
                                tipo_sujeito=args.get("tipo_sujeito") or None)

    def _filtra_eventos(self, args: dict, ctx: "_Contexto", i: datetime, f: datetime) -> List[Evento]:
        sid = ctx.site.id
        self._checa_id(self.m.pessoas, args.get("pessoa_id"), sid, "Pessoa")
        self._checa_id(self.m.locais, args.get("local_id"), sid, "Local")
        self._checa_id(self.m.dispositivos, args.get("dispositivo_id"), sid, "Dispositivo")
        placa = normalizar_placa(args.get("placa"))
        unidade = tokens(args["unidade"], _STOP_UNIDADE) if args.get("unidade") else None
        f = min(f, ctx.agora)
        a, b = bisect_left(self._tempos, i), bisect_right(self._tempos, f)
        saida = []
        for e in self.m.eventos[a:b]:
            if e.site_id != sid or e.so_observacao:
                continue
            if "pessoa_id" in args and e.pessoa_id != args["pessoa_id"]:
                continue
            if placa and e.placa_lida != placa:
                continue
            if "local_id" in args and e.local_id != args["local_id"]:
                continue
            if "dispositivo_id" in args and e.dispositivo_id != args["dispositivo_id"]:
                continue
            if "concedido" in args:
                if args["concedido"] and e.decisao != "GRANTED":
                    continue
                if not args["concedido"] and e.decisao != "DENIED":
                    continue
            if "motivo" in args and e.motivo != args["motivo"]:
                continue
            if "tipo_sujeito" in args and e.tipo_sujeito != args["tipo_sujeito"]:
                continue
            if unidade is not None:
                if e.unidade_id is None:
                    continue
                if not casa_tokens(unidade, tokens(self.m.unidades[e.unidade_id].nome, _STOP_UNIDADE)):
                    continue
            saida.append(e)
        return saida

    @staticmethod
    def _resumo(evs: List[Evento]) -> dict:
        return {
            "concedidos": sum(1 for e in evs if e.decisao == "GRANTED"),
            "negados": sum(1 for e in evs if e.decisao == "DENIED"),
            "pessoas": sum(1 for e in evs if e.tipo_sujeito == "PERSON"),
            "veiculos": sum(1 for e in evs if e.tipo_sujeito == "VEHICLE"),
            "desconhecidos": sum(1 for e in evs if e.tipo_sujeito == "UNKNOWN"),
        }

    # ------------------------------------------------------------ ferramentas
    def _resolver_entidade(self, args, ctx):
        tipo, termo = args["tipo"], args["termo"].strip()
        m = self.m
        tt = tokens(termo, _STOP_UNIDADE if tipo == "unidade" else _STOP)
        cands = []  # (nome, item)

        def item(id_, nome, detalhe, situacao, site_id, cpf=None):
            it = {"tipo": tipo, "id": id_, "nome": nome, "detalhe": detalhe, "situacao": situacao}
            if tipo == "pessoa":
                it["cpf_mascarado"] = cpf
            it["site_id"] = site_id
            return it

        if tipo == "site":
            for s in m.sites.values():
                if s.id in ctx.usuario.sites and casa_tokens(tt, tokens(s.nome)):
                    cands.append((s.nome, item(s.id, s.nome, "Site com acesso do usuário", "ACTIVE", s.id)))
        else:
            sid = ctx.site.id
            if tipo == "pessoa":
                digitos = re.sub(r"\D", "", termo)
                for p in m.pessoas.values():
                    if p.site_id != sid:
                        continue
                    ok = casa_tokens(tt, tokens(p.nome))
                    if not ok and len(digitos) >= 3 and re.fullmatch(r"[\d.\-\s*]+", termo):
                        ok = digitos in re.sub(r"\D", "", p.cpf_mascarado or "")
                    if ok:
                        det = p.tipo_pessoa + (f" · {m.unidades[p.unidade_id].nome}" if p.unidade_id else "")
                        cands.append((p.nome, item(p.id, p.nome, det, p.situacao, sid, p.cpf_mascarado)))
            elif tipo == "veiculo":
                alvo = normalizar_placa(termo)
                for v in m.veiculos.values():
                    if v.site_id != sid:
                        continue
                    titular = m.pessoas[v.titular_id].nome if v.titular_id else None
                    ok = len(alvo) >= 2 and alvo in v.placa
                    ok = ok or casa_tokens(tt, tokens(v.descricao + " " + (titular or "")))
                    if ok:
                        det = " · ".join(x for x in [v.placa, titular,
                                                     m.unidades[v.unidade_id].nome if v.unidade_id else None] if x)
                        cands.append((v.placa, item(v.id, v.descricao, det, v.status, sid)))
            elif tipo == "unidade":
                for u in m.unidades.values():
                    if u.site_id == sid and casa_tokens(tt, tokens(u.nome, _STOP_UNIDADE)):
                        cands.append((u.nome, item(u.id, u.nome, None, "ACTIVE", sid)))
            elif tipo == "local":
                for l in m.locais.values():
                    if l.site_id == sid and casa_tokens(tt, tokens(l.nome)):
                        cands.append((l.nome, item(l.id, l.nome, ctx.site.nome, "ACTIVE", sid)))
            elif tipo == "dispositivo":
                for d in m.dispositivos.values():
                    if d.site_id == sid and casa_tokens(tt, tokens(d.nome + " " + m.locais[d.local_id].nome)):
                        cands.append((d.nome, item(d.id, d.nome, f"{m.locais[d.local_id].nome} · {d.tipo}", "ACTIVE", sid)))
            elif tipo == "beacon":
                cands += self._candidatos_beacon(tt, termo, ctx, item)
            elif tipo == "camera":
                for c in m.cameras.values():
                    if c.site_id == sid and casa_tokens(tt, tokens(c.nome)):
                        det = c.lpr or "Analíticos de vídeo"
                        if c.local_id:
                            det = f"{m.locais[c.local_id].nome} · {det}"
                        cands.append((c.nome, item(c.id, c.nome, det, "ACTIVE", sid)))
        exatos = [c for c in cands if normalizar(c[0]) == normalizar(termo)
                  or (tipo == "veiculo" and c[0] == normalizar_placa(termo))]
        if len(exatos) == 1:
            cands = exatos
        itens = [c[1] for c in cands[:10]]
        return self._envelope("resolver_entidade", "Cadastro", ctx, None, itens, len(cands),
                              termo=args["termo"], tipo=tipo, ambiguo=len(cands) > 1)

    def _buscar_passagens(self, args, ctx):
        i, f, per = self._periodo(args, ctx)
        evs = self._filtra_eventos(args, ctx, i, f)
        lim = args.get("limite", 20)
        itens = [self._passagem(e) for e in reversed(evs[-lim:])]
        link = self._link_passagens(args, i, f)
        return self._envelope("buscar_passagens", "Logs de acesso", ctx, per, itens, len(evs), link,
                              resumo=self._resumo(evs))

    def _contar_passagens(self, args, ctx):
        i, f, per = self._periodo(args, ctx)
        evs = self._filtra_eventos(args, ctx, i, f)
        grupo = args.get("agrupar_por")
        itens = []
        if grupo:
            grupos: Dict[str, dict] = {}
            for e in evs:
                if grupo == "dia":
                    chave, rot = e.t.strftime("%Y-%m-%d"), e.t.strftime("%d/%m")
                elif grupo == "local":
                    chave, rot = str(e.local_id), self.m.locais[e.local_id].nome
                elif grupo == "dispositivo":
                    chave, rot = str(e.dispositivo_id), self.m.dispositivos[e.dispositivo_id].nome
                else:
                    chave, rot = e.motivo, MOTIVOS.get(e.motivo, e.motivo)
                g = grupos.setdefault(chave, {"chave": chave, "rotulo": rot, "total": 0, "concedidos": 0, "negados": 0})
                g["total"] += 1
                g["concedidos"] += e.decisao == "GRANTED"
                g["negados"] += e.decisao == "DENIED"
            if grupo == "dia":
                itens = sorted(grupos.values(), key=lambda g: g["chave"])
            else:
                itens = sorted(grupos.values(), key=lambda g: (-g["total"], g["rotulo"]))
        total_itens = len(itens)
        out = self._envelope("contar_passagens", "Logs de acesso", ctx, per, itens[:LIMITE_MAXIMO], len(evs),
                             self._link_passagens(args, i, f),
                             resumo=self._resumo(evs), agrupado_por=grupo)
        out["truncado"] = total_itens > LIMITE_MAXIMO
        return out

    def _ultima_passagem(self, args, ctx):
        tem_p, tem_v = "pessoa_id" in args, "placa" in args
        if tem_p == tem_v:
            raise ErroFerramenta("PARAMETRO_INVALIDO", "Informe exatamente um entre pessoa_id e placa.")
        so_ok = args.get("apenas_concedidas", False)
        sid = ctx.site.id
        evs_ok = lambda e: (e.site_id == sid and e.t <= ctx.agora and not e.so_observacao
                            and (not so_ok or e.decisao == "GRANTED"))
        itens = []
        if tem_p:
            pessoa = self._checa_id(self.m.pessoas, args["pessoa_id"], sid, "Pessoa")
            ultimo = None
            for e in self.m.eventos:
                if e.pessoa_id == pessoa.id and evs_ok(e):
                    ultimo = e
            pres = [p for p in self.m.presencas if p.pessoa_id == pessoa.id and p.t <= ctx.agora
                    and self.m.locais[p.local_id].site_id == sid]
            pres = max(pres, key=lambda p: p.t) if pres else None
            if pres and (ultimo is None or pres.t >= ultimo.t):
                vivo = pres.ao_vivo and ctx.agora - pres.t <= timedelta(minutes=5)
                itens.append({
                    "pessoa": self._pessoa_ref(pessoa.id), "veiculo": None, "placa": None,
                    "status": "LIVE" if vivo else "LAST_SEEN", "origem": "RTLS", "visto_em": fmt(pres.t),
                    "desatualizado": ctx.agora - pres.t > timedelta(hours=24),
                    "local": self._local_ref(pres.local_id), "dispositivo": self._disp_ref(pres.dispositivo_id),
                    "sentido": None, "concedido": None, "motivo": None, "motivo_descricao": None, "evento_id": None,
                })
            elif ultimo:
                itens.append(self._item_ultima(ultimo, ctx, pessoa_id=pessoa.id))
            fonte = "Presença"
            # Como o backend: por pessoa só a posição RTLS tem tela (rtls §4.5), quando a política de
            # rastreamento passa; senão null.
            link = None
            if itens and itens[0]["origem"] == "RTLS" and self._permite(ctx, "rastreamento"):
                link = L.link_rastreamento(modo="ao_vivo", pessoa=pessoa.id)
        else:
            placa = normalizar_placa(args["placa"])
            ultimo = None
            for e in self.m.eventos:
                if e.placa_lida == placa and evs_ok(e):
                    ultimo = e
            if ultimo:
                itens.append(self._item_ultima(ultimo, ctx, placa=placa))
            fonte = "Logs de acesso"
            # Como o backend: do minuto da última passagem até agora (no máximo 92 dias, a janela da tela);
            # sem passagem, só a placa.
            ini_link = fim_link = None
            if ultimo:
                ini_link = ultimo.t.replace(second=0, microsecond=0)
                fim_link = min(ctx.agora, ini_link + timedelta(days=L.JANELA_MAXIMA_DIAS["historico"]))
            link = L.link_historico(inicio=ini_link, fim=fim_link, placa=placa, concedido=True if so_ok else None)
        return self._envelope("ultima_passagem", fonte, ctx, None, itens, len(itens), link)

    def _item_ultima(self, e: Evento, ctx, pessoa_id=None, placa=None):
        return {
            "pessoa": self._pessoa_ref(pessoa_id), "veiculo": self._veiculo_ref(e.veiculo_id), "placa": placa,
            "status": "LAST_SEEN", "origem": "ACCESS", "visto_em": fmt(e.t),
            "desatualizado": ctx.agora - e.t > timedelta(hours=24),
            "local": self._local_ref(e.local_id), "dispositivo": self._disp_ref(e.dispositivo_id),
            "sentido": e.sentido, "concedido": e.decisao == "GRANTED", "motivo": e.motivo,
            "motivo_descricao": MOTIVOS.get(e.motivo, e.motivo), "evento_id": e.id,
        }

    def _observacoes_lpr(self, args, ctx):
        i, f, per = self._periodo(args, ctx)
        sid = ctx.site.id
        self._checa_id(self.m.cameras, args.get("camera_id"), sid, "Câmera")
        placa = normalizar_placa(args.get("placa"))
        cadastradas = self._placas_site.get(sid, {})
        origem = args.get("origem")
        if origem == "HIKVISION_LPR" and any(k in args for k in ("camera_id", "velocidade_min_kmh",
                                                                 "velocidade_max_kmh", "apenas_cadastrados")):
            raise ErroFerramenta("PARAMETRO_INVALIDO", "Leitores de placa (HIKVISION_LPR) não têm câmera, "
                                 "velocidade nem cadastro: use só placa e período.")
        if origem == "HIKVISION_LPR" and f - i > timedelta(days=31):
            raise ErroFerramenta("PARAMETRO_INVALIDO",
                                 "Para listar leituras dos leitores de placa, consulte no máximo 31 dias.")
        aplicavel = (not origem and not args.get("apenas_cadastrados") and "camera_id" not in args
                     and "velocidade_min_kmh" not in args and "velocidade_max_kmh" not in args)
        incluir, avisos = (True, []) if origem == "HIKVISION_LPR" else self._leitores_hikvision(
            ctx, "observacoes_lpr", aplicavel, i, f)
        f_link = f  # janela inteira, antes de cortar em agora
        f = min(f, ctx.agora)
        leitores = self._leituras_hikvision(sid, i, f, placa) if incluir else []
        obs = []
        for o in ([] if origem == "HIKVISION_LPR" else self.m.observacoes):
            if o.site_id != sid or not (i <= o.t <= f):
                continue
            if placa and o.placa != placa:
                continue
            if "camera_id" in args and o.camera_id != args["camera_id"]:
                continue
            if "origem" in args and o.origem != args["origem"]:
                continue
            if "velocidade_min_kmh" in args and (o.velocidade is None or o.velocidade < args["velocidade_min_kmh"]):
                continue
            if "velocidade_max_kmh" in args and (o.velocidade is None or o.velocidade > args["velocidade_max_kmh"]):
                continue
            if args.get("apenas_cadastrados") and o.placa not in cadastradas:
                continue
            obs.append(o)
        if leitores:
            obs = sorted(obs + leitores, key=lambda o: o.t)
        link = L.link_observacoes_lpr(args, i, f_link, com_leitores=bool(leitores))
        lim = args.get("limite", 20)
        itens = []
        for o in reversed(obs[-lim:]):
            if o.origem == "HIKVISION_LPR":
                itens.append({"observacao_id": o.id, "origem": o.origem, "placa": o.placa, "observado_em": fmt(o.t),
                              "camera": None, "leitor": self._disp_ref(o.dispositivo_id), "sentido": o.sentido,
                              "velocidade_kmh": None, "cadastro": None, "status_triagem": None})
                continue
            cam = self.m.cameras[o.camera_id]
            itens.append({"observacao_id": o.id, "origem": o.origem, "placa": o.placa, "observado_em": fmt(o.t),
                          "camera": {"id": cam.id, "nome": cam.nome}, "sentido": o.sentido,
                          "velocidade_kmh": o.velocidade, "cadastro": o.cadastro, "status_triagem": o.triagem})
        if ("velocidade_min_kmh" in args or "velocidade_max_kmh" in args) and args.get("origem") not in (None, "HEIMDALL_RADAR"):
            avisos.append("Velocidade só existe em leituras de radar (HEIMDALL_RADAR).")
        out = self._envelope("observacoes_lpr", "Analytics LPR", ctx, per, itens, len(obs), link, avisos or None)
        # Placas distintas com cadastro REGISTERED, na ordem dos itens, no máximo 20 (uma consulta só).
        registradas = list(dict.fromkeys(i["placa"] for i in itens if i["cadastro"] == "REGISTERED"))[:20]
        veiculos = self._veiculos_cadastrados(ctx, registradas) if registradas else []
        if veiculos:
            out["veiculos"] = veiculos
        return out

    def _contar_observacoes_lpr(self, args, ctx):
        """Mesma semântica do backend real (CameraAnalyticsService.summarizeVehicleReadings)."""
        i, f, per = self._periodo(args, ctx)
        if f - i > timedelta(days=31):
            raise ErroFerramenta("PARAMETRO_INVALIDO", "Para contar leituras de placa, consulte no máximo 31 dias.")
        link = L.link_observacoes_lpr(args, i, f)
        sid = ctx.site.id
        self._checa_id(self.m.cameras, args.get("camera_id"), sid, "Câmera")
        placa = normalizar_placa(args.get("placa"))
        vmin, vmax = args.get("velocidade_min_kmh"), args.get("velocidade_max_kmh")
        if vmin is not None and vmax is not None and vmin > vmax:
            raise ErroFerramenta("PARAMETRO_INVALIDO", "A velocidade mínima não pode ser maior que a máxima.")
        ordenar = args.get("ordenar_por", "total")
        origem = args.get("origem")
        so_radar = vmin is not None or vmax is not None or ordenar == "velocidade_max"
        if so_radar and origem not in (None, "HEIMDALL_RADAR"):
            raise ErroFerramenta("PARAMETRO_INVALIDO", "Velocidade só existe nas leituras HEIMDALL_RADAR.")
        if so_radar:
            origem = "HEIMDALL_RADAR"
        if origem == "HIKVISION_LPR" and "camera_id" in args:
            raise ErroFerramenta("PARAMETRO_INVALIDO", "Leitores de placa (HIKVISION_LPR) não têm câmera.")
        incluir, avisos_leitores = (True, []) if origem == "HIKVISION_LPR" else self._leitores_hikvision(
            ctx, "contar_observacoes_lpr", not origem and not so_radar and "camera_id" not in args, i, f)
        f = min(f, ctx.agora)
        leitores = self._leituras_hikvision(sid, i, f, placa) if incluir else []
        if origem == "HIKVISION_LPR":
            link = L.HISTORICO
        elif leitores:
            link = L.VIDEO_EVENTOS
        obs = []
        for o in ([] if origem == "HIKVISION_LPR" else self.m.observacoes):
            if o.site_id != sid or not (i <= o.t <= f) or o.triagem == "FALSE_ALARM":
                continue
            if placa and o.placa != placa:
                continue
            if "camera_id" in args and o.camera_id != args["camera_id"]:
                continue
            if origem and o.origem != origem:
                continue
            if vmin is not None and (o.velocidade is None or o.velocidade < vmin):
                continue
            if vmax is not None and (o.velocidade is None or o.velocidade > vmax):
                continue
            obs.append(o)
        if leitores:
            obs = sorted(obs + leitores, key=lambda o: o.t)

        def metricas(lista):
            vel = [o.velocidade for o in lista if o.velocidade is not None]
            return {"total": len(lista), "placas_distintas": len({o.placa for o in lista}),
                    "velocidade_max_kmh": max(vel) if vel else None,
                    "velocidade_media_kmh": round(sum(vel) / len(vel)) if vel else None}

        agrupar = args.get("agrupar_por")
        itens, grupos_total = [], 0
        if agrupar:
            grupos: Dict[str, list] = {}
            rotulos: Dict[str, str] = {}
            for o in obs:
                if o.origem == "HIKVISION_LPR":
                    disp = self.m.dispositivos[o.dispositivo_id]
                    cam_k, cam_r, loc = f"leitor:{disp.id}", disp.nome, o.local_id
                else:
                    cam = self.m.cameras[o.camera_id]
                    cam_k, cam_r, loc = str(cam.id), cam.nome, cam.local_id
                if agrupar == "camera":
                    k, r = cam_k, cam_r
                elif agrupar == "local":
                    k = str(loc) if loc is not None else "sem_local"
                    r = self.m.locais[loc].nome if loc is not None else "Sem local identificado"
                elif agrupar == "placa":
                    k = r = o.placa
                elif agrupar == "dia":
                    k = o.t.strftime("%Y-%m-%d"); r = o.t.strftime("%d/%m")
                else:
                    k = o.t.strftime("%H"); r = k + "h"
                grupos.setdefault(k, []).append(o)
                rotulos[k] = r
            lista = [{"chave": k, "rotulo": rotulos[k], **metricas(v)} for k, v in grupos.items()]
            if ordenar == "velocidade_max":
                lista.sort(key=lambda g: (-(g["velocidade_max_kmh"] or -1), -g["total"], g["chave"]))
            else:
                lista.sort(key=lambda g: (-g["total"], -(g["velocidade_max_kmh"] or -1), g["chave"]))
            lim = args.get("limite", 10)
            grupos_total = len(lista)
            itens = lista[:lim]
            if agrupar in ("dia", "hora") and grupos_total <= lim and ordenar != "velocidade_max":
                itens.sort(key=lambda g: g["chave"])
        m = metricas(obs)
        vel = [o for o in obs if o.velocidade is not None]
        maior = None
        if vel:
            o = max(vel, key=lambda o: (o.velocidade, o.t))
            cam = self.m.cameras[o.camera_id]
            maior = {"placa": o.placa, "velocidade_kmh": o.velocidade, "camera": {"id": cam.id, "nome": cam.nome},
                     "local_nome": self.m.locais[cam.local_id].nome if cam.local_id is not None else None,
                     "observado_em": fmt(o.t)}
        resumo = {"total_leituras": m["total"], "placas_distintas": m["placas_distintas"], "com_velocidade": len(vel),
                  "velocidade_max_kmh": m["velocidade_max_kmh"], "velocidade_media_kmh": m["velocidade_media_kmh"]}
        avisos = list(avisos_leitores)
        if agrupar and grupos_total > len(itens):
            avisos.append(f"Há {grupos_total} grupos; listados os {len(itens)} primeiros.")
        avisos = avisos or None
        out = self._envelope("contar_observacoes_lpr", "Analytics LPR", ctx, per, itens, m["total"],
                             link, avisos,
                             resumo=resumo, maior_velocidade=maior, agrupado_por=agrupar,
                             ordenado_por=ordenar, grupos_total=grupos_total)
        out["truncado"] = bool(agrupar) and grupos_total > len(itens)
        return out

    def _veiculo_por_placa(self, args, ctx):
        sid = ctx.site.id
        placa = normalizar_placa(args["placa"])
        vs = self._placas_site.get(sid, {}).get(placa, [])
        situacao = "NOT_FOUND" if not vs else ("FOUND" if len(vs) == 1 else "AMBIGUOUS")
        itens = [{"veiculo": self._veiculo_ref(v.id), "status": v.status} for v in vs]
        alertas, per = [], None
        if args.get("incluir_alertas", True):
            i, f = ctx.agora - timedelta(hours=24), ctx.agora
            per = {"inicio": fmt(i), "fim": fmt(f), "fuso": FUSO_NOME, "padrao_aplicado": True}
            for e in self.m.eventos:
                if e.site_id == sid and e.placa_lida == placa and e.motivo.endswith("_BLACKLISTED") and i <= e.t <= f:
                    d = self.m.dispositivos[e.dispositivo_id]
                    cam = self.m.cameras[d.camera_lpr_id].nome if d.camera_lpr_id else None
                    alertas.append({"id": e.id, "origem": "HEIMDALL" if e.origem == "HEIMDALL" else "ALPHADIGI",
                                    "tipo": "LPR_BLACKLIST", "ocorrido_em": fmt(e.t), "camera_nome": cam,
                                    "local_nome": self.m.locais[e.local_id].nome})
            alertas.sort(key=lambda a: a["ocorrido_em"], reverse=True)
        return self._envelope("veiculo_por_placa", "Estacionamento", ctx, per, itens, len(itens),
                              L.link_veiculos(placa), placa=placa, situacao_cadastro=situacao,
                              lista_bloqueio=placa in self.m.lista_bloqueio.get(sid, []), alertas=alertas[:30])

    def _eventos_camera(self, args, ctx):
        sid = ctx.site.id
        self._checa_id(self.m.cameras, args.get("camera_id"), sid, "Câmera")
        modo = args.get("modo", "lista")
        avisos = []
        if modo == "resumo":
            dias = args.get("dias", 7)
            hoje = ctx.agora.date()
            ini_dia = hoje - timedelta(days=dias - 1)
            i = datetime(ini_dia.year, ini_dia.month, ini_dia.day, tzinfo=FUSO)
            per = {"inicio": fmt(i), "fim": fmt(ctx.agora), "fuso": FUSO_NOME, "padrao_aplicado": "dias" not in args}
            if any(k in args for k in ("tipo", "status_triagem", "inicio", "fim")):
                avisos.append("No modo resumo, tipo, status_triagem, inicio e fim são ignorados; use 'dias'.")
            por_dia = {(ini_dia + timedelta(days=k)).isoformat(): {} for k in range(dias)}
            tot = {}
            n = 0
            for x in self.m.eventos_camera:
                if x.site_id != sid or not (i <= x.t <= ctx.agora):
                    continue
                if "camera_id" in args and x.camera_id != args["camera_id"]:
                    continue
                dia = por_dia[x.t.date().isoformat()]
                dia[x.tipo] = dia.get(x.tipo, 0) + 1
                tot[x.tipo] = tot.get(x.tipo, 0) + 1
                n += 1
            itens = [{"dia": d, "total": sum(v.values()), "por_tipo": dict(sorted(v.items()))} for d, v in por_dia.items()]
            link = L.link_video_eventos(dias=dias, camera_id=args.get("camera_id"))
            return self._envelope("eventos_camera", "Analíticos de câmera", ctx, per, itens, n, link, avisos,
                                  modo="resumo", resumo={"janela_dias": dias, "por_tipo": dict(sorted(tot.items()))})
        i, f, per = self._periodo(args, ctx)
        link = L.link_video_eventos(inicio=i, fim=f, camera_id=args.get("camera_id"), tipo=args.get("tipo"),
                                    falso_alarme=args.get("status_triagem") == "FALSE_ALARM")
        if "dias" in args:
            avisos.append("'dias' só vale no modo resumo.")
        f = min(f, ctx.agora)
        evs = []
        for x in self.m.eventos_camera:
            if x.site_id != sid or not (i <= x.t <= f):
                continue
            if "camera_id" in args and x.camera_id != args["camera_id"]:
                continue
            if "tipo" in args and x.tipo != args["tipo"]:
                continue
            if "status_triagem" in args and x.triagem != args["status_triagem"]:
                continue
            evs.append(x)
        lim = args.get("limite", 20)
        itens = []
        for x in reversed(evs[-lim:]):
            cam = self.m.cameras[x.camera_id]
            itens.append({"evento_id": x.id, "ocorrido_em": fmt(x.t), "tipo": x.tipo,
                          "tipo_descricao": TIPOS_CAMERA_PT[x.tipo], "camera": {"id": cam.id, "nome": cam.nome},
                          "local": self._local_ref(cam.local_id), "status_triagem": x.triagem, "origem": x.origem,
                          "vinculado_a_ocorrencia": x.vinculado})
        return self._envelope("eventos_camera", "Analíticos de câmera", ctx, per, itens, len(evs),
                              link, avisos,
                              modo="lista", resumo=None)

    def _ocorrencias(self, args, ctx):
        sid = ctx.site.id
        modo = args.get("modo", "lista")
        todas = [o for o in self.m.ocorrencias.values() if o.site_id == sid and o.criada <= ctx.agora]
        if modo == "metricas":
            n = args.get("janela_dias", 30)
            i = ctx.agora - timedelta(days=n)
            per = {"inicio": fmt(i), "fim": fmt(ctx.agora), "fuso": FUSO_NOME, "padrao_aplicado": "janela_dias" not in args}
            criadas = [o for o in todas if o.criada >= i]
            fechadas = [o for o in todas if o.encerrada and i <= o.encerrada <= ctx.agora]
            tempos = [(o.encerrada - o.criada).total_seconds() / 60 for o in fechadas]
            por_status: Dict[str, int] = {}
            for o in criadas:
                por_status[o.status] = por_status.get(o.status, 0) + 1
            met = {"janela_dias": n, "abertas_agora": sum(1 for o in todas if o.status != "CLOSED"),
                   "abertas_na_janela": len(criadas), "fechadas_na_janela": len(fechadas),
                   "tempo_medio_resolucao_min": round(sum(tempos) / len(tempos), 1) if tempos else None,
                   "por_status": dict(sorted(por_status.items()))}
            avisos = ["status, minhas, inicio e fim são ignorados no modo metricas."] if any(
                k in args for k in ("status", "minhas", "inicio", "fim")) else None
            return self._envelope("ocorrencias", "Ocorrências", ctx, per, [], len(criadas), L.INCIDENTES, avisos,
                                  modo="metricas", metricas=met)
        per = None
        if "inicio" in args or "fim" in args:
            fim = parse_dt(args["fim"], "fim") if "fim" in args else ctx.agora
            ini = parse_dt(args["inicio"], "inicio") if "inicio" in args else fim - PERIODO_MAXIMO
            if ini > fim:
                raise ErroFerramenta("PARAMETRO_INVALIDO", "O início do período é posterior ao fim.")
            if fim - ini > PERIODO_MAXIMO:
                raise ErroFerramenta("PERIODO_MUITO_LONGO", "O período máximo de consulta é de 92 dias. Reduza o intervalo.")
            per = {"inicio": fmt(ini), "fim": fmt(fim), "fuso": FUSO_NOME, "padrao_aplicado": False}
            todas = [o for o in todas if ini <= o.criada <= fim]
        elif "status" not in args and not args.get("minhas"):
            # Contrato: lista sem período, sem status e sem minhas = últimas 24 horas.
            ini = ctx.agora - timedelta(hours=24)
            per = {"inicio": fmt(ini), "fim": fmt(ctx.agora), "fuso": FUSO_NOME, "padrao_aplicado": True}
            todas = [o for o in todas if ini <= o.criada <= ctx.agora]
        if "status" in args:
            todas = [o for o in todas if o.status == args["status"]]
        if args.get("minhas"):
            todas = [o for o in todas if ctx.usuario.id in o.participantes]
        todas.sort(key=lambda o: o.criada, reverse=True)
        lim = args.get("limite", 20)
        itens = []
        for o in todas[:lim]:
            itens.append({"id": o.id, "titulo": o.titulo[:500], "descricao_resumo": o.descricao[:500],
                          "categoria": o.categoria, "topico": o.topico, "status": o.status,
                          "criada_em": fmt(o.criada), "atualizada_em": fmt(o.atualizada),
                          "encerrada_em": fmt(o.encerrada),
                          "tempo_resolucao_min": int((o.encerrada - o.criada).total_seconds() // 60) if o.encerrada else None,
                          "solicitante": self._pessoa_ref(o.solicitante_id)})
        link = L.link_incidentes(status=args.get("status"), minhas=args.get("minhas") is True,
                                 incidente_unico=itens[0]["id"] if len(todas) == 1 and itens else None)
        return self._envelope("ocorrencias", "Ocorrências", ctx, per, itens, len(todas), link,
                              modo="lista", metricas=None)

    def _alarmes(self, args, ctx):
        sid = ctx.site.id
        modo = modo_alarmes(args)
        if modo == "procedimento":
            return self._alarmes_procedimento(args, ctx)
        todos = [a for a in self.m.alarmes if a.site_id == sid and a.primeira <= ctx.agora]
        if modo == "metricas":
            n = args.get("janela_dias", 30)
            i = ctx.agora - timedelta(days=n)
            per = {"inicio": fmt(i), "fim": fmt(ctx.agora), "fuso": FUSO_NOME, "padrao_aplicado": "janela_dias" not in args}
            jan = [a for a in todos if a.primeira >= i]
            acks = [(a.reconhecido - a.primeira).total_seconds() for a in jan if a.reconhecido]
            ress = [(a.resolvido - a.primeira).total_seconds() for a in jan if a.resolvido]

            def conta(attr):
                d: Dict[str, int] = {}
                for a in jan:
                    k = getattr(a, attr)
                    d[k] = d.get(k, 0) + 1
                return dict(sorted(d.items()))
            met = {
                "janela_dias": n, "total": len(jan), "ativos": sum(1 for a in todos if a.ativo),
                "escalados": sum(1 for a in jan if a.escalado),
                "mtta_segundos": round(sum(acks) / len(acks)) if acks else None,
                "mttr_segundos": round(sum(ress) / len(ress)) if ress else None,
                "violacoes_primeira_resposta": sum(1 for a in jan if (a.reconhecido or ctx.agora) > a.prazo_sla),
                "violacoes_resolucao": sum(1 for a in jan if (a.resolvido or ctx.agora) > a.prazo_resolucao
                                           and (a.resolvido or a.ativo)),
                "por_severidade": conta("severidade"), "por_origem": conta("origem"), "por_status": conta("status"),
            }
            avisos = ["status, severidade, origem, minha_fila, inicio e fim são ignorados no modo metricas."] if any(
                k in args for k in ("status", "severidade", "origem", "minha_fila", "inicio", "fim")) else None
            return self._envelope("alarmes", "Central de alarmes", ctx, per, [], len(jan), L.ALARMES, avisos,
                                  modo="metricas", metricas=met)
        i, f, per = self._periodo(args, ctx)
        sel = [a for a in todos if i <= a.ultima <= f]
        for k, attr in (("status", "status"), ("severidade", "severidade"), ("origem", "origem")):
            if k in args:
                sel = [a for a in sel if getattr(a, attr) == args[k]]
        if args.get("minha_fila"):
            sel = [a for a in sel if a.fila_usuario_id == ctx.usuario.id]
        sel.sort(key=lambda a: a.ultima, reverse=True)
        lim = args.get("limite", 20)
        itens = [{"id": a.id, "titulo": a.titulo[:500], "severidade": a.severidade, "prioridade": _prioridade(a.severidade),
                  "status": a.status, "ativo": a.ativo, "origem": a.origem, "tipo_evento": a.tipo_evento,
                  "ocorrencias": a.ocorrencias, "primeira_ocorrencia_em": fmt(a.primeira),
                  "ultima_ocorrencia_em": fmt(a.ultima), "reconhecido_em": fmt(a.reconhecido),
                  "resolvido_em": fmt(a.resolvido), "escalado": a.escalado, "prazo_sla_em": fmt(a.prazo_sla)}
                 for a in sel[:lim]]
        return self._envelope("alarmes", "Central de alarmes", ctx, per, itens, len(sel),
                              L.link_alarmes(minha_fila=args.get("minha_fila") is True,
                                             status=args.get("status"), severidade=args.get("severidade"),
                                             alarme_unico=itens[0]["id"] if len(sel) == 1 and len(itens) == 1
                                             else None),
                              modo="lista", metricas=None)

    def _resumo_turno(self, args, ctx):
        if args.get("modo") == "equipe":
            return self._resumo_turno_equipe(args, ctx)
        sid = ctx.site.id
        turno = next((t for t in self.m.turnos if t.site_id == sid and t.usuario_id == ctx.usuario.id
                      and t.status == "OPEN" and t.iniciado <= ctx.agora), None)
        if turno is not None:
            # Como resolverJanela do backend: só `fim` informado volta 12 h (não 24 h), mesmo com turno aberto.
            i, f, per = self._periodo(args, ctx, horas_padrao=12, inicio_padrao=turno.iniciado)
        else:
            i, f, per = self._periodo(args, ctx, horas_padrao=12)
        agora_local = ctx.agora.astimezone(FUSO)
        link = L.link_livro(inicio=i, fim=f, agora=ctx.agora, categoria=args.get("categoria"),
                            inicio_do_dia_local=agora_local.replace(hour=0, minute=0, second=0, microsecond=0))
        f = min(f, ctx.agora)
        ents = [x for x in self.m.livro if x.site_id == sid and i <= x.t <= f
                and ("categoria" not in args or x.categoria == args["categoria"])]
        ents.sort(key=lambda x: x.t, reverse=True)
        lim = args.get("limite", 30)
        fim_turno = (turno.previsto_fim or ctx.agora) if turno else None
        itens = [{"id": x.id, "ocorrido_em": fmt(x.t), "tipo": x.tipo, "categoria": x.categoria, "texto": x.texto[:500],
                  "autor_nome": x.autor,
                  "fora_do_turno": bool(turno and not (turno.iniciado <= x.t <= fim_turno))}
                 for x in ents[:lim]]
        pend = []
        if args.get("incluir_pendencias", True):
            for p in sorted(self.m.pendencias, key=lambda p: p.criada, reverse=True):
                if p.site_id == sid and p.criada <= ctx.agora:
                    pend.append({"id": p.id, "titulo": p.titulo, "origem": p.origem, "criada_em": fmt(p.criada),
                                 "herdada_de_outro_turno": p.herdada})
        tr = None
        if turno:
            tr = {"id": turno.id, "status": turno.status, "em_pausa": turno.em_pausa, "operador_nome": turno.operador_nome,
                  "iniciado_em": fmt(turno.iniciado), "previsto_fim_em": fmt(turno.previsto_fim),
                  "pendencias_no_inicio": turno.pendencias_no_inicio}
        return self._envelope("resumo_turno", "Livro do posto e Turnos", ctx, per, itens, len(ents), link,
                              modo="livro", turno=tr, pendencias=pend[:50])

    def _consultar_pessoas(self, args, ctx):
        sid = ctx.site.id
        tt = None
        if "termo" in args:
            termo = args["termo"].strip()
            # Só nome, como termoSoNome do backend: depois do trim, menos de 2 caracteres, sem letra, com '@'
            # ou com mais de 2 dígitos é recusado (nada de sondar CPF, e-mail ou matrícula).
            if (len(termo) < 2 or not re.search(r"[^\W\d_]", termo) or "@" in termo
                    or sum(ch.isdigit() for ch in termo) > 2):
                raise ErroFerramenta("PARAMETRO_INVALIDO",
                                     "O termo aceita só o nome da pessoa (sem CPF, e-mail, matrícula ou números).")
            tt = tokens(termo)
        tipos = None
        if "tipo_pessoa" in args:
            do_site = sorted({p.tipo_pessoa for p in self.m.pessoas.values() if p.site_id == sid})
            tipos = _casa_tipo_pessoa(args["tipo_pessoa"], do_site)
            if not tipos:
                raise ErroFerramenta("ENTIDADE_NAO_ENCONTRADA",
                                     f"Não há tipo de pessoa '{args['tipo_pessoa'].strip()}' neste site. "
                                     f"Tipos cadastrados: {', '.join(do_site)}.")
        self._checa_id(self.m.unidades, args.get("unidade_id"), sid, "Unidade")
        sel = []
        for p in self.m.pessoas.values():  # ordem de id, como person/list/page
            if p.site_id != sid:
                continue
            if tt is not None and not casa_tokens(tt, tokens(p.nome)):
                continue
            if tipos is not None and p.tipo_pessoa not in tipos:
                continue
            if "unidade_id" in args and p.unidade_id != args["unidade_id"]:
                continue
            if "situacao" in args and p.situacao != args["situacao"]:
                continue
            sel.append(p)
        lim = args.get("limite", 20)
        itens = [{"id": p.id, "nome": p.nome, "tipo_pessoa": p.tipo_pessoa,
                  "unidade": self.m.unidades[p.unidade_id].nome if p.unidade_id else None,
                  "situacao": p.situacao, "site_id": p.site_id} for p in sel[:lim]]
        # Como linkPessoas do backend: a tela só filtra `status` pela URL. Com termo (nome), tipo ou unidade o
        # total da tela não bateria com a resposta, então o link sai sem query. O termo nunca vai para a URL.
        link = L.link_pessoas(situacao=args.get("situacao"), por_termo=tt is not None, por_tipo=tipos is not None,
                              por_unidade="unidade_id" in args)
        return self._envelope("consultar_pessoas", "Cadastro", ctx, None, itens, len(sel), link)


def _casa_tipo_pessoa(texto: str, tipos_do_site: List[str]) -> List[str]:
    """Tipos do site que casam com o texto, como casaTipoDePessoa do backend: 1) igual sem acento/caixa;
    2) cobertura completa por prefixo nos dois sentidos (toda palavra falada casa com uma do tipo e toda
    palavra do tipo com uma falada: 'funcionários' -> só Funcionário, não Funcionário terceirizado);
    3) parcial, toda palavra falada casa com alguma do tipo ('terceirizados' -> Funcionário terceirizado)."""
    alvo = normalizar(texto).strip()
    exatos = [t for t in tipos_do_site if normalizar(t) == alvo]
    if exatos:
        return exatos
    tt = tokens(texto)
    if not tt:
        return []

    def casa(a: str, b: str) -> bool:
        return a.startswith(b) or b.startswith(a)

    parciais = [t for t in tipos_do_site if all(any(casa(x, a) for a in tokens(t)) for x in tt)]
    completos = [t for t in parciais if all(any(casa(x, a) for x in tt) for a in tokens(t))]
    return completos or parciais


def _prioridade(sev: str) -> int:
    return {"CRITICAL": 1, "HIGH": 2, "MEDIUM": 3, "LOW": 4}[sev]


_MSG_SEM_PERMISSAO = {
    "veiculo_por_placa": "Você não tem permissão para consultar o estacionamento (veículos e placas) neste site.",
    "observacoes_lpr": "Você não tem permissão para consultar leituras de placa (LPR) neste site.",
    "contar_observacoes_lpr": "Você não tem permissão para consultar leituras de placa (LPR) neste site.",
}
_MSG_MODULO = {
    "visitas_abertas": "O módulo de Visitantes não está habilitado neste site.",
}
_MSG_SEM_PERMISSAO.update(MSG_SEM_PERMISSAO_R4)
_MSG_MODULO.update(MSG_MODULO_R4)


class _Contexto:
    def __init__(self, mundo: Mundo, usuario: Usuario, agora: datetime):
        self.m = mundo
        self.usuario = usuario
        self.agora = agora
        self.site = None
        # Tela em que o operador está (rota/layout), usada por consultar_ajuda.
        self.tela: Optional[dict] = None


_BACKEND: Optional[Backend] = None


def backend_padrao() -> Backend:
    global _BACKEND
    if _BACKEND is None:
        _BACKEND = Backend()
    return _BACKEND


def executar(nome_ferramenta: str, argumentos: Union[dict, str, None], usuario: Union[str, dict, Usuario, None] = None,
             agora: Union[str, datetime, None] = None, validar_saida: bool = False,
             tela: Optional[dict] = None) -> dict:
    """Executa uma ferramenta no backend simulado e devolve o resultado (dict).

    - `argumentos`: dict ou string JSON, como veio do tool_call do modelo.
    - `usuario`: chave de `Mundo.usuarios` ('operador' ou 'porteiro_restrito'),
      um `Usuario` ou um dict com os campos de `Usuario`. Padrão: 'operador'.
    - `agora`: instante da consulta (padrão: o "agora" do mundo, 26/11/2026 15:40 -03:00).
    - `validar_saida`: confere o retorno contra shared/tool_results.schema.json.
    Erros de contrato, permissão ou parâmetro voltam no formato `{ferramenta, erro}`.
    """
    return backend_padrao().executar(nome_ferramenta, argumentos, usuario, agora, validar_saida, tela)
