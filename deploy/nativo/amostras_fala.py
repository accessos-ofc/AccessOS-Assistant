#!/usr/bin/env python3
"""Amostras pt-BR para o teste de escuta da voz, fase 3 (docs/PLANO_VOZ_FASE3.md §7.1).

Roda NO SERVIDOR GPU, uma vez por venv de motor (deploy/nativo/instalar_fala.sh). As frases são
respostas FICTÍCIAS no formato do modelo; cada uma passa pelo falavel() do agente antes do motor,
como em produção. Mais duas frases "cruas" (c1, c2) vão direto ao motor, para ouvir quanto o
falavel ajuda. Nenhum dado de usuário entra aqui, e o script só imprime ids, tempos e códigos.

Subcomandos (V = $N_VENVS, F = /srv/dados/fala):
  frases                                  lista as frases (id e texto falado)
  checar                                  versões e assinaturas da API instalada (não carrega modelo)
  referencia --voz feminina|masculina     voz de referência 100% sintética (Qwen3-TTS VoiceDesign 1.7B),
             --modelo F/modelos/qwen3-tts-1.7b-voicedesign --saida F/referencia
  gerar --motor qwen   --modelo F/modelos/qwen3-tts-0.6b-base --ref REF.wav --ref-texto REF.txt --saida DIR
  gerar --motor kokoro [--modelo F/modelos/kokoro-82m] --vozes pf_dora,pm_alex,pm_santa --saida DIR
  gerar --motor pocket --idiomas portuguese,portuguese_24l --ref REF.wav --saida DIR
  gerar --motor piper  --modelo F/modelos/piper/pt_BR-faber-medium.onnx --modelo .../pt_BR-cadu-medium.onnx --saida DIR
  pagina --saida DIR [--semente N]        página cega DIR/cego/index.html + DIR/chave.json (só para quem conduz)

Exemplos:
  CUDA_VISIBLE_DEVICES=GPU-<uuid da GPU 1> taskset -c 20-23 V/venv-fala-qwen-design/bin/python -I \\
      deploy/nativo/amostras_fala.py referencia --voz feminina --modelo ... --saida F/referencia
  CUDA_VISIBLE_DEVICES=GPU-<uuid da GPU 1> taskset -c 20-23 V/venv-fala-qwen/bin/python -I \\
      deploy/nativo/amostras_fala.py gerar --motor qwen --modelo ... --ref F/referencia/sintetica-feminina.wav \\
      --ref-texto F/referencia/sintetica-feminina.txt --rotulo qwen-0.6b-feminina --saida F/amostras
  taskset -c 16-19 V/venv-fala-pocket/bin/python -I deploy/nativo/amostras_fala.py gerar --motor pocket \\
      --threads 4 --ref ... --saida F/amostras

Regras de GPU (as mesmas do gpu_guard.sh):
- motor de GPU (qwen, referencia; kokoro com --dispositivo cuda): CUDA_VISIBLE_DEVICES precisa ser UM UUID
  "GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"; vazio, ausente, índice ("1") ou lista: recusa. Também recusa
  GPU_PROIBIDA_UUID, a GPU de índice 0 e UUID que não existe no host (pelo nvidia-smi, que não cria contexto
  CUDA; sem nvidia-smi, recusa) e, se FALA_GPUS_PERMITIDAS estiver definida, o que não estiver nela. A VRAM
  fica limitada a --fracao-vram (padrão 0,30) da GPU.
- motor de CPU (pocket, piper; kokoro com --dispositivo cpu): o script esconde as GPUs
  (CUDA_VISIBLE_DEVICES="") antes de importar torch, como o instalar.sh.

Léxico: FALA_LEXICO aponta para uma cópia de agent/accessos_agente/voz/fala_lexico.json ajustada ao motor
(ex.: "LPR" como "leitura de placas"); sem ela vale o léxico padrão.

Privacidade: o texto da referência nunca é impresso; exceções saem só com o tipo (use --depurar para
o traceback, que pode conter argumentos). Os arquivos de referência são gravados com modo 0600.
"""

from __future__ import annotations

import argparse
import html
import inspect
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional

AQUI = Path(__file__).resolve().parent
REPO = AQUI.parents[1]
sys.path.insert(0, str(REPO / "agent"))

from accessos_agente.voz.falavel import falavel  # noqa: E402  (só biblioteca padrão)

