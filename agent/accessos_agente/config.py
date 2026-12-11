"""Configuração do agente, lida só de variáveis de ambiente (deploy/.env, fora do Git).

Nomes de docs/PROTOCOLO_AGENTE.md §8. Nada de URL de produção, token, IP ou
hostname no código: sem ASSISTANT_BACKEND_URL o agente não conecta em nada, e o
vLLM padrão é o local (127.0.0.1).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from .voz import caminho_socket_fala_padrao, caminho_socket_padrao

RAIZ_REPO = Path(__file__).resolve().parents[2]


def _int(env: Mapping[str, str], chave: str, padrao: int, minimo: int = 1, maximo: Optional[int] = None) -> int:
    bruto = (env.get(chave) or "").strip()
    if not bruto:
        return padrao
    try:
        v = int(bruto)
    except ValueError:
        raise ValueError(f"{chave}={bruto!r} não é inteiro")
    if v < minimo or (maximo is not None and v > maximo):
        raise ValueError(f"{chave}={v} fora de [{minimo}, {maximo if maximo is not None else '∞'}]")
    return v


def _float(env: Mapping[str, str], chave: str, padrao: float, minimo: float = 0.0,
           maximo: Optional[float] = None) -> float:
    bruto = (env.get(chave) or "").strip()
    if not bruto:
        return padrao
    try:
        v = float(bruto)
    except ValueError:
        raise ValueError(f"{chave}={bruto!r} não é número")
    if v < minimo:
        raise ValueError(f"{chave}={v} abaixo do mínimo {minimo}")
    if maximo is not None and v > maximo:
        raise ValueError(f"{chave}={v} acima do máximo {maximo}")
    return v


_RE_BASE_WIKI = re.compile(r"https://[a-z0-9.-]{1,253}(:[0-9]{1,5})?")
_RE_DOMINIO = re.compile(r"[a-z0-9.-]{1,253}")


def base_wiki(valor: str) -> str:
    """Base da Wiki para `link_ajuda`: só https, sem caminho (a mesma regra do backend)."""
    v = (valor or "").strip().rstrip("/").lower()
    if not _RE_BASE_WIKI.fullmatch(v):
        raise ValueError(f"ASSISTANT_WIKI_BASE_URL={valor!r}: use https://host, sem caminho")
    return v


def dominio_apps(valor: str) -> str:
    v = (valor or "").strip().lower()
    if not _RE_DOMINIO.fullmatch(v) or "." not in v:
        raise ValueError(f"ASSISTANT_APPS_DOMINIO={valor!r} não é um domínio")
    return v


@dataclass(frozen=True)
class Config:
    # vLLM e modelo
    vllm_url: str = "http://127.0.0.1:8000/v1"
    vllm_chave: str = field(default="", repr=False)
    modelo: str = "accessos-lora-v2"
    shared_dir: Path = RAIZ_REPO / "shared"
    max_passos: int = 6              # requisições ao modelo por pedido (§3.7.3)
    max_tokens: int = 1024
    temperatura: float = 0.0
    timeout_conexao_s: float = 5.0   # abrir a conexão com o vLLM
    timeout_ocioso_s: float = 60.0   # máximo sem receber nenhum byte do streaming
    prazo_total_s: float = 90.0      # pedido inteiro; o backend manda prazo_em (90 s) e vale o menor
    timeout_ferramenta_s: float = 20.0  # espera do tool:result (o backend já corta em 15 s)
    max_turnos_historico: int = 6    # o backend já manda no máximo 3
    max_resposta_chars: int = 4000   # limite de assistant:resposta (§3.6)
    forcar_resposta_ultimo_passo: bool = False  # tool_choice="none" no último passo (fora do protocolo v1)
    # Backend (Socket.IO)
    backend_url: str = ""
    agente_token: str = field(default="", repr=False)
    tls_ca_file: str = ""
    concorrencia: int = 4            # max_concorrencia do hello (1..16)
    heartbeat_s: float = 10.0
    saude_modelo_s: float = 30.0
    # Ajuda (consultar_ajuda, PROTOCOLO_AGENTE.md §3.9): valem só quando o ack do hello não traz `ajuda`
    wiki_base_url: str = "https://wikia.acessos.cloud"
    apps_dominio: str = "acessos.cloud"
    # Voz, fase 1 (PROTOCOLO_AGENTE.md §11): "voz" no hello só com STT_HABILITADO=1 e o health do STT ok
    stt_habilitado: bool = False
    stt_socket: str = ""             # STT_SOCKET; padrão ASSISTANT_DATA_DIR/run/voz/stt.sock
    stt_timeout_s: float = 20.0      # fila + transcrição; o backend corta em 25 s
    stt_simultaneas: int = 1         # transcrições ao mesmo tempo (1..2)
    stt_fila: int = 2                # esperando além das simultâneas; fila cheia = STT_INDISPONIVEL
    stt_saude_s: float = 15.0        # intervalo do health do STT
    # Fala, fase 3 (PROTOCOLO_AGENTE.md §12): "fala" no hello só com FALA_HABILITADO=1 e o `saude` do
    # servidor principal ou do reserva respondendo aquecido
    fala_habilitado: bool = False
    fala_socket: str = ""            # FALA_SOCKET; padrão ASSISTANT_DATA_DIR/run/voz/fala.sock
    fala_socket_reserva: str = ""    # FALA_SOCKET_RESERVA; padrão ASSISTANT_DATA_DIR/run/voz/fala-reserva.sock
    fala_timeout_s: float = 40.0     # fala inteira no agente; o backend corta em 45 s
    fala_simultaneas: int = 1        # sínteses ao mesmo tempo no servidor principal (1..2)
    fala_fila: int = 2               # falas esperando além das simultâneas; fila cheia = TTS_OCUPADO
    fala_espera_s: float = 1.5       # espera da vaga do principal antes de ir ao reserva
    fala_saude_s: float = 15.0       # intervalo do `saude` dos dois servidores
    fala_max_chars: int = 450        # teto do texto falável (falavel())
    fala_lexico: str = ""            # FALA_LEXICO; vazio = fala_lexico.json do pacote
    fala_primeiro_audio_s: float = 3.0  # cabeçalho + 1º pcm de cada servidor (§12.7); fixo no protocolo

    @classmethod
    def do_ambiente(cls, env: Optional[Mapping[str, str]] = None) -> "Config":
        env = os.environ if env is None else env
        porta = (env.get("VLLM_HOST_PORT") or "8000").strip()
        url = (env.get("VLLM_BASE_URL") or f"http://127.0.0.1:{porta}/v1").rstrip("/")
        modelo = (env.get("VLLM_MODEL") or env.get("LORA_NAME") or cls.modelo).strip()
        shared = env.get("ASSISTANT_SHARED_DIR") or ""
        shared_dir = Path(shared) if shared else RAIZ_REPO / "shared"
        if not shared_dir.is_absolute():
            shared_dir = (RAIZ_REPO / "agent" / shared_dir).resolve()
        return cls(
            vllm_url=url,
            vllm_chave=(env.get("VLLM_API_KEY") or "").strip(),
            modelo=modelo,
            shared_dir=shared_dir,
            max_passos=_int(env, "ASSISTANT_MAX_PASSOS", cls.max_passos, 1, 12),
            max_tokens=_int(env, "ASSISTANT_MAX_TOKENS", cls.max_tokens, 16),
            temperatura=_float(env, "ASSISTANT_TEMPERATURA", cls.temperatura),
            timeout_conexao_s=_float(env, "ASSISTANT_VLLM_TIMEOUT_CONEXAO_S", cls.timeout_conexao_s, 0.1),
            timeout_ocioso_s=_float(env, "ASSISTANT_VLLM_TIMEOUT_OCIOSO_S", cls.timeout_ocioso_s, 0.1),
            prazo_total_s=_float(env, "ASSISTANT_PRAZO_PEDIDO_S", cls.prazo_total_s, 1.0),
            timeout_ferramenta_s=_float(env, "ASSISTANT_ESPERA_FERRAMENTA_S", cls.timeout_ferramenta_s, 0.1),
            backend_url=(env.get("ASSISTANT_BACKEND_URL") or "").strip().rstrip("/"),
            agente_token=(env.get("ASSISTANT_AGENT_TOKEN") or "").strip(),
            tls_ca_file=(env.get("ASSISTANT_TLS_CA_FILE") or "").strip(),
            concorrencia=_int(env, "ASSISTANT_MAX_CONCORRENCIA", cls.concorrencia, 1, 16),
            wiki_base_url=base_wiki(env.get("ASSISTANT_WIKI_BASE_URL") or cls.wiki_base_url),
            apps_dominio=dominio_apps(env.get("ASSISTANT_APPS_DOMINIO") or cls.apps_dominio),
            stt_habilitado=(env.get("STT_HABILITADO") or "0").strip() == "1",
            stt_socket=caminho_socket_padrao(env),
            stt_timeout_s=_float(env, "STT_TIMEOUT_S", cls.stt_timeout_s, 1.0),
            stt_simultaneas=_int(env, "STT_MAX_SIMULTANEAS", cls.stt_simultaneas, 1, 2),
            stt_fila=_int(env, "STT_FILA", cls.stt_fila, 0, 8),
            stt_saude_s=_float(env, "STT_SAUDE_S", cls.stt_saude_s, 0.1),
            fala_habilitado=(env.get("FALA_HABILITADO") or "0").strip() == "1",
            fala_socket=caminho_socket_fala_padrao(env, "principal"),
            fala_socket_reserva=caminho_socket_fala_padrao(env, "reserva"),
            fala_timeout_s=_float(env, "FALA_TIMEOUT_S", cls.fala_timeout_s, 1.0, 44.0),
            fala_simultaneas=_int(env, "FALA_SIMULTANEAS", cls.fala_simultaneas, 1, 2),
            fala_fila=_int(env, "FALA_FILA", cls.fala_fila, 0, 8),
            fala_espera_s=_float(env, "FALA_ESPERA_S", cls.fala_espera_s, 0.0, 5.0),
            fala_saude_s=_float(env, "FALA_SAUDE_S", cls.fala_saude_s, 0.1),
            fala_max_chars=_int(env, "FALA_MAX_CHARS", cls.fala_max_chars, 40, 4000),
            fala_lexico=(env.get("FALA_LEXICO") or "").strip(),
        )
