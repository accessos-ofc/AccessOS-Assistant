#!/usr/bin/env python3
"""Testes offline do train.py (sem GPU, sem torch, sem o tokenizer real).

    python3 training/testes_train.py

Usa um tokenizer de mentira (1 token por caractere) e um chat template
simplificado que reproduz os pontos do chat_template.jinja do Qwen3.5 que o
train.py precisa respeitar:
- a guarda `raise_exception('No user query found in messages.')` quando não há
  mensagem `user` (renderizar só o system ABORTA, como no template real);
- ferramentas dentro do bloco system;
- `<think>\\n\\n</think>\\n\\n` vazio nos turnos do assistente depois da última
  pergunta, com enable_thinking=false;
- tool_calls renderizadas como `<tool_call><function=...>` e resultados como
  `<tool_response>` num turno user.

Precisa de jinja2 (vem com o transformers nas imagens de treino); sem ele, os
testes de template são pulados. A confirmação real é `run_train.sh tokens`.
"""

from __future__ import annotations

import json
import random
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(AQUI / "dataset"))

import train as T  # noqa: E402

try:
    import jinja2
    from jinja2.sandbox import ImmutableSandboxedEnvironment
except Exception:  # pragma: no cover
    jinja2 = None

TEMPLATE = r"""
{%- if tools %}<|im_start|>system
{% if messages[0].role == 'system' %}{{ messages[0].content }}

{% endif %}# Tools
<tools>
{% for t in tools %}{{ t | tojson }}
{% endfor %}</tools><|im_end|>
{% elif messages[0].role == 'system' %}<|im_start|>system
{{ messages[0].content }}<|im_end|>
{% endif %}
{%- set ns = namespace(multi_step_tool=true, last_query_index=messages|length - 1) %}
{%- for message in messages[::-1] %}
{%- set index = (messages|length - 1) - loop.index0 %}
{%- if ns.multi_step_tool and message.role == "user" %}
{%- set content = message.content|trim %}
{%- if not(content.startswith('<tool_response>') and content.endswith('</tool_response>')) %}
{%- set ns.multi_step_tool = false %}
{%- set ns.last_query_index = index %}
{%- endif %}
{%- endif %}
{%- endfor %}
{%- if ns.multi_step_tool %}
{{- raise_exception('No user query found in messages.') }}
{%- endif %}
{%- for message in messages %}
{%- if message.role == 'user' %}<|im_start|>user
{{ message.content }}<|im_end|>
{% elif message.role == 'assistant' %}<|im_start|>assistant
{% if loop.index0 > ns.last_query_index and not enable_thinking %}<think>

</think>

{% endif %}{{ message.content }}
{%- for tc in message.tool_calls or [] %}<tool_call>
<function={{ tc.function.name }}>
{% for k, v in tc.function.arguments.items() %}<parameter={{ k }}>
{{ v }}
</parameter>
{% endfor %}</function>
</tool_call>{% endfor %}<|im_end|>
{% elif message.role == 'tool' %}<|im_start|>user
<tool_response>
{{ message.content }}
</tool_response><|im_end|>
{% endif %}
{%- endfor %}
"""


class TokenizerFalso:
    """1 token por caractere; offsets exatos."""

    pad_token_id = 0
    eos_token_id = 0

    def __init__(self):
        def erro(msg):
            raise jinja2.TemplateError(msg)

        self.env = ImmutableSandboxedEnvironment(trim_blocks=False, lstrip_blocks=False)
        self.env.globals["raise_exception"] = erro

    def apply_chat_template(self, messages, tools=None, chat_template=None, tokenize=False,
                            add_generation_prompt=False, **kw):
        return self.env.from_string(chat_template).render(messages=messages, tools=tools, **kw)

    def __call__(self, texto, add_special_tokens=False, return_offsets_mapping=False):
        r = {"input_ids": [ord(c) for c in texto]}
        if return_offsets_mapping:
            r["offset_mapping"] = [(i, i + 1) for i in range(len(texto))]
        return r

    def decode(self, ids):
        return "".join(chr(i) for i in ids)


def exemplos(n=6):
    import generate as G

    contrato = G.Contrato(G.SHARED_PADRAO)
    part = G.particionar_templates(3407, 0.1)
    out = []
    for i in range(200):
        for status, _nome, dado in G.gerar_exemplo(3407, "train", i, contrato, part, False):
            if status == "ok" and any(m.get("tool_calls") for m in dado["messages"]):
                out.append(dado)
        if len(out) >= n:
            break
    return out


MASC = {"inicio_assistente": "<|im_start|>assistant\n", "fim_turno": "<|im_end|>",
        "ignorar_prefixo_regex": "<think>\\s*</think>\\s*", "marcador_tool_call": "<tool_call>",
        "enable_thinking": False}


