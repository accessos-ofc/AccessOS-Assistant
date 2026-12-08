#!/usr/bin/env python3
"""Fine-tuning LoRA (BF16) do AccessOS Assistant sobre o Qwen3.5-9B.

Roda DENTRO do container de treino (modo Docker, ver run_train.sh) ou no
venv-treino do modo nativo (deploy/nativo/treinar.sh, que gera uma cópia do
config.yaml com os caminhos do host). Lê tudo de config.yaml. Modos:

    python train.py --config config.yaml --nome accessos-lora-v1          # treino completo
    python train.py --config config.yaml --nome smoke-01 --smoke          # 30-50 passos: VRAM, tokens/s
    python train.py --config config.yaml --nome carga-01 --carga          # 20 passos: adaptador p/ teste de carga no vLLM
    python train.py --config config.yaml --nome tokens --so-tokenizar     # sem GPU: tamanhos e máscara

O que garante:
- Chat template do snapshot do modelo base (o mesmo arquivo que o vLLM usa),
  renderizado com `tools` e `enable_thinking=false`.
- Loss só nos turnos do assistente (inclusive os turnos com tool_calls);
  system, user e tool ficam mascarados (-100). O bloco vazio
  `<think></think>` que o template insere também fica fora da loss.
- Exemplo maior que max_seq_length é DESCARTADO (nunca truncado).
- LoRA só no modelo de linguagem; aborta se algum módulo da torre de visão,
  embed_tokens ou lm_head receber LoRA.
- Adaptador PEFT padrão em output/<nome>/adapter (adapter_config.json +
  adapter_model.safetensors), servido direto pelo --enable-lora do vLLM.
- Logs: output/<nome>/logs/treino.jsonl (loss, lr, VRAM), ambiente.json
  (versões), dados.json (tamanhos), relatorio.json e TREINO.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import sys
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent


# =============================================================================
# Configuração
# =============================================================================
def carregar_config(caminho: Path) -> dict:
    import yaml  # PyYAML vem nas imagens de treino (dependência do transformers)

    with caminho.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def sha256_arquivo(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def log(msg: str) -> None:
    print(f"[treino {time.strftime('%H:%M:%S')}] {msg}", flush=True)


# =============================================================================
# Dados: renderização com o chat template e máscara de loss
# =============================================================================
def ler_jsonl(caminho: Path) -> list[dict]:
    with caminho.open(encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def normalizar_mensagens(msgs: list[dict]) -> list[dict]:
    """Prepara mensagens no formato OpenAI para o template do Qwen.

    - `arguments` vira dict (o template qwen3_coder itera os argumentos com |items;
      o vLLM faz a mesma conversão ao receber mensagens com tool_calls).
    - content None vira "".
    """
    out = []
    for m in msgs:
        m = dict(m)
        if m.get("content") is None:
            m["content"] = ""
        if m.get("tool_calls"):
            tcs = []
            for tc in m["tool_calls"]:
                tc = json.loads(json.dumps(tc))
                fn = tc["function"]
                if isinstance(fn.get("arguments"), str):
                    fn["arguments"] = json.loads(fn["arguments"]) if fn["arguments"].strip() else {}
                tcs.append(tc)
            m["tool_calls"] = tcs
        out.append(m)
    return out


def spans_assistente(texto: str, masc: dict) -> list[tuple[int, int]]:
    """Intervalos [ini, fim) de caracteres que entram na loss."""
    ini_m, fim_m = masc["inicio_assistente"], masc["fim_turno"]
    pular = re.compile(masc["ignorar_prefixo_regex"]) if masc.get("ignorar_prefixo_regex") else None
    spans, pos = [], 0
    while True:
        i = texto.find(ini_m, pos)
        if i < 0:
            break
        s = i + len(ini_m)
        if pular is not None:
            m = pular.match(texto, s)
            if m:
                s = m.end()
        e = texto.find(fim_m, s)
        e = len(texto) if e < 0 else e + len(fim_m)
        spans.append((s, e))
        pos = e
    return spans


class Renderizador:
    def __init__(self, tok, chat_template: str, masc: dict, tools_padrao: list):
        self.tok = tok
        self.tpl = chat_template
        self.masc = masc
        self.tools_padrao = tools_padrao

    def ferramentas(self, ex: dict, usar_tools_padrao: bool) -> list | None:
        """Lista de ferramentas do exemplo (PLANO_RODADA4 §6.2).

        `tools` da linha ou, sem ele, `shared/tools.json`; se a linha traz
        `ferramentas` (nomes), filtra por esses nomes mantendo a ordem canônica.
        Sem `ferramentas`, vale a lista inteira (comportamento anterior).
        """
        tools = ex.get("tools")
        if tools is None and usar_tools_padrao:
            tools = self.tools_padrao
        nomes = ex.get("ferramentas")
        if tools and nomes is not None:
            nomes = set(nomes)
            tools = [t for t in tools if t["function"]["name"] in nomes]
        return tools

    def texto(self, ex: dict, usar_tools_padrao: bool) -> str:
        tools = self.ferramentas(ex, usar_tools_padrao)
        kwargs = {"enable_thinking": bool(self.masc.get("enable_thinking", False))}
        return self.tok.apply_chat_template(
            normalizar_mensagens(ex["messages"]), tools=tools or None, chat_template=self.tpl,
            tokenize=False, add_generation_prompt=False, **kwargs,
        )

    def prefixo_tokens(self, ex: dict, usar_tools_padrao: bool) -> int:
        """Tokens de system + definição das ferramentas (parte fixa de todo exemplo).

        Mede a partir da renderização COMPLETA: o chat_template do Qwen3.5 recusa
        conversas sem mensagem `user` ("No user query found in messages."), então
        renderizar só o system abortaria. O prefixo é tudo antes do 1º turno do user.
        """
        if not ex["messages"] or ex["messages"][0]["role"] != "system":
            return 0
        t = self.texto(ex, usar_tools_padrao)
        corte = t.find(self.masc.get("inicio_usuario", "<|im_start|>user"))
        if corte <= 0:
            return 0
        return len(self.tok(t[:corte], add_special_tokens=False)["input_ids"])

    def exemplo(self, ex: dict, usar_tools_padrao: bool) -> dict:
        texto = self.texto(ex, usar_tools_padrao)
        n_calls = sum(len(m.get("tool_calls") or []) for m in ex["messages"])
        marcador = self.masc.get("marcador_tool_call")
        if n_calls and marcador and texto.count(marcador) < n_calls:
            raise RuntimeError(
                f"O chat template não renderizou as tool_calls ({texto.count(marcador)} '{marcador}' para {n_calls} chamadas). "
                "Confira o template do snapshot e mascara.marcador_tool_call no config.yaml.")
        if re.search(r"<think>(?!\s*</think>)", texto):
            raise RuntimeError("Exemplo renderizado com conteúdo dentro de <think>: enable_thinking precisa ser false.")
        enc = self.tok(texto, add_special_tokens=False, return_offsets_mapping=True)
        ids, offs = enc["input_ids"], enc["offset_mapping"]
        spans = spans_assistente(texto, self.masc)
        labels = []
        j = 0
        for tid, (a, _b) in zip(ids, offs):
            while j < len(spans) and a >= spans[j][1]:
                j += 1
            dentro = j < len(spans) and spans[j][0] <= a < spans[j][1]
            labels.append(tid if dentro else -100)
        return {"input_ids": ids, "labels": labels, "texto": texto}


def preparar_conjunto(exemplos: list[dict], rend: Renderizador, max_len: int, usar_tools_padrao: bool, rotulo: str) -> tuple[list[dict], dict]:
    saida, descartados, sem_label, tamanhos = [], 0, 0, []
    for ex in exemplos:
        r = rend.exemplo(ex, usar_tools_padrao)
        n = len(r["input_ids"])
        tamanhos.append(n)
        if n > max_len:
            descartados += 1
            continue
        if not any(l != -100 for l in r["labels"]):
            sem_label += 1
            continue
        saida.append({"input_ids": r["input_ids"], "labels": r["labels"]})
    tamanhos.sort()

    def pct(p):
        return tamanhos[min(len(tamanhos) - 1, int(p * len(tamanhos)))] if tamanhos else 0

    est = {
        "conjunto": rotulo, "exemplos_entrada": len(exemplos), "exemplos_usados": len(saida),
        "descartados_por_tamanho": descartados, "sem_tokens_de_assistente": sem_label,
        "tokens_p50": pct(0.5), "tokens_p95": pct(0.95), "tokens_max": tamanhos[-1] if tamanhos else 0,
        "tokens_total_usados": sum(len(x["input_ids"]) for x in saida),
        "tokens_com_loss": sum(sum(1 for l in x["labels"] if l != -100) for x in saida),
    }
    log(f"{rotulo}: {json.dumps(est, ensure_ascii=False)}")
    return saida, est


def previa_mascara(rend: Renderizador, ex: dict, usar_tools_padrao: bool, max_chars=4000) -> str:
    """Texto com os trechos que entram na loss entre ⟦ ⟧ (para conferência visual)."""
    r = rend.exemplo(ex, usar_tools_padrao)
    tok = rend.tok
    partes, atual, dentro = [], [], None
    for tid, lab in zip(r["input_ids"], r["labels"]):
        d = lab != -100
        if dentro is None:
            dentro = d
        if d != dentro:
            txt = tok.decode(atual)
            partes.append(f"⟦{txt}⟧" if dentro else txt)
            atual, dentro = [], d
        atual.append(tid)
    if atual:
        txt = tok.decode(atual)
        partes.append(f"⟦{txt}⟧" if dentro else txt)
    s = "".join(partes)
    # corta o meio (definição das ferramentas) para caber no log
    return s if len(s) <= max_chars else s[:800] + "\n[... corte ...]\n" + s[-(max_chars - 800):]


# =============================================================================
# Modelo
# =============================================================================
def resolver_chat_template(cfg: dict, tok, processor=None) -> tuple[str, str]:
    escolha = cfg["modelo"].get("chat_template", "auto")
    base = Path(cfg["modelo"]["caminho"])
    if escolha and escolha != "auto":
        p = Path(escolha)
        return p.read_text(encoding="utf-8"), str(p)
    arq = base / "chat_template.jinja"
    if arq.exists():
        return arq.read_text(encoding="utf-8"), str(arq)
    for origem in (tok, processor):
        tpl = getattr(origem, "chat_template", None) if origem is not None else None
        if isinstance(tpl, str) and tpl:
            return tpl, f"{type(origem).__name__}.chat_template"
    raise RuntimeError("Não achei chat template no snapshot do modelo base.")


def carregar_tokenizer_so(cfg: dict):
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(cfg["modelo"]["caminho"], local_files_only=True)


def regex_alvos(cfg: dict) -> str:
    alvos = "|".join(re.escape(m) for m in cfg["lora"]["target_modules"])
    excl = cfg["lora"].get("excluir_regex") or r"(visual|vision)"
    return rf"^(?!.*{excl}).*\.({alvos})$"


def carregar_unsloth(cfg: dict, distribuido: bool = False):
    import torch

    classe = cfg.get("unsloth", {}).get("classe", "auto")
    lc = cfg["lora"]
    # Mesmos argumentos da receita oficial da Unsloth para Qwen3.5 (LoRA 16-bit, sem QLoRA).
    # O acesso offline vem de HF_HUB_OFFLINE=1 no container.
    comum = dict(model_name=cfg["modelo"]["caminho"], max_seq_length=cfg["modelo"]["max_seq_length"],
                 dtype=torch.bfloat16, load_in_4bit=False, full_finetuning=False)
    erros = []
    for nome in (["FastLanguageModel", "FastModel"] if classe == "auto" else [classe]):
        try:
            import unsloth

            Cls = getattr(unsloth, nome)
            kw = dict(comum)
            if nome == "FastLanguageModel":
                kw["load_in_16bit"] = True
            if distribuido:
                # DDP (torchrun): cada processo carrega uma cópia inteira na SUA GPU.
                rank_local = int(os.environ.get("LOCAL_RANK", "0"))
                torch.cuda.set_device(rank_local)
                kw["device_map"] = {"": rank_local}
            model, tok = Cls.from_pretrained(**kw)
            peft_kw = dict(r=lc["r"], lora_alpha=lc["alpha"], lora_dropout=lc["dropout"], bias=lc["bias"],
                           target_modules=list(lc["target_modules"]), use_gradient_checkpointing=cfg["treino"]["gradient_checkpointing"],
                           random_state=cfg["experimento"]["seed"], use_rslora=lc.get("use_rslora", False), loftq_config=None)
            if nome == "FastModel":
                peft_kw.update(finetune_vision_layers=False, finetune_language_layers=True,
                               finetune_attention_modules=True, finetune_mlp_modules=True)
            model = Cls.get_peft_model(model, **peft_kw)
            log(f"Unsloth: modelo carregado com {nome}")
            return model, tok, nome
        except Exception as e:  # tenta a próxima classe, liberando a VRAM da tentativa anterior
            erros.append(f"{nome}: {type(e).__name__}: {e}")
            log(f"Unsloth {nome} falhou: {type(e).__name__}: {e}")
            model = tok = None
            import gc

            gc.collect()
            torch.cuda.empty_cache()
    raise RuntimeError("Nenhuma classe da Unsloth carregou o modelo:\n" + "\n".join(erros))


def carregar_trl_peft(cfg: dict, distribuido: bool):
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    caminho = cfg["modelo"]["caminho"]
    tok = AutoTokenizer.from_pretrained(caminho, local_files_only=True)
    model = None
    erros = []
    # Carregar como ConditionalGeneration mantém os nomes model.language_model.* do
    # checkpoint (os mesmos que o hf_to_vllm_mapper do vLLM espera).
    try:
        from transformers import AutoModelForImageTextToText

        model = AutoModelForImageTextToText.from_pretrained(caminho, dtype=torch.bfloat16, local_files_only=True, attn_implementation="sdpa")
    except Exception as e:
        erros.append(f"AutoModelForImageTextToText: {e}")
        model = AutoModelForCausalLM.from_pretrained(caminho, dtype=torch.bfloat16, local_files_only=True, attn_implementation="sdpa")
    for e in erros:
        log(f"aviso: {e}")
    for n, p in model.named_parameters():
        p.requires_grad_(False)
    lc = cfg["lora"]
    lcfg = LoraConfig(r=lc["r"], lora_alpha=lc["alpha"], lora_dropout=lc["dropout"], bias=lc["bias"],
                      target_modules=regex_alvos(cfg), use_dora=False, use_rslora=lc.get("use_rslora", False),
                      task_type="CAUSAL_LM")
    if not distribuido:
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        model.enable_input_require_grads()
    model = get_peft_model(model, lcfg)
    return model, tok, type(model.get_base_model()).__name__


def conferir_lora(model) -> dict:
    nomes = sorted({n.rsplit(".lora_A", 1)[0] for n, _ in model.named_parameters() if ".lora_A" in n})
    proibidos = [n for n in nomes if re.search(r"(visual|vision|embed_tokens|lm_head)", n)]
    if not nomes:
        raise RuntimeError("Nenhum módulo recebeu LoRA: confira lora.target_modules.")
    if proibidos:
        raise RuntimeError(f"LoRA aplicado em módulos proibidos (visão/embeddings/lm_head): {proibidos[:5]}")
    treinaveis = sum(p.numel() for p in model.parameters() if p.requires_grad)
    total = sum(p.numel() for p in model.parameters())
    sufixos = {}
    for n in nomes:
        s = n.rsplit(".", 1)[-1]
        sufixos[s] = sufixos.get(s, 0) + 1
    info = {"modulos_com_lora": len(nomes), "por_sufixo": sufixos, "exemplo": nomes[:3],
            "parametros_treinaveis": treinaveis, "parametros_totais": total}
    log(f"LoRA: {json.dumps(info, ensure_ascii=False)}")
    return info


PREFIXO_ADAPTADOR = "base_model.model.model.language_model.layers."


def conferir_adaptador(dir_adapter: Path, rank_max: int) -> dict:
    cfg = json.loads((dir_adapter / "adapter_config.json").read_text())
    erros = []
    if cfg.get("peft_type", "LORA") != "LORA":
        erros.append(f"peft_type={cfg.get('peft_type')}")
    if int(cfg.get("r", 0)) > rank_max:
        erros.append(f"r={cfg.get('r')} > {rank_max}")
    for k in ("use_dora", "use_rslora"):
        if cfg.get(k):
            erros.append(f"{k}=true")
    if cfg.get("modules_to_save"):
        erros.append(f"modules_to_save={cfg.get('modules_to_save')}")
    chaves = []
    st = dir_adapter / "adapter_model.safetensors"
    if not st.exists():
        erros.append("adapter_model.safetensors ausente")
    else:
        from safetensors import safe_open

        with safe_open(str(st), "pt") as f:
            chaves = list(f.keys())
        ruins = [k for k in chaves if re.search(r"(visual|vision|embed_tokens|lm_head)", k)]
        if ruins:
            erros.append(f"chaves proibidas no adaptador: {ruins[:3]}")
        if not chaves:
            erros.append("adapter_model.safetensors sem tensores")
        # O vLLM 0.34 pula EM SILÊNCIO módulos cujo nome não casa (só log DEBUG) e o
        # hf_to_vllm_mapper do Qwen3-VL/3.5 só traduz "model.language_model.". Chaves
        # de um CausalLM só-texto ("base_model.model.model.layers.") virariam um no-op.
        fora = sorted({k.split(".layers.")[0] for k in chaves if not k.startswith(PREFIXO_ADAPTADOR)})
        if fora:
            erros.append(f"chaves fora do prefixo {PREFIXO_ADAPTADOR!r} (o vLLM as ignoraria): {fora[:3]}. "
                         "Carregue o modelo como ConditionalGeneration (unsloth.classe: FastModel no config.yaml).")
    prefixos = sorted({k.split(".layers.")[0] for k in chaves})
    res = {"ok": not erros, "erros": erros, "r": cfg.get("r"), "lora_alpha": cfg.get("lora_alpha"),
           "target_modules": cfg.get("target_modules"), "n_tensores": len(chaves), "prefixos": prefixos,
           "prefixo_exigido": PREFIXO_ADAPTADOR,
           "obs": "o teste de carga no vLLM (deploy/scripts/teste_carga_lora.sh) confirma que os módulos são aplicados"}
    log(f"Adaptador: {json.dumps(res, ensure_ascii=False)}")
    return res


def trainer_com_ce_seletiva(Base):
    """Subclasse do Trainer cuja loss usa logits só nas posições que entram na loss.

    `logits_to_keep` aceita um tensor 1D de índices (transformers >= 4.5x): o
    lm_head roda só nessas posições. Com bs=1 e a máscara do assistente (algumas
    centenas de tokens), o tensor de logits cai de ~6 GB para ~0,3 GB.
    """
    import torch
    import torch.nn.functional as F

    class TrainerCESeletiva(Base):
        def compute_loss(self, model, inputs, return_outputs=False, num_items_in_batch=None):
            inputs = dict(inputs)
            labels = inputs.pop("labels")
            alvo = labels[:, 1:]
            pos = (alvo != -100).any(dim=0).nonzero().squeeze(-1)
            if pos.numel() == 0:
                pos = torch.zeros(1, dtype=torch.long, device=labels.device)
            try:
                out = model(**inputs, logits_to_keep=pos, use_cache=False)
            except TypeError as e:
                raise RuntimeError(
                    "O modelo não aceita logits_to_keep com índices; o backend trl não cabe na L4 com "
                    "max_seq_length=16384 sem isso. Reduza modelo.max_seq_length ou use o backend unsloth.") from e
            logits = out.logits.float()
            tgt = alvo[:, pos]
            if logits.shape[:2] != tgt.shape:
                raise RuntimeError(f"logits {tuple(logits.shape)} não batem com os alvos {tuple(tgt.shape)}")
            soma = F.cross_entropy(logits.reshape(-1, logits.shape[-1]), tgt.reshape(-1), ignore_index=-100, reduction="sum")
            # Com num_items_in_batch (tokens com loss no lote acumulado) o Trainer não
            # divide de novo pela acumulação; sem ele, média do micro-lote.
            if num_items_in_batch is not None and getattr(self, "model_accepts_loss_kwargs", False):
                loss = soma / num_items_in_batch
                # Mesmo ajuste do Trainer.compute_loss: num_items_in_batch já foi somado entre processos.
                if getattr(self.args, "average_tokens_across_devices", False) and self.accelerator.num_processes > 1:
                    loss = loss * self.accelerator.num_processes
            else:
                loss = soma / (tgt != -100).sum().clamp(min=1)
            return (loss, out) if return_outputs else loss

    return TrainerCESeletiva


def versoes() -> dict:
    out = {}
    from importlib.metadata import PackageNotFoundError, version

    for pac in ("torch", "transformers", "trl", "peft", "accelerate", "unsloth", "unsloth_zoo", "bitsandbytes",
                "flash-linear-attention", "fla", "causal-conv1d", "triton", "safetensors", "datasets"):
        try:
            out[pac] = version(pac)
        except PackageNotFoundError:
            out[pac] = None
    try:
        import torch

        out["cuda"] = torch.version.cuda
        out["gpus"] = [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())]
    except Exception:
        pass
    out["python"] = sys.version.split()[0]
    return out


# =============================================================================
# Treino
# =============================================================================
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=AQUI / "config.yaml")
    ap.add_argument("--nome", required=True, help="nome do experimento (pasta em output/)")
    modo = ap.add_mutually_exclusive_group()
    modo.add_argument("--smoke", action="store_true", help="poucos passos para medir VRAM e tokens/s")
    modo.add_argument("--carga", action="store_true", help="adaptador curto para o teste de carga no vLLM")
    modo.add_argument("--so-tokenizar", action="store_true", help="só mede tamanhos e mostra a máscara (sem GPU)")
    ap.add_argument("--max-steps", type=int, default=None, help="sobrescreve o número de passos")
    ap.add_argument("--retomar", action="store_true", help="retoma do último checkpoint de output/<nome>")
    ap.add_argument("--mais-longos", action="store_true",
                    help="carga/smoke: treina só com os exemplos mais longos (teste de VRAM de pior caso)")
    ap.add_argument("--sem-mistura", action="store_true",
                    help="treino completo SEM o replay geral PT-BR (mistura_geral); só com decisão consciente")
    args = ap.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9._-]+", args.nome):
        raise SystemExit("nome inválido (use letras, números, ponto, hífen e sublinhado)")
    cfg = carregar_config(args.config)
    seed = cfg["experimento"]["seed"]
    random.seed(seed)
    saida = Path(cfg["saida"]["dir"]) / args.nome
    if saida.exists() and not args.retomar and (saida / "adapter").exists():
        raise SystemExit(f"{saida} já tem adaptador. Use outro --nome (nunca sobrescreva uma versão) ou --retomar.")
    (saida / "logs").mkdir(parents=True, exist_ok=True)
    shutil.copy(args.config, saida / "config.usado.yaml")

    # ------------------------------------------------------------- revisão da base
    base = Path(cfg["modelo"]["caminho"])
    rev_esperada = os.environ.get("BASE_MODEL_REVISION") or cfg["modelo"].get("revisao_esperada") or ""
    rev_local = (base / ".accessos-revision").read_text().strip() if (base / ".accessos-revision").exists() else ""
    if rev_esperada and rev_local and rev_esperada != rev_local:
        raise SystemExit(f"Revisão do modelo base {rev_local} difere da esperada {rev_esperada}.")
    if not rev_local:
        log("aviso: snapshot sem .accessos-revision (baixe com deploy/scripts/download_model.sh)")

    # ------------------------------------------------------------- dados
    dcfg = cfg["dados"]
    tools_padrao = json.loads(Path(dcfg["tools_padrao"]).read_text(encoding="utf-8"))
    treino_bruto = ler_jsonl(Path(dcfg["treino"]))
    valid_bruto = ler_jsonl(Path(dcfg["validacao"]))
    mg = cfg.get("mistura_geral") or {}
    geral_bruto = []
    completo = not (args.smoke or args.carga or args.so_tokenizar)
    arq_geral = Path(mg["arquivo"]) if mg.get("arquivo") else None
    if completo and not args.sem_mistura and (arq_geral is None or not arq_geral.exists()):
        raise SystemExit(
            f"mistura_geral.arquivo ({arq_geral}) ausente: o treino completo exige o replay geral PT-BR "
            "(training/run_train.sh destilar). Para treinar sem ele, use --sem-mistura conscientemente.")
    if arq_geral is not None and not arq_geral.exists():
        log(f"aviso: {arq_geral} não existe; seguindo sem mistura geral (modo {'tokens' if args.so_tokenizar else 'smoke/carga'})")
        arq_geral = None
    if args.sem_mistura:
        log("aviso: --sem-mistura: treino sem replay geral PT-BR (risco maior de esquecimento)")
        arq_geral = None
    if arq_geral is not None:
        todos = ler_jsonl(arq_geral)
        if completo and not todos:
            raise SystemExit(f"mistura_geral.arquivo ({arq_geral}) está vazio: rode training/run_train.sh destilar de novo.")
        frac = float(mg.get("fracao", 0.15))
        alvo = int(round(len(treino_bruto) * frac / max(1e-9, 1 - frac)))
        rng = random.Random(seed)
        rng.shuffle(todos)
        geral_bruto = todos[:alvo]
        log(f"Mistura geral PT-BR: {len(geral_bruto)} de {len(todos)} exemplos ({frac:.0%} do total de treino)")
    n_valid_max = cfg["smoke"]["exemplos_validacao"] if args.smoke else dcfg.get("max_exemplos_validacao")
    if n_valid_max:
        valid_bruto = valid_bruto[: int(n_valid_max)]

    # ------------------------------------------------------------- modelo/tokenizer
    distribuido = int(os.environ.get("WORLD_SIZE", "1")) > 1
    backend = os.environ.get("TREINO_BACKEND") or cfg.get("backend", "unsloth")
    model = None
    classe = None
    if args.so_tokenizar:
        tok = carregar_tokenizer_so(cfg)
        processor = None
    elif backend == "unsloth":
        model, tok_ou_proc, classe = carregar_unsloth(cfg, distribuido)
        processor = tok_ou_proc if hasattr(tok_ou_proc, "tokenizer") else None
        tok = getattr(tok_ou_proc, "tokenizer", tok_ou_proc)
    elif backend == "trl":
        model, tok, classe = carregar_trl_peft(cfg, distribuido)
        processor = None
    else:
        raise SystemExit(f"backend desconhecido: {backend}")

    tpl, origem_tpl = resolver_chat_template(cfg, tok, processor)
    (saida / "chat_template.usado.jinja").write_text(tpl, encoding="utf-8")
    log(f"Chat template: {origem_tpl} (sha256 {hashlib.sha256(tpl.encode()).hexdigest()[:16]})")
    rend = Renderizador(tok, tpl, cfg["mascara"], tools_padrao)

    max_len = int(cfg["modelo"]["max_seq_length"])
    prefixos = sorted(rend.prefixo_tokens(ex, True) for ex in treino_bruto[:50])
    treino, est_t = preparar_conjunto(treino_bruto, rend, max_len, True, "treino")
    geral, est_g = preparar_conjunto(geral_bruto, rend, max_len, False, "mistura_geral") if geral_bruto else ([], None)
    valid, est_v = preparar_conjunto(valid_bruto, rend, max_len, True, "validacao")
    rng = random.Random(seed)
    treino = treino + geral
    rng.shuffle(treino)
    if args.mais_longos:
        if not (args.smoke or args.carga):
            raise SystemExit("--mais-longos só vale com --smoke ou --carga.")
        treino.sort(key=lambda x: len(x["input_ids"]), reverse=True)
        treino = treino[:512]
        log(f"--mais-longos: {len(treino)} exemplos, de {len(treino[-1]['input_ids'])} a {len(treino[0]['input_ids'])} tokens")
    dados_info = {
        "arquivos": {k: {"caminho": dcfg[k], "sha256": sha256_arquivo(Path(dcfg[k]))} for k in ("treino", "validacao")},
        "prefixo_system_tools_tokens": {"min": prefixos[0], "max": prefixos[-1], "p50": prefixos[len(prefixos) // 2]} if prefixos else None,
        "treino": est_t, "mistura_geral": est_g, "validacao": est_v, "chat_template": origem_tpl,
    }
    (saida / "dados.json").write_text(json.dumps(dados_info, ensure_ascii=False, indent=2))
    (saida / "logs" / "previa_mascara.txt").write_text(
        "\n\n=====\n\n".join(previa_mascara(rend, ex, True) for ex in treino_bruto[:3]), encoding="utf-8")
    log(f"Prefixo fixo (system + tools): {dados_info['prefixo_system_tools_tokens']} tokens")
    if args.so_tokenizar:
        log(f"Só tokenização: relatório em {saida}/dados.json e prévia da máscara em logs/previa_mascara.txt")
        return 0
    if not treino:
        raise SystemExit("Nenhum exemplo de treino cabe em max_seq_length.")

    lora_info = conferir_lora(model)

    # ------------------------------------------------------------- Trainer
    import torch
    from transformers import Trainer, TrainerCallback, TrainingArguments

    tc = cfg["treino"]
    bs, ga = int(tc["batch_por_gpu"]), int(tc["acumulacao"])
    world = int(os.environ.get("WORLD_SIZE", "1"))
    if world > 1:
        # "acumulacao" está definida para 1 GPU: com N GPUs dividimos por N para manter o
        # lote efetivo (e portanto lr, warmup e número de passos comparáveis entre rodadas).
        if ga % world:
            raise SystemExit(f"treino.acumulacao={ga} não é divisível pelo número de GPUs ({world}).")
        ga //= world
        log(f"Distribuído em {world} GPUs: acumulação {ga} por GPU (lote efetivo {bs * ga * world})")
    passos_epoca = max(1, math.ceil(len(treino) / (bs * ga * world)))
    if args.max_steps:
        max_steps = args.max_steps
    elif args.smoke:
        max_steps = int(cfg["smoke"]["passos"])
    elif args.carga:
        max_steps = int(cfg["carga"]["passos"])
    else:
        max_steps = -1
    total_passos = max_steps if max_steps > 0 else passos_epoca * int(tc["epocas"])
    a_cada = max(1, round(passos_epoca * float(tc["avaliar_a_cada_fracao_epoca"])))
    if max_steps > 0:
        a_cada = max_steps  # smoke/carga: avalia e salva só no fim
    warmup = math.ceil(total_passos * float(tc["warmup_ratio"]))

    otim = tc["otimizador"]
    try:
        import bitsandbytes  # noqa: F401
    except Exception:
        if "8bit" in otim:
            log("aviso: bitsandbytes ausente; usando adamw_torch")
            otim = "adamw_torch"

    desejados = dict(
        output_dir=str(saida / "checkpoints"), per_device_train_batch_size=bs, per_device_eval_batch_size=1,
        gradient_accumulation_steps=ga, learning_rate=float(tc["lr"]), lr_scheduler_type=tc["scheduler"],
        warmup_steps=warmup, num_train_epochs=float(tc["epocas"]), max_steps=max_steps,
        optim=otim, weight_decay=float(tc["weight_decay"]), max_grad_norm=float(tc["max_grad_norm"]),
        bf16=bool(tc["bf16"]), seed=seed, data_seed=seed, logging_steps=int(tc["log_a_cada_passos"]),
        eval_strategy="steps", eval_steps=a_cada, save_strategy="steps", save_steps=a_cada, save_total_limit=None,
        report_to="none", remove_unused_columns=False, dataloader_num_workers=int(tc.get("workers_dataloader", 2)),
        logging_dir=str(saida / "logs"), group_by_length=False,
    )
    if backend == "trl" and not distribuido:
        desejados.update(gradient_checkpointing=True, gradient_checkpointing_kwargs={"use_reentrant": False})
    if backend == "unsloth" and distribuido:
        desejados.update(ddp_find_unused_parameters=False)
    import inspect

    aceitos = set(inspect.signature(TrainingArguments.__init__).parameters)
    if "eval_strategy" not in aceitos and "evaluation_strategy" in aceitos:
        desejados["evaluation_strategy"] = desejados.pop("eval_strategy")
    ignorados = [k for k in desejados if k not in aceitos]
    if ignorados:
        log(f"aviso: TrainingArguments desta versão não aceita {ignorados}")
    targs = TrainingArguments(**{k: v for k, v in desejados.items() if k in aceitos})

    pad_id = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id

    def colar(lote):
        n = max(len(x["input_ids"]) for x in lote)
        ids = torch.full((len(lote), n), pad_id, dtype=torch.long)
        lab = torch.full((len(lote), n), -100, dtype=torch.long)
        att = torch.zeros((len(lote), n), dtype=torch.long)
        for i, x in enumerate(lote):
            k = len(x["input_ids"])
            ids[i, :k] = torch.tensor(x["input_ids"])
            lab[i, :k] = torch.tensor(x["labels"])
            att[i, :k] = 1
        return {"input_ids": ids, "labels": lab, "attention_mask": att}

    arq_log = (saida / "logs" / "treino.jsonl").open("a", encoding="utf-8")

    class Registro(TrainerCallback):
        def on_log(self, a, state, control, logs=None, **kw):
            if not logs or not state.is_world_process_zero:  # DDP: só o rank 0 registra
                return
            reg = {"passo": state.global_step, "epoca": round(state.epoch or 0, 4), **logs}
            if torch.cuda.is_available():
                reg["vram_pico_gib"] = round(torch.cuda.max_memory_reserved() / 2**30, 2)
            arq_log.write(json.dumps(reg) + "\n")
            arq_log.flush()

    ClasseTrainer = Trainer
    if backend == "trl":
        # Plano B sem a CE em blocos da Unsloth: com vocabulário de 248.320 e 16.384
        # tokens, os logits completos seriam 8,1 GB em BF16 (+16,3 GB no upcast fp32
        # da loss, e outro tanto no backward). Como a loss só vale nos turnos do
        # assistente, pedimos ao modelo logits SÓ nas posições com rótulo
        # (logits_to_keep com índices) e calculamos a CE nelas.
        ClasseTrainer = trainer_com_ce_seletiva(Trainer)
    trainer = ClasseTrainer(model=model, args=targs, train_dataset=treino, eval_dataset=valid or None,
                            data_collator=colar, callbacks=[Registro()])
    log(f"Treino: {len(treino)} exemplos, {passos_epoca} passos/época, total {total_passos} passos, "
        f"avaliação/checkpoint a cada {a_cada} passos, warmup {warmup}")
    t0 = time.time()
    torch.cuda.reset_peak_memory_stats() if torch.cuda.is_available() else None
    resultado = trainer.train(resume_from_checkpoint=True if args.retomar else None)
    duracao = time.time() - t0
    met_eval = trainer.evaluate() if valid else {}

    # ------------------------------------------------------------- salvar adaptador
    # save_model roda em TODOS os ranks: com FSDP2 o Trainer junta o state dict
    # completo via accelerator.get_state_dict (operação coletiva; os parâmetros,
    # inclusive os do LoRA, são DTensors fragmentados) e só grava onde
    # args.should_save. Em PeftModel, grava só o adaptador (adapter_config.json +
    # adapter_model.safetensors). O state_dict_type FULL_STATE_DICT vem de
    # accelerate_fsdp2.yaml.
    dir_adapter = saida / "adapter"
    trainer.save_model(str(dir_adapter))
    if trainer.is_world_process_zero():
        for lixo in ("training_args.bin",):
            (dir_adapter / lixo).unlink(missing_ok=True)
        verif = conferir_adaptador(dir_adapter, int(cfg["lora"]["r"]))
        exemplos_proc = (total_passos * bs * ga * world)
        media_tok = est_t["tokens_total_usados"] / max(1, est_t["exemplos_usados"])
        tok_s = exemplos_proc * media_tok / max(1e-9, duracao)
        relatorio = {
            "nome": args.nome, "modo": "smoke" if args.smoke else "carga" if args.carga else "completo",
            "backend": backend, "classe": classe, "duracao_s": round(duracao, 1), "passos": total_passos,
            "metricas_treino": resultado.metrics, "metricas_validacao": met_eval,
            "vram_pico_gib": round(torch.cuda.max_memory_reserved() / 2**30, 2) if torch.cuda.is_available() else None,
            "vram_pico_alocada_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2) if torch.cuda.is_available() else None,
            "tokens_por_segundo_estimado": round(tok_s, 1),
            "horas_por_epoca_estimadas": round(est_t["tokens_total_usados"] / max(1e-9, tok_s) / 3600, 2),
            "lora": lora_info, "adaptador": verif, "ambiente": versoes(),
            "base_revisao": rev_local or None, "dados": dados_info,
        }
        (saida / "relatorio.json").write_text(json.dumps(relatorio, ensure_ascii=False, indent=2, default=str))
        (saida / "ambiente.json").write_text(json.dumps(relatorio["ambiente"], indent=2))
        (dir_adapter / "TREINO.md").write_text(treino_md(cfg, relatorio), encoding="utf-8")
        log(f"Adaptador salvo em {dir_adapter}")
        log(f"Resumo: VRAM pico {relatorio['vram_pico_gib']} GiB, ~{relatorio['tokens_por_segundo_estimado']} tokens/s, "
            f"~{relatorio['horas_por_epoca_estimadas']} h/época, loss de validação {met_eval.get('eval_loss')}")
        if not verif["ok"]:
            log("ERRO: adaptador não passou na conferência para o vLLM (ver relatorio.json)")
            return 1
    arq_log.close()
    return 0


def treino_md(cfg: dict, r: dict) -> str:
    lc, tc = cfg["lora"], cfg["treino"]
    return f"""# Adaptador {r['nome']}