FORMATO_UUID_GPU = re.compile(r"^GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
MOTORES_GPU = {"qwen", "referencia"}

# Respostas fictícias no formato que o modelo escreve (fonte, período, lista, Wiki, documento, link).
RESPOSTAS = [
    ("01", "Hoje, até agora, foram registrados 1.250 acessos.\n"
           "Fonte: Logs de acesso, hoje (11/12), de 00:00 a 15:40."),
    ("02", "A placa BRA2E19 passou na Portaria Social às 14:32 (liberada).\n"
           "Fonte: Logs de acesso, hoje (11/12), de 00:00 a 15:40."),
    ("03", "Encontrei 5 entregas pendentes:\n"
           "- Bloco B - 101 — desde 09/12 às 10:15\n"
           "- Bloco C - 1203 — desde 10/12 às 08:40\n"
           "- Torre A - 504 — desde 10/12 às 17:05\n"
           "- Bloco D - 302 — desde 11/12 às 09:20\n"
           "- Torre B - 1101 — desde 11/12 às 11:45\n"
           "Fonte: Entregas (situação atual)."),
    ("04", "A Mariana Costa entrou às 08:15 e saiu às 12:00.\n"
           "Fonte: Logs de acesso, hoje (11/12), de 00:00 a 15:40."),
    ("05", "O salão de festas está reservado para 11/12, das 19:00 às 23:00.\n"
           "Fonte: Eventos e Áreas comuns."),
    ("06", "Não encontrei nenhuma ocorrência aberta hoje. Quer que eu procure em outro período?\n"
           "Fonte: Ocorrências, hoje (11/12), de 00:00 a 15:40."),
    ("07", "Fica em **Portaria → Visitantes**. Toque em **Novo** e preencha o nome.\n"
           "O passo a passo está no artigo “Cadastro de visitantes” da Wiki.\n"
           "Fonte: Wiki do AccessOS (Visitantes)."),
    ("08", "Atenção: a Câmera Garagem 2 está sem sinal desde as 03:40.\n"
           "Fonte: Dispositivos, às 15:40."),
    ("09", "A média de ocupação do estacionamento foi de 82,5%.\n"
           "Fonte: Estacionamento (situação atual)."),
    ("10", "Encontrei 2 pessoas com esse nome. Qual delas?\n"
           "- João Pereira — Morador · Bloco A - 101\n"
           "- João Pereira Lima — Morador · Torre 2 - 1503\n"
           "Fonte: Cadastro."),
    ("11", "O radar mediu 72 km/h na Avenida Interna às 22:10; o limite é 30 km/h.\n"
           "Fonte: Analytics LPR, hoje (11/12), de 00:00 a 23:00."),
    ("12", "Ana Ribeiro (CPF ***.456.789-**) tem convite ativo até 12/12 às 18:00. "
           "Mais detalhes em https://wiki.exemplo.invalid/convites.\n"
           "Fonte: Visitantes (convites válidos agora)."),
]
# Cruas: vão ao motor sem o falavel (mostram como o motor lida sozinho com dígitos e placas).
CRUAS = [
    ("c1", "Às 14:32 a placa ABC1D23 foi negada no Portão 2."),
    ("c2", "Total de 1.250 acessos em 11/12, 3 negados."),
]
AQUECIMENTO = ["Aquecendo o motor de voz.", "Olá! Tudo pronto para começar."]

# Roteiro da voz de referência (docs/PLANO_VOZ_FASE3.md §5): cobre números e sons nasais.
REF_TEXTO = ("Olá! Eu sou a assistente do AccessOS. Hoje, às catorze e trinta, registramos doze acessos na "
             "portaria social, duas entregas no bloco B e nenhuma ocorrência. Quer que eu mostre os detalhes "
             "na tela?")
REF_TEXTO_MASC = REF_TEXTO.replace("Eu sou a assistente", "Eu sou o assistente")
DESCRICOES = {
    "feminina": ("A warm, friendly Brazilian Portuguese female voice in her early thirties, native accent from "
                 "São Paulo, clear diction, calm and professional, medium pace, like a helpful front-desk "
                 "assistant. Natural conversational intonation, no European Portuguese or Spanish accent."),
    "masculina": ("A calm, friendly Brazilian Portuguese male voice in his mid thirties, native accent from "
                  "São Paulo, clear diction, steady and professional, medium pace, like a helpful security "
                  "desk assistant. Natural conversational intonation, no European Portuguese or Spanish accent."),
}


class Recusa(Exception):
    """Pré-condição não atendida (GPU, arquivo, API). A mensagem nunca traz texto de resposta nem áudio."""


# ---------------------------------------------------------------------------
# Ambiente, GPU e silêncio das bibliotecas
# ---------------------------------------------------------------------------
def preparar_ambiente() -> None:
    for chave, valor in (("HF_HUB_OFFLINE", "1"), ("TRANSFORMERS_OFFLINE", "1"), ("TQDM_DISABLE", "1"),
                         ("HF_HUB_DISABLE_TELEMETRY", "1"), ("HF_HUB_DISABLE_PROGRESS_BARS", "1"),
                         ("TOKENIZERS_PARALLELISM", "false")):
        os.environ.setdefault(chave, valor)
    import logging
    logging.basicConfig(level=logging.ERROR)
    for nome in ("transformers", "huggingface_hub", "faster_qwen3_tts", "qwen_tts", "kokoro", "misaki",
                 "pocket_tts", "piper", "phonemizer", "torch", "urllib3"):
        logging.getLogger(nome).setLevel(logging.ERROR)


_OUTROS_SELETORES_GPU = ("NVIDIA_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES", "GPU_DEVICE_ORDINAL")


def gpus_do_host() -> dict[str, str]:
    """{uuid em minúsculas: índice} pelo nvidia-smi (NVML: não cria contexto CUDA). Falha = recusa."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise Recusa(f"nvidia-smi indisponível ({type(e).__name__}); sem a lista de GPUs não é seguro usar GPU.")
    if r.returncode != 0:
        raise Recusa("nvidia-smi --query-gpu falhou; sem a lista de GPUs não é seguro usar GPU.")
    gpus = {}
    for linha in r.stdout.splitlines():
        partes = [p.strip() for p in linha.split(",")]
        if len(partes) == 2 and partes[0].isdigit() and FORMATO_UUID_GPU.match(partes[1]):
            gpus[partes[1].lower()] = partes[0]
    if "0" not in gpus.values():
        raise Recusa("nvidia-smi não mostrou a GPU de índice 0; não é seguro usar GPU.")
    return gpus


def preparar_dispositivo(gpu: bool) -> Optional[str]:
    """Aplica as regras de GPU ANTES de importar torch. Devolve o UUID (GPU) ou None (CPU)."""
    for chave in _OUTROS_SELETORES_GPU:  # outros runtimes escolhem GPU por estas: nunca herdadas
        os.environ.pop(chave, None)
    if not gpu:
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
        return None
    valor = os.environ.get("CUDA_VISIBLE_DEVICES")
    if valor is None or not valor.strip():
        raise Recusa("CUDA_VISIBLE_DEVICES ausente ou vazio: um motor de GPU exige o UUID da GPU permitida "
                     "(nvidia-smi -L), nunca vazio.")
    valor = valor.strip()
    if not FORMATO_UUID_GPU.match(valor):
        raise Recusa("CUDA_VISIBLE_DEVICES precisa ser UM UUID 'GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx' "
                     "(nem índice, nem lista).")
    proibida = (os.environ.get("GPU_PROIBIDA_UUID") or "").strip()
    if proibida and proibida.lower() == valor.lower():
        raise Recusa("CUDA_VISIBLE_DEVICES é a GPU_PROIBIDA_UUID. Abortado.")
    permitidas = [p.strip().lower() for p in (os.environ.get("FALA_GPUS_PERMITIDAS") or "").split(",") if p.strip()]
    if permitidas and valor.lower() not in permitidas:
        raise Recusa("CUDA_VISIBLE_DEVICES fora de FALA_GPUS_PERMITIDAS.")
    # Como o gpu_guard.sh: a GPU de índice 0 (FindFace) é recusada mesmo sem GPU_PROIBIDA_UUID no ambiente, e o
    # UUID precisa existir neste host.
    indice = gpus_do_host().get(valor.lower())
    if indice is None:
        raise Recusa("o UUID de CUDA_VISIBLE_DEVICES não existe neste host (nvidia-smi -L).")
    if indice == "0":
        raise Recusa("CUDA_VISIBLE_DEVICES é a GPU de índice 0. Abortado.")
    os.environ["CUDA_VISIBLE_DEVICES"] = valor  # sem espaços em volta: é exatamente o que foi conferido
    os.environ["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    return valor


def limitar_vram(fracao: float) -> None:
    import torch
    if not torch.cuda.is_available():
        raise Recusa("torch não vê a GPU de CUDA_VISIBLE_DEVICES (driver, wheel CPU ou UUID errado).")
    if torch.cuda.device_count() != 1:
        raise Recusa(f"torch vê {torch.cuda.device_count()} GPUs; o esperado é exatamente 1.")
    if not 0.05 <= fracao <= 0.9:
        raise Recusa("--fracao-vram fora de 0,05..0,9.")
    torch.cuda.set_per_process_memory_fraction(fracao, 0)


def fixar_threads(n: Optional[int]) -> None:
    if not n:
        return
    for chave in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ[chave] = str(n)
    try:
        import torch
        torch.set_num_threads(n)
    except ImportError:
        pass


# ---------------------------------------------------------------------------
# Áudio
# ---------------------------------------------------------------------------
def para_pcm16(audio) -> bytes:
    """float [-1, 1] ou int16 (lista, numpy, tensor torch ou bytes) -> PCM s16le mono."""
    if isinstance(audio, (bytes, bytearray, memoryview)):
        return bytes(audio)
    if hasattr(audio, "detach"):
        audio = audio.detach().to("cpu").float().numpy()
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - todo venv de motor tem numpy
        import array
        amostras = [max(-1.0, min(1.0, float(x))) for x in audio]
        return array.array("h", (int(x * 32767) for x in amostras)).tobytes()
    a = np.asarray(audio)
    if a.dtype == np.int16:
        return a.reshape(-1).astype("<i2").tobytes()
    a = a.astype("float32").reshape(-1)
    return (np.clip(a, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def _parece_audio(x) -> bool:
    return hasattr(x, "shape") or isinstance(x, (list, bytes, bytearray)) or hasattr(x, "detach")


def audio_e_taxa(item, padrao: Optional[int]) -> tuple:
    """Extrai (áudio, taxa) de tupla, dict, objeto com .audio/.sample_rate ou array solto."""
    if isinstance(item, dict):
        audio = next((item[k] for k in ("audio", "wav", "waveform", "pcm") if k in item), None)
        taxa = next((item[k] for k in ("sample_rate", "sr", "taxa") if k in item), padrao)
        return audio, int(taxa) if taxa else padrao
    if hasattr(item, "audio") and not hasattr(item, "shape"):
        return item.audio, int(getattr(item, "sample_rate", None) or padrao or 0) or padrao
    if isinstance(item, (tuple, list)) and item and not isinstance(item[0], (int, float)):
        audio = next((x for x in item if _parece_audio(x)), None)
        taxa = next((x for x in item if isinstance(x, int) and 8000 <= x <= 96000), padrao)
        if isinstance(audio, (list, tuple)) and audio and _parece_audio(audio[0]):
            audio = audio[0]  # lista de waveforms (lote de 1)
        return audio, taxa
    return item, padrao


def salvar_wav(caminho: Path, pcm16: bytes, taxa: int, modo: int = 0o644) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(taxa))
        w.writeframes(pcm16)
    os.chmod(tmp, modo)
    os.replace(tmp, caminho)


# ---------------------------------------------------------------------------
# Introspecção (as APIs mudam entre versões; confira com `checar`)
# ---------------------------------------------------------------------------
def kwargs_aceitos(fn: Callable, **kw) -> dict:
    """Filtra kw pelos parâmetros de fn (todos, se fn aceita **kwargs). Avisa só os NOMES descartados."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return kw
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        return kw
    aceitos = {k: v for k, v in kw.items() if k in sig.parameters}
    fora = sorted(set(kw) - set(aceitos))
    if fora:
        print(f"[aviso] {getattr(fn, '__qualname__', fn)} não aceita: {', '.join(fora)}")
    return aceitos


def versao(pacote: str) -> str:
    try:
        from importlib.metadata import version
        return version(pacote)
    except Exception:  # noqa: BLE001 - só informativo
        return "-"


def _assinatura(obj, nome: str) -> str:
    alvo = getattr(obj, nome, None)
    if alvo is None:
        return f"  {nome}: (não existe)"
    try:
        return f"  {nome}{inspect.signature(alvo)}"
    except (TypeError, ValueError):
        return f"  {nome}: (sem assinatura)"


def checar() -> None:
    """Imprime versões e assinaturas da API instalada neste venv, sem carregar modelo nem tocar na GPU."""
    preparar_dispositivo(False)  # só importa as bibliotecas: nenhuma GPU visível
    print(f"python {sys.version.split()[0]} | numpy {versao('numpy')} | torch {versao('torch')}")
    try:
        import torch
        print(f"torch.version.cuda={torch.version.cuda}")
    except ImportError:
        print("torch: não instalado")
    alvos = {
        "faster_qwen3_tts": ("faster-qwen3-tts", "FasterQwen3TTS",
                             ["from_pretrained", "generate_voice_clone_streaming", "generate_voice_clone",
                              "generate_voice_design", "generate_voice_design_streaming"]),
        "qwen_tts": ("qwen-tts", "Qwen3TTSModel", ["from_pretrained", "generate_voice_design", "generate_voice_clone"]),
        "kokoro": ("kokoro", "KPipeline", ["__init__", "__call__", "load_voice"]),
        "pocket_tts": ("pocket-tts", "TTSModel", ["load_model", "get_state_for_audio_prompt", "generate_audio",
                                                 "generate_audio_stream"]),
        "piper": ("piper-tts", "PiperVoice", ["load", "synthesize", "synthesize_wav", "synthesize_stream_raw"]),
    }
    for modulo, (pacote, classe, metodos) in alvos.items():
        try:
            mod = __import__(modulo)
        except ImportError:
            continue
        except Exception as e:  # noqa: BLE001 - import pode falhar por dependência nativa
            print(f"{modulo}: import falhou ({type(e).__name__})")
            continue
        print(f"{modulo} {versao(pacote)}: {[n for n in dir(mod) if not n.startswith('_')]}")
        cls = getattr(mod, classe, None)
        if cls is None:
            print(f"  {classe}: (não existe)")
            continue
        print(f" {classe}:")
        for m in metodos:
            print(_assinatura(cls, m))
        if modulo == "kokoro":
            print(_assinatura(mod, "KModel"))


# ---------------------------------------------------------------------------
# Adaptadores (um por motor; cada um importa só a sua biblioteca)
# ---------------------------------------------------------------------------
class Motor:
    """Interface comum: rotulo, gerar(texto) -> iterador de (pcm16, taxa_hz)."""

    def __init__(self, rotulo: str, gerar: Callable[[str], Iterator[tuple[bytes, int]]], dispositivo: str):
        self.rotulo = rotulo
        self.gerar = gerar
        self.dispositivo = dispositivo


def _exigir_arquivo(caminho: Optional[str], opcao: str) -> Path:
    if not caminho:
        raise Recusa(f"falta {opcao}.")
    p = Path(caminho)
    if not p.exists():
        raise Recusa(f"{opcao}: caminho não existe.")
    return p


def _ref(a) -> tuple[str, str]:
    ref = _exigir_arquivo(a.ref, "--ref (WAV de referência)")
    txt = _exigir_arquivo(a.ref_texto, "--ref-texto (transcrição exata da referência)")
    return str(ref), txt.read_text(encoding="utf-8").strip()


def motor_qwen(a) -> list[Motor]:
    """Qwen3-TTS 0.6B Base via faster-qwen3-tts, clonando a voz de --ref (streaming)."""
    modelo = _exigir_arquivo(a.modelo[0] if a.modelo else None, "--modelo (pasta do Qwen3-TTS 0.6B Base)")
    ref, ref_txt = _ref(a)
    limitar_vram(a.fracao_vram)
    from faster_qwen3_tts import FasterQwen3TTS
    m = FasterQwen3TTS.from_pretrained(str(modelo), **kwargs_aceitos(FasterQwen3TTS.from_pretrained, device="cuda"))
    stream = getattr(m, "generate_voice_clone_streaming", None)
    inteiro = getattr(m, "generate_voice_clone", None)
    if stream is None and inteiro is None:
        raise Recusa("faster_qwen3_tts sem generate_voice_clone[_streaming]; rode `checar`.")
    taxa_padrao = int(getattr(m, "sample_rate", 24000) or 24000)

    def gerar(texto: str) -> Iterator[tuple[bytes, int]]:
        kw = dict(text=texto, language="Portuguese", ref_audio=ref, ref_text=ref_txt, chunk_size=a.chunk)
        if stream is not None:
            for item in stream(**kwargs_aceitos(stream, **kw)):
                audio, taxa = audio_e_taxa(item, taxa_padrao)
                if audio is not None:
                    yield para_pcm16(audio), int(taxa)
        else:
            audio, taxa = audio_e_taxa(inteiro(**kwargs_aceitos(inteiro, **kw)), taxa_padrao)
            yield para_pcm16(audio), int(taxa)

    return [Motor(a.rotulo or "qwen-0.6b", gerar, "cuda")]


def motor_kokoro(a) -> list[Motor]:
    """Kokoro-82M, vozes pt-BR (lang_code 'p'); fonemas por espeak-ng (espeakng-loader, sem apt)."""
    import torch
    from kokoro import KModel, KPipeline
    dev = "cuda" if a.dispositivo == "cuda" else "cpu"
    if dev == "cuda":
        limitar_vram(a.fracao_vram)
    kw_modelo = dict(repo_id=a.repo_kokoro)
    pasta = Path(a.modelo[0]) if a.modelo else None
    if pasta:
        pesos = sorted(pasta.glob("*.pth"))
        if not (pasta / "config.json").exists() or not pesos:
            raise Recusa("--modelo do Kokoro precisa de config.json e um .pth.")
        kw_modelo.update(config=str(pasta / "config.json"), model=str(pesos[0]))
    modelo = KModel(**kwargs_aceitos(KModel.__init__, **kw_modelo)).to(dev).eval()
    pipe = KPipeline(**kwargs_aceitos(KPipeline.__init__, lang_code="p", repo_id=a.repo_kokoro, model=modelo,
                                      device=dev))
    motores = []
    for voz in [v.strip() for v in a.vozes.split(",") if v.strip()]:
        arq = (pasta / "voices" / f"{voz}.pt") if pasta else None
        ref_voz = str(arq) if arq and arq.exists() else voz

        def gerar(texto: str, ref_voz=ref_voz) -> Iterator[tuple[bytes, int]]:
            with torch.inference_mode():
                for r in pipe(texto, voice=ref_voz, speed=a.velocidade):
                    audio = getattr(r, "audio", None)
                    if audio is None and isinstance(r, (tuple, list)) and len(r) >= 3:
                        audio = r[2]
                    if audio is not None:
                        yield para_pcm16(audio), 24000

        motores.append(Motor(f"kokoro-{voz}", gerar, dev))
    return motores


def motor_pocket(a) -> list[Motor]:
    """Kyutai Pocket TTS em CPU, com a voz de --ref (nunca o preset 'rafael', licença não documentada)."""
    ref = str(_exigir_arquivo(a.ref, "--ref (WAV de referência)"))
    from pocket_tts import TTSModel
    motores = []
    for idioma in [i.strip() for i in a.idiomas.split(",") if i.strip()]:
        kw = kwargs_aceitos(TTSModel.load_model, language=idioma)
        if "language" not in kw:
            raise Recusa("TTSModel.load_model não aceita 'language' nesta versão; rode `checar` e ajuste o adaptador.")
        m = TTSModel.load_model(**kw)
        voz = m.get_state_for_audio_prompt(ref)
        taxa = int(getattr(m, "sample_rate", 24000))
        stream = getattr(m, "generate_audio_stream", None)

        def gerar(texto: str, m=m, voz=voz, taxa=taxa, stream=stream) -> Iterator[tuple[bytes, int]]:
            if stream is not None:
                for pedaco in stream(voz, texto):
                    yield para_pcm16(pedaco), taxa
            else:
                yield para_pcm16(m.generate_audio(voz, texto)), taxa

        motores.append(Motor(f"pocket-{idioma}", gerar, "cpu"))
    return motores


def motor_piper(a) -> list[Motor]:
    """Piper pt_BR (faber, cadu): só linha de base de CPU no teste (GPL-3, processo separado)."""
    if not a.modelo:
        raise Recusa("falta --modelo (um .onnx do Piper por voz; repita a opção).")
    from piper import PiperVoice
    motores = []
    for caminho in a.modelo:
        onnx = _exigir_arquivo(caminho, "--modelo (.onnx do Piper)")
        v = PiperVoice.load(str(onnx))
        taxa_cfg = int(getattr(getattr(v, "config", None), "sample_rate", 22050) or 22050)
        nome = re.sub(r"^pt_BR-|-(?:x_low|low|medium|high)$", "", onnx.stem)

        def gerar(texto: str, v=v, taxa_cfg=taxa_cfg) -> Iterator[tuple[bytes, int]]:
            raw = getattr(v, "synthesize_stream_raw", None)
            if raw is not None:  # API antiga (1.2): bytes int16 por frase
                for pedaco in raw(texto):
                    yield bytes(pedaco), taxa_cfg
                return
            for pedaco in v.synthesize(texto):  # API nova: AudioChunk por frase
                dados = getattr(pedaco, "audio_int16_bytes", None)
                if dados is None:
                    dados = para_pcm16(getattr(pedaco, "audio_float_array"))
                yield dados, int(getattr(pedaco, "sample_rate", taxa_cfg))

        motores.append(Motor(f"piper-{nome}", gerar, "cpu"))
    return motores


MOTORES = {"qwen": motor_qwen, "kokoro": motor_kokoro, "pocket": motor_pocket, "piper": motor_piper}


# ---------------------------------------------------------------------------
# Frases, geração e métricas
# ---------------------------------------------------------------------------
def frases() -> list[tuple[str, list[str], bool]]:
    """(id, segmentos, passou_pelo_falavel). As cruas vão inteiras, num segmento só."""
    saida = [(fid, falavel(texto), True) for fid, texto in RESPOSTAS]
    saida += [(fid, [texto], False) for fid, texto in CRUAS]
    for fid, segs, _ in saida:
        if not segs:
            raise Recusa(f"frase {fid} ficou vazia no falavel.")
    return saida


def _percentil(valores: list[float], p: float) -> float:
    v = sorted(valores)
    if not v:
        return 0.0
    k = (len(v) - 1) * p
    i = int(k)
    return v[i] if i + 1 >= len(v) else v[i] + (v[i + 1] - v[i]) * (k - i)


def sintetizar(motor: Motor, segmentos: Iterable[str]) -> tuple[bytes, int, float, float]:
    """Gera todos os segmentos; devolve (pcm, taxa, ttfa_s, total_s). TTFA = primeiro áudio não vazio."""
    t0 = time.perf_counter()
    ttfa = None
    partes: list[bytes] = []
    taxa = None
    for seg in segmentos:
        for pcm, t in motor.gerar(seg):
            if not pcm:
                continue
            if taxa is None:
                taxa = t
            elif t != taxa:
                raise Recusa(f"{motor.rotulo}: taxa mudou no meio da fala ({taxa} -> {t}).")
            if ttfa is None:
                ttfa = time.perf_counter() - t0
            partes.append(pcm if len(pcm) % 2 == 0 else pcm[:-1])
    total = time.perf_counter() - t0
    if taxa is None:
        raise Recusa(f"{motor.rotulo}: o motor não devolveu áudio.")
    return b"".join(partes), int(taxa), float(ttfa or total), total


def gerar_amostras(a) -> None:
    gpu = a.motor in MOTORES_GPU or (a.motor == "kokoro" and a.dispositivo == "cuda")
    preparar_dispositivo(gpu)
    fixar_threads(a.threads)
    lista = frases()
    motores = MOTORES[a.motor](a)
    raiz = Path(a.saida)
    for motor in motores:
        print(f"== {motor.rotulo} ({motor.dispositivo})")
        for frase in AQUECIMENTO:  # CUDA graphs, caches, JIT
            sintetizar(motor, [frase])
        pasta = raiz / motor.rotulo
        pasta.mkdir(parents=True, exist_ok=True)
        if gpu:
            import torch
            torch.cuda.reset_peak_memory_stats()
        metricas = []
        for fid, segs, passou in lista:
            pcm, taxa, ttfa, total = sintetizar(motor, segs)
            dur = len(pcm) / 2 / taxa
            salvar_wav(pasta / f"{fid}.wav", pcm, taxa)
            m = {"frase": fid, "falavel": passou, "segmentos": len(segs), "ttfa_s": round(ttfa, 3),
                 "total_s": round(total, 3), "audio_s": round(dur, 2),
                 "x_tempo_real": round(dur / total, 2) if total > 0 else None, "taxa_hz": taxa}
            metricas.append(m)
            print(f"  {fid}: ttfa {m['ttfa_s']:.3f}s | {m['audio_s']:.1f}s de áudio em {m['total_s']:.2f}s "
                  f"(x{m['x_tempo_real']})")
        ttfas = [m["ttfa_s"] for m in metricas]
        rtfs = [m["x_tempo_real"] for m in metricas if m["x_tempo_real"]]
        resumo = {"motor": a.motor, "rotulo": motor.rotulo, "dispositivo": motor.dispositivo,
                  "ttfa_p50_s": round(statistics.median(ttfas), 3), "ttfa_p95_s": round(_percentil(ttfas, 0.95), 3),
                  "x_tempo_real_min": min(rtfs) if rtfs else None,
                  "x_tempo_real_media": round(statistics.mean(rtfs), 2) if rtfs else None,
                  "versoes": {p: versao(p) for p in ("torch", "faster-qwen3-tts", "kokoro", "pocket-tts",
                                                     "piper-tts", "onnxruntime") if versao(p) != "-"}}
        if gpu:
            import torch
            resumo["vram_pico_mib"] = round(torch.cuda.max_memory_allocated() / 2 ** 20)
        portao = resumo["ttfa_p95_s"] <= 1.0 and (resumo["x_tempo_real_min"] or 0) >= 1.3
        resumo["portao_7_3"] = "passa" if portao else "não passa"
        (pasta / "metricas.json").write_text(json.dumps({"resumo": resumo, "frases": metricas}, indent=1,
                                                        ensure_ascii=False), encoding="utf-8")
        print(f"  resumo: ttfa p50 {resumo['ttfa_p50_s']}s p95 {resumo['ttfa_p95_s']}s | x tempo real "
              f"min {resumo['x_tempo_real_min']} média {resumo['x_tempo_real_media']} | portão §7.3: "
              f"{resumo['portao_7_3']}" + (f" | VRAM pico {resumo['vram_pico_mib']} MiB" if gpu else ""))


def criar_referencia(a) -> None:
    """Voz de referência sintética (nenhuma pessoa real) com Qwen3-TTS VoiceDesign a partir de uma descrição."""
    preparar_dispositivo(True)
    modelo = _exigir_arquivo(a.modelo[0] if a.modelo else None, "--modelo (pasta do Qwen3-TTS 1.7B VoiceDesign)")
    limitar_vram(a.fracao_vram)
    import torch
    texto = REF_TEXTO if a.voz == "feminina" else REF_TEXTO_MASC
    descricao = a.descricao or DESCRICOES[a.voz]
    gerado = None
    try:
        from faster_qwen3_tts import FasterQwen3TTS
    except ImportError:
        FasterQwen3TTS = None
    if FasterQwen3TTS is not None and hasattr(FasterQwen3TTS, "generate_voice_design"):
        m = FasterQwen3TTS.from_pretrained(str(modelo), **kwargs_aceitos(FasterQwen3TTS.from_pretrained,
                                                                          device="cuda"))
        gerado = m.generate_voice_design(**kwargs_aceitos(m.generate_voice_design, text=texto,
                                                          language="Portuguese", instruct=descricao))
    else:
        from qwen_tts import Qwen3TTSModel  # pacote oficial (venv-fala-qwen-design)
        m = Qwen3TTSModel.from_pretrained(str(modelo), **kwargs_aceitos(Qwen3TTSModel.from_pretrained,
                                                                          device_map="cuda:0", dtype=torch.bfloat16))
        gerado = m.generate_voice_design(**kwargs_aceitos(m.generate_voice_design, text=texto, language="Portuguese",
                                                          instruct=descricao))
    audio, taxa = audio_e_taxa(gerado, 24000)
    if audio is None or not taxa:
        raise Recusa("VoiceDesign não devolveu (áudio, taxa); rode `checar`.")
    pcm = para_pcm16(audio)
    saida = Path(a.saida)
    saida.mkdir(parents=True, exist_ok=True)
    os.chmod(saida, 0o700)
    wav = saida / f"sintetica-{a.voz}.wav"
    salvar_wav(wav, pcm, int(taxa), modo=0o600)
    txt = wav.with_suffix(".txt")
    txt.write_text(texto + "\n", encoding="utf-8")
    os.chmod(txt, 0o600)
    print(f"referência sintética: {wav.name} ({len(pcm) / 2 / int(taxa):.1f}s, {taxa} Hz) + {txt.name} (0600)")
    print("Ouça antes de usar: 10 a 15 s, sotaque brasileiro, sem ruído. Gere de novo (outra --descricao) se preciso.")


# ---------------------------------------------------------------------------
# Página cega
# ---------------------------------------------------------------------------
_LETRAS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def montar_pagina(a) -> None:
    raiz = Path(a.saida)
    rotulos = sorted(p.name for p in raiz.iterdir() if p.is_dir() and (p / "metricas.json").exists()
                     and p.name != "cego")
    if not rotulos:
        raise Recusa("nenhuma pasta de motor com metricas.json em --saida.")
    if len(rotulos) > len(_LETRAS):
        raise Recusa("motores demais para uma página.")
    rng = random.Random(a.semente) if a.semente is not None else random.SystemRandom()
    embaralhados = rotulos[:]
    rng.shuffle(embaralhados)
    letras = {rotulo: _LETRAS[i] for i, rotulo in enumerate(embaralhados)}
    cego = raiz / "cego"
    if cego.exists():
        shutil.rmtree(cego)
    lista = frases()
    for rotulo, letra in letras.items():
        for fid, _, _ in lista:
            origem = raiz / rotulo / f"{fid}.wav"
            if origem.exists():
                destino = cego / letra / f"{fid}.wav"
                destino.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(origem, destino)
    chave = {"letras": {letra: rotulo for rotulo, letra in letras.items()},
             "metricas": {letra: json.loads((raiz / rotulo / "metricas.json").read_text(encoding="utf-8"))["resumo"]
                          for rotulo, letra in letras.items()}}
    (raiz / "chave.json").write_text(json.dumps(chave, indent=1, ensure_ascii=False), encoding="utf-8")
    ordem = sorted(letras.values())
    (cego / "index.html").write_text(_html(lista, ordem, cego), encoding="utf-8")
    print(f"página: {cego / 'index.html'} ({len(ordem)} vozes, {len(lista)} frases)")
    print(f"chave: {raiz / 'chave.json'}  (NÃO compartilhe com quem avalia; compartilhe só a pasta cego/)")


def _html(lista, ordem: list[str], cego: Path) -> str:
    linhas = []
    for fid, segs, passou in lista:
        celulas = "".join(
            f'<td><span class="l">{v}</span><audio controls preload="none" src="{v}/{fid}.wav"></audio></td>'
            if (cego / v / f"{fid}.wav").exists() else f'<td><span class="l">{v}</span> —</td>' for v in ordem)
        tipo = "" if passou else ' <span class="cru">texto cru</span>'
        linhas.append(f"<tr><th>{fid}</th><td class=\"t\">{html.escape(' '.join(segs))}{tipo}</td>{celulas}</tr>")
    notas = "".join(
        f"<tr><th>{v}</th>" + "".join(
            f'<td><select data-v="{v}" data-c="{c}"><option value="">–</option>'
            + "".join(f"<option>{n}</option>" for n in range(1, 6)) + "</select></td>"
            for c in ("naturalidade", "sotaque_brasileiro", "clareza_numeros_placas"))
        + f'<td><input type="checkbox" data-v="{v}" data-c="sotaque_estrangeiro"></td>'
        + f'<td><input type="checkbox" data-v="{v}" data-c="eco_periodico"></td>'
        + f'<td><input type="text" data-v="{v}" data-c="obs" size="24"></td></tr>' for v in ordem)
    cab = "".join(f"<th>Voz {v}</th>" for v in ordem)
    return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Teste de escuta</title>
<style>
:root{{--fundo:#fff;--texto:#1d1d1f;--borda:#d0d0d6;--suave:#666}}
@media (prefers-color-scheme: dark){{:root{{--fundo:#16161a;--texto:#ececf1;--borda:#3a3a44;--suave:#a0a0aa}}}}
body{{background:var(--fundo);color:var(--texto);font:15px/1.45 system-ui,sans-serif;margin:16px;max-width:1400px}}
table{{border-collapse:collapse;width:100%;margin:12px 0}} td,th{{border:1px solid var(--borda);padding:6px;vertical-align:top}}
td.t{{max-width:420px}} .l{{font-weight:700;margin-right:6px}} .cru{{color:var(--suave);font-size:12px}}
audio{{width:220px;height:32px;vertical-align:middle}} .tabela{{overflow-x:auto}} textarea{{width:100%;height:120px}}
</style></head><body>
<h1>Teste de escuta: voz do assistente</h1>
<p>Ouça cada frase nas vozes {", ".join(ordem)} (a ordem das letras é sorteada). Dê uma nota de 1 a 5 por voz:
naturalidade, sotaque brasileiro e clareza de números e placas. Marque se ouviu sotaque de Portugal ou espanhol,
ou um eco periódico. As frases são fictícias.</p>
<div class="tabela"><table><tr><th>#</th><th>Texto falado</th>{cab}</tr>{"".join(linhas)}</table></div>
<h2>Notas por voz</h2>
<p>Seu nome: <input type="text" id="avaliador" size="20"></p>
<div class="tabela"><table><tr><th>Voz</th><th>Naturalidade</th><th>Sotaque brasileiro</th><th>Números e placas</th>
<th>Sotaque PT/ES</th><th>Eco</th><th>Observação</th></tr>{notas}</table></div>
<button id="copiar">Copiar notas</button> <span id="ok"></span>
<textarea id="saida" readonly></textarea>
<script>
document.getElementById("copiar").addEventListener("click", function () {{
  var r = {{avaliador: document.getElementById("avaliador").value, notas: {{}}}};
  document.querySelectorAll("[data-v]").forEach(function (e) {{
    var v = e.dataset.v, c = e.dataset.c; r.notas[v] = r.notas[v] || {{}};
    r.notas[v][c] = e.type === "checkbox" ? e.checked : (e.tagName === "SELECT" && e.value ? Number(e.value) : e.value);
  }});
  var t = JSON.stringify(r, null, 1); document.getElementById("saida").value = t;
  if (navigator.clipboard) navigator.clipboard.writeText(t).then(function () {{
    document.getElementById("ok").textContent = "copiado"; }}, function () {{}});
}});
</script></body></html>
"""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _args(argv: Optional[list[str]] = None):
    p = argparse.ArgumentParser(description="Amostras pt-BR para o teste de escuta (voz, fase 3).")
    p.add_argument("--depurar", action="store_true", help="mostra o traceback em caso de erro")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("frases", help="lista as frases (id e texto falado)")
    sub.add_parser("checar", help="versões e assinaturas da API instalada")

    r = sub.add_parser("referencia", help="voz de referência sintética (Qwen3-TTS VoiceDesign)")
    r.add_argument("--voz", choices=sorted(DESCRICOES), required=True)
    r.add_argument("--descricao", help="descrição da voz (padrão: brasileira, paulistana, calma)")
    r.add_argument("--modelo", action="append")
    r.add_argument("--fracao-vram", type=float, default=0.30)
    r.add_argument("--saida", required=True)

    g = sub.add_parser("gerar", help="gera os WAVs e as métricas de um motor")
    g.add_argument("--motor", choices=sorted(MOTORES), required=True)
    g.add_argument("--modelo", action="append", help="pasta ou arquivo do modelo (piper: repita por voz)")
    g.add_argument("--ref", help="WAV de referência (qwen, pocket)")
    g.add_argument("--ref-texto", help="transcrição exata da referência (qwen)")
    g.add_argument("--rotulo", help="nome da pasta de saída (qwen)")
    g.add_argument("--vozes", default="pf_dora,pm_alex,pm_santa", help="kokoro")
    g.add_argument("--repo-kokoro", default="hexgrad/Kokoro-82M")
    g.add_argument("--velocidade", type=float, default=1.0, help="kokoro")
    g.add_argument("--idiomas", default="portuguese,portuguese_24l", help="pocket")
    g.add_argument("--dispositivo", choices=("cpu", "cuda"), default="cpu", help="kokoro")
    g.add_argument("--chunk", type=int, default=8, help="qwen: chunk_size do streaming")
    g.add_argument("--fracao-vram", type=float, default=0.30)
    g.add_argument("--threads", type=int, help="threads de CPU (torch/OMP)")
    g.add_argument("--saida", required=True)

    pg = sub.add_parser("pagina", help="página cega + chave")
    pg.add_argument("--saida", required=True)
    pg.add_argument("--semente", type=int)
    return p.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    a = _args(argv)
    preparar_ambiente()
    try:
        if a.cmd == "frases":
            for fid, segs, passou in frases():
                print(f"{fid}{'' if passou else ' (cru)'}: {' '.join(segs)}")
        elif a.cmd == "checar":
            checar()
        elif a.cmd == "referencia":
            criar_referencia(a)
        elif a.cmd == "gerar":
            gerar_amostras(a)
        else:
            montar_pagina(a)
    except Recusa as e:
        print(f"[RECUSADO] {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - só o tipo: tracebacks podem trazer argumentos
        if a.depurar:
            raise
        print(f"[FALHA] {type(e).__name__} (rode com --depurar para o traceback)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