@unittest.skipIf(jinja2 is None, "jinja2 ausente")
class TesteRenderizador(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tok = TokenizerFalso()
        cls.exs = exemplos()
        cls.tools = cls.exs[0]["tools"]
        cls.rend = T.Renderizador(cls.tok, TEMPLATE, MASC, cls.tools)

    def test_template_recusa_so_system(self):
        """Reproduz a guarda do template real: renderizar só o system aborta."""
        so_system = {"messages": [self.exs[0]["messages"][0]]}
        with self.assertRaises(jinja2.TemplateError):
            self.rend.texto(so_system, True)

    def test_prefixo_tokens(self):
        for ex in self.exs:
            n = self.rend.prefixo_tokens(ex, True)
            texto = self.rend.texto(ex, True)
            esperado = texto.index("<|im_start|>user")
            self.assertEqual(n, esperado)
            self.assertIn("# Tools", texto[:n])
            self.assertNotIn("<|im_start|>user", texto[:n])

    def test_mascara_so_no_assistente(self):
        for ex in self.exs:
            r = self.rend.exemplo(ex, True)
            texto = r["texto"]
            com_loss = "".join(texto[i] for i, l in enumerate(r["labels"]) if l != -100)
            self.assertNotIn("# Tools", com_loss)
            self.assertNotIn("<tool_response>", com_loss)
            self.assertNotIn("<think>", com_loss)
            self.assertIn("<tool_call>", com_loss)
            final = ex["messages"][-1]["content"]
            self.assertIn(final, com_loss)
            usuario = ex["messages"][1]["content"]
            self.assertNotIn(usuario + "<|im_end|>", com_loss)

    def test_ferramentas_filtradas_por_exemplo(self):
        """Campo `ferramentas` filtra tools.json na ordem canônica; sem ele, lista inteira."""
        import generate as G
        contrato = G.Contrato(G.SHARED_PADRAO)
        rend = T.Renderizador(self.tok, TEMPLATE, MASC, contrato.tools)
        ex = dict(self.exs[0])
        ex.pop("tools", None)
        ex.pop("ferramentas", None)
        inteiro = rend.texto(ex, True)
        for t in contrato.tools:
            self.assertIn(f'"name": "{t["function"]["name"]}"', inteiro)
        nomes = ["consultar_ajuda", "resolver_entidade"] + sorted(
            {tc["function"]["name"] for m in ex["messages"] for tc in m.get("tool_calls") or []})
        ex["ferramentas"] = nomes
        usadas = rend.ferramentas(ex, True)
        self.assertEqual([t["function"]["name"] for t in usadas], [n for n in contrato.nomes if n in set(nomes)])
        filtrado = rend.texto(ex, True)
        self.assertLess(len(filtrado), len(inteiro))
        for n in contrato.nomes:
            (self.assertIn if n in nomes else self.assertNotIn)(f'"name": "{n}"', filtrado)
        # a linha gerada traz o mesmo recorte em `tools` e em `ferramentas`
        for linha in self.exs:
            self.assertEqual([t["function"]["name"] for t in linha["tools"]], linha["ferramentas"])
            self.assertEqual(rend.texto(linha, True), rend.texto({k: v for k, v in linha.items() if k != "tools"}, True))

    def test_preparar_conjunto_descarta_longos(self):
        saida, est = T.preparar_conjunto(self.exs, self.rend, 50, True, "t")
        self.assertEqual(saida, [])
        self.assertEqual(est["descartados_por_tamanho"], len(self.exs))


class TesteAdaptador(unittest.TestCase):
    """conferir_adaptador reprova chaves fora do prefixo model.language_model (no-op no vLLM)."""

    def _adaptador(self, d: Path, prefixo: str):
        (d / "adapter_config.json").write_text(json.dumps({"peft_type": "LORA", "r": 16, "lora_alpha": 32,
                                                           "target_modules": ["q_proj"]}))
        cab = json.dumps({prefixo + "3.self_attn.q_proj.lora_A.weight":
                          {"dtype": "BF16", "shape": [1], "data_offsets": [0, 2]}}).encode()
        (d / "adapter_model.safetensors").write_bytes(struct.pack("<Q", len(cab)) + cab + b"\0\0")

    def setUp(self):
        # safe_open mínimo (só lê os nomes do cabeçalho), caso o pacote não exista.
        try:
            import safetensors  # noqa: F401
        except Exception:
            mod = types.ModuleType("safetensors")

            class _Aberto:
                def __init__(self, caminho, _fw):
                    with open(caminho, "rb") as fh:
                        n = struct.unpack("<Q", fh.read(8))[0]
                        self._k = [k for k in json.loads(fh.read(n)) if k != "__metadata__"]

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def keys(self):
                    return self._k

            mod.safe_open = _Aberto
            sys.modules["safetensors"] = mod

    def test_prefixo_vl_aprovado(self):
        with tempfile.TemporaryDirectory() as t:
            self._adaptador(Path(t), "base_model.model.model.language_model.layers.")
            self.assertTrue(T.conferir_adaptador(Path(t), 16)["ok"])

    def test_prefixo_so_texto_reprovado(self):
        with tempfile.TemporaryDirectory() as t:
            self._adaptador(Path(t), "base_model.model.model.layers.")
            r = T.conferir_adaptador(Path(t), 16)
            self.assertFalse(r["ok"])
            self.assertTrue(any("prefixo" in e for e in r["erros"]))


if __name__ == "__main__":
    random.seed(0)
    unittest.main(verbosity=2)