- Modo: {r['modo']} | backend: {r['backend']} ({r['classe']})
- Modelo base: {cfg['modelo'].get('hf_id', 'Qwen/Qwen3.5-9B')} @ {r['base_revisao']}
- Dataset de treino: sha256 {r['dados']['arquivos']['treino']['sha256'][:16]} ({r['dados']['treino']['exemplos_usados']} exemplos)
- Dataset de validação: sha256 {r['dados']['arquivos']['validacao']['sha256'][:16]}
- Chat template: {r['dados']['chat_template']}
- LoRA: r={lc['r']}, alpha={lc['alpha']}, dropout={lc['dropout']}, alvos={', '.join(lc['target_modules'])}
- Otimização: lr={tc['lr']}, {tc['scheduler']}, warmup={tc['warmup_ratio']}, épocas={tc['epocas']},
  lote efetivo={tc['batch_por_gpu']}x{tc['acumulacao']}, {tc['otimizador']}, seed={cfg['experimento']['seed']}
- Passos: {r['passos']} | duração: {r['duracao_s']} s | VRAM pico: {r['vram_pico_gib']} GiB
- Loss de validação: {r['metricas_validacao'].get('eval_loss')}
- Versões: {json.dumps({k: v for k, v in r['ambiente'].items() if v}, ensure_ascii=False)}

Treinado só com dados sintéticos (training/dataset). Antes de servir, rode a
avaliação de eval/ na configuração servida (FP8 por tensor, mesmo template e parser).
"""


if __name__ == "__main__":
    sys.exit(main())
