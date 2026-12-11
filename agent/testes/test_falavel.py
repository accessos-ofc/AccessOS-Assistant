"""Testes do texto falável (voz, fase 3; docs/PLANO_VOZ_FASE3.md §2 e §7.2).

- casos de ouro de testes/dados/fala_casos.json (o mesmo arquivo vai para o vitest do PWA);
- propriedades: sem URL, sem "Fonte"/"Período", sem dígitos, sem marcação, tamanhos dos
  segmentos (1º <= 120, demais <= 220) e limite total (450 ou o max_chars pedido);
- LGPD: milhares de CPF, CNPJ, RG, cartão, telefone e e-mail aleatórios (fictícios) dentro de
  respostas, e nenhum deles pode ser falado;
- números por extenso, léxico trocado por outro arquivo e nada em log.

Só biblioteca padrão:
    cd agent && python3 -m unittest testes.test_falavel -v
"""

from __future__ import annotations

import json
import random
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from accessos_agente.voz.falavel import (LEXICO_PADRAO, MAX_CHARS, cardinal, falavel,  # noqa: E402
                                         ordinal, texto_falado)

CASOS_ARQ = Path(__file__).resolve().parent / "dados" / "fala_casos.json"
LEX = str(LEXICO_PADRAO)


def _casos() -> list[dict]:
    with open(CASOS_ARQ, encoding="utf-8") as f:
        return json.load(f)["casos"]


def _checar_propriedades(tc: unittest.TestCase, entrada: str, segmentos: list[str], max_chars: int = MAX_CHARS):
    fala = " ".join(segmentos)
    rotulo = entrada[:60]
    tc.assertLessEqual(len(fala), max_chars, rotulo)
    if segmentos:
        tc.assertLessEqual(len(segmentos[0]), 120, rotulo)
    for s in segmentos[1:]:
        tc.assertLessEqual(len(s), 220, rotulo)
    for s in segmentos:
        tc.assertTrue(s.strip(), rotulo)
        tc.assertEqual(s, s.strip(), rotulo)
    tc.assertNotRegex(fala, r"(?i)https?://|www\.", rotulo)
    tc.assertNotRegex(fala, r"\bFontes?\b|Per[íi]odo:", rotulo)
    tc.assertNotRegex(fala, r"\d", rotulo)                     # todo número sai por extenso
    tc.assertNotRegex(fala, r"\d{3}\.\d{3}\.\d{3}-\d{2}", rotulo)
    tc.assertNotRegex(fala, r"[*#`|<>\[\]{}_]|\*\*|→", rotulo)  # nada de marcação
    tc.assertNotRegex(fala, "[-]", rotulo)          # marcadores internos nunca vazam
    tc.assertNotRegex(fala, r"\s[,.;:!?]|[,;]{2}|\.\.", rotulo)
    if fala:
        tc.assertIn(fala[-1], ".!?", rotulo)


class TestCasosDeOuro(unittest.TestCase):
    def test_arquivo_tem_80_casos_ou_mais_com_ids_unicos(self):
        casos = _casos()
        self.assertGreaterEqual(len(casos), 80)
        ids = [c["id"] for c in casos]
        self.assertEqual(len(ids), len(set(ids)))
        for c in casos:
            self.assertEqual(set(c), {"id", "entrada", "esperado"})

    def test_cada_caso(self):
        for c in _casos():
            with self.subTest(c["id"]):
                self.assertEqual(texto_falado(c["entrada"], lexico=LEX), c["esperado"])

    def test_propriedades_dos_casos(self):
        for c in _casos():
            with self.subTest(c["id"]):
                segs = falavel(c["entrada"], lexico=LEX)
                _checar_propriedades(self, c["entrada"], segs)
                self.assertEqual(" ".join(segs), c["esperado"])

    def test_texto_vazio_e_tipos_invalidos(self):
        for entrada in ("", "   ", "\n\n", "Fonte: Cadastro.", "Fontes: Visitantes.\nPeríodo: hoje.", None, 42, b"x"):
            with self.subTest(repr(entrada)):
                self.assertEqual(falavel(entrada), [])  # type: ignore[arg-type]
                self.assertEqual(texto_falado(entrada), "")  # type: ignore[arg-type]


class TestLimiteESegmentos(unittest.TestCase):
    def _resposta_longa(self, rng: random.Random) -> str:
        frases = [
            "Foram {n} acessos na Portaria Social, {m} negados.",
            "A placa {p} passou às {h} na Garagem Térreo.",
            "A ocorrência #{n} foi encerrada em {d}.",
            "O Bloco {l} - {u} tem {k} encomendas aguardando retirada.",
            "Entre {h} e {h2} houve {k} alarmes de porta forçada; nenhum ficou aberto.",
            "A média de ocupação do estacionamento foi de {k},{k2}%.",
        ]
        partes = []
        for _ in range(rng.randint(1, 14)):
            partes.append(rng.choice(frases).format(
                n=rng.randint(0, 25000), m=rng.randint(0, 300), k=rng.randint(0, 99), k2=rng.randint(1, 9),
                p="".join(rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(3)) + str(rng.randint(0, 9))
                + rng.choice("ABCDEFGHJ0123456789") + f"{rng.randint(0, 99):02d}",
                h=f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}",
                h2=f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}",
                d=f"{rng.randint(1, 28):02d}/{rng.randint(1, 12):02d}",
                l=rng.choice("ABCDE"), u=rng.choice(["101", "1203", "804", "2001"])))
        if rng.random() < 0.5:
            itens = "\n".join(f"- {rng.randint(0, 23):02d}:{rng.randint(0, 59):02d} — Portaria {rng.choice('ABC')} "
                              f"({rng.choice(['liberado', 'negado'])})" for _ in range(rng.randint(1, 12)))
            partes.append("Passagens:\n" + itens)
        partes.append("Fonte: Logs de acesso, hoje (03/12), de 00:00 a 16:10.")
        return " ".join(partes[:-2]) + "\n" + "\n".join(partes[-2:])

    def test_limite_e_tamanho_dos_segmentos(self):
        rng = random.Random(3407)
        cortes = 0
        for _ in range(400):
            entrada = self._resposta_longa(rng)
            for max_chars in (MAX_CHARS, 200):
                segs = falavel(entrada, max_chars=max_chars, lexico=LEX)
                _checar_propriedades(self, entrada, segs, max_chars)
                fala = " ".join(segs)
                if fala.endswith("O restante está na tela."):
                    cortes += 1
                    self.assertEqual(fala.count("O restante está na tela."), 1)
        self.assertGreater(cortes, 50)  # o gerador produz respostas acima do limite

    def test_corte_em_fim_de_frase(self):
        entrada = " ".join(f"A Portaria {c} registrou {i} acessos hoje." for i, c in enumerate("ABCDEFGHIJKLMN", 10))
        fala = texto_falado(entrada, lexico=LEX)
        self.assertTrue(fala.endswith(". O restante está na tela."))
        self.assertLessEqual(len(fala), MAX_CHARS)
        for frase in re.split(r"(?<=\.) ", fala)[:-1]:
            self.assertRegex(frase, r"^A Portaria .* acessos hoje\.$")

    def test_primeiro_segmento_curto(self):
        entrada = ("Hoje, até agora, foram registrados 1.250 acessos na Portaria Social, 320 na Portaria de Serviço, "
                   "180 na Garagem Térreo e 95 na Eclusa da Portaria, com 14 negados no total.")
        segs = falavel(entrada, lexico=LEX)
        self.assertGreater(len(segs), 1)
        self.assertLessEqual(len(segs[0]), 120)
        self.assertTrue(segs[0].endswith(","))
        self.assertEqual(" ".join(segs), texto_falado(entrada, lexico=LEX))

    def test_entradas_adversariais_sem_tempo_quadratico(self):
        # 8000 caracteres (o limite de entrada): antes, uma corrida de espaços levava de 4 a 6 s.
        casos = [" " * 7990 + "x", "a" + " " * 7990 + "123.456.789-09", "a" + " " * 7990 + "→",
                 "a" + " " * 7990 + "https://x.invalid", "a" + " " * 7990 + "(", "9" * 7999 + "a", "1 " * 3999 + "a",
                 "12-" * 2666 + "a", "*" * 7999 + "x", "a" * 7999 + "@", "1." * 3999 + "a", "em " * 2600 + "https://x"]
        for entrada in casos:
            with self.subTest(entrada[:12]):
                t0 = time.perf_counter()
                falavel(entrada, lexico=LEX)
                self.assertLess(time.perf_counter() - t0, 1.0)

    def test_segmento_nunca_corta_placa(self):
        entrada = ("Última passagem registrada da placa JBE1R05 em 01/02 às 21:31 em Recepção Torre C (saída liberada), "
                   "com a placa RTA2C45 logo atrás, às 21:33, na mesma recepção.")
        for s in falavel(entrada, lexico=LEX):
            self.assertNotRegex(s, r"^(?:á|bê|cê|dê|é|éfe|gê|agá|i|jota|cá|éle|ême|êne|ó|pê|quê|érre|ésse|tê|u|vê|"
                                   r"dáblio|xis|ípsilon|zê),")


class TestLGPD(unittest.TestCase):
    """Documento, telefone e e-mail nunca são falados (rule 2.2.5). Dados aleatórios e fictícios."""

    def _cpf(self, rng):
        d = [rng.randint(0, 9) for _ in range(11)]
        f = rng.choice(["{0}{1}{2}.{3}{4}{5}.{6}{7}{8}-{9}{10}", "***.{3}{4}{5}.{6}{7}{8}-**",
                        "xxx.{3}{4}{5}.{6}{7}{8}-xx", "{0}{1}{2}{3}{4}{5}{6}{7}{8}{9}{10}",
                        "{0}{1}{2}{3}{4}{5}{6}{7}{8}-{9}{10}", "{0}{1}{2} {3}{4}{5} {6}{7}{8} {9}{10}"])
        return f.format(*d), "doc"

    def _cnpj(self, rng):
        d = [rng.randint(0, 9) for _ in range(14)]
        f = rng.choice(["{0}{1}.{2}{3}{4}.{5}{6}{7}/{8}{9}{10}{11}-{12}{13}", "**.{2}{3}{4}.{5}{6}{7}/****-**",
                        "{0}{1}{2}{3}{4}{5}{6}{7}/{8}{9}{10}{11}-{12}{13}"])
        return f.format(*d), "doc"

    def _rg(self, rng):
        n, m, k, x = rng.randint(1, 99), rng.randint(0, 999), rng.randint(0, 999), rng.choice("0123456789X")
        uf = rng.choice(["SP", "MG", "RJ", "PR"])
        return rng.choice([f"{n}.{m:03d}.{k:03d}-{x}", f"{uf}-{n}.{m:03d}.{k:03d}", f"{n:02d}{m:03d}{k:03d}-{x}"]), "doc"

    def _cartao(self, rng):
        mascarado = "*" * rng.randint(4, 12) + f"{rng.randint(0, 9999):04d}"
        completo = " ".join(f"{rng.randint(1000, 9999)}" for _ in range(4))
        return rng.choice([mascarado, completo]), "doc"

    def _telefone(self, rng):
        ddd, a, b = rng.randint(11, 99), rng.randint(1000, 9999), rng.randint(1000, 9999)
        fixo = rng.randint(2000, 5999)
        if str(fixo)[:2] == str(b)[:2]:  # "2101-2104" sem rótulo de telefone é intervalo, não telefone
            b = (b + 1000) % 9000 + 1000
        nove = rng.choice(["9", ""])
        f = rng.choice(["({ddd}) {n}{a}-{b}", "{ddd} {n}{a}-{b}", "+55 {ddd} {n}{a}{b}", "({ddd}){n}{a}{b}",
                        "({ddd}) 9 {a}-{b}", "0{ddd} 9{a}-{b}", "9{a}-{b}", "9 {a}-{b}", "{fixo}-{b}",
                        "0800 {c} {b}"])
        return f.format(ddd=ddd, n=nove, a=a, b=b, fixo=fixo, c=rng.randint(100, 999)), "contato"

    def _email(self, rng):
        nome = "".join(rng.choice("abcdefghij") for _ in range(rng.randint(3, 10)))
        return f"{nome}.{rng.randint(1, 999)}@exemplo{rng.randint(1, 9)}.com.br", "contato"

    ROTULOS = {"doc": ["CPF", "CNPJ", "RG", "documento", "cartão"], "contato": ["telefone", "celular", "e-mail"]}

    def test_fuzz_nenhum_dado_pessoal_falado(self):
        rng = random.Random(20261211)
        geradores = [self._cpf, self._cnpj, self._rg, self._cartao, self._telefone, self._email]
        for _ in range(3000):
            valor, tipo = rng.choice(geradores)(rng)
            rot = rng.choice(self.ROTULOS[tipo])
            modelo = rng.randrange(4)
            if modelo == 0:
                entrada = f"Ana Ribeiro, {rot} {valor}, entrou às 14:32."
                esperado = "Ana Ribeiro entrou às catorze e trinta e dois. Os detalhes estão na tela."
            elif modelo == 1:
                entrada = f"Cadastro de Bruno Lima ({rot} {valor}) ativo desde 01/12."
                esperado = "Cadastro de Bruno Lima ativo desde primeiro de dezembro. Os detalhes estão na tela."
            elif modelo == 2:
                entrada = f"{rot[0].upper() + rot[1:]}: {valor}."
                esperado = "O documento está na tela." if tipo == "doc" else "O contato está na tela."
            else:
                entrada = f"Encontrei Carla Dias na Torre B.\n- {rot}: {valor}\n- Situação: ativo\nFonte: Cadastro."
                esperado = "Encontrei Carla Dias na Torre bê. Situação: ativo. Os detalhes estão na tela."
            with self.subTest(entrada=entrada):
                segs = falavel(entrada, lexico=LEX)
                fala = " ".join(segs)
                _checar_propriedades(self, entrada, segs)
                if esperado is not None:
                    self.assertEqual(fala, esperado)
                for corrida in re.findall(r"\d{4,}", valor.replace(".", "").replace("-", "")):
                    self.assertNotIn(corrida, fala)
                self.assertNotIn("@", fala)
                # Os números do dado não podem aparecer nem por extenso.
                for grupo in re.findall(r"\d+", valor):
                    if len(grupo) >= 3 and int(grupo) >= 100:
                        self.assertNotRegex(fala.lower(), r"\b" + re.escape(cardinal(int(grupo))) + r"\b")

    def test_aviso_de_documento_so_uma_vez(self):
        fala = texto_falado("CPF: 123.456.789-09.\nRG: 12.345.678-9.\nCNPJ: 12.345.678/0001-90.", lexico=LEX)
        self.assertEqual(fala, "O documento está na tela.")


class TestNumeros(unittest.TestCase):
    def test_cardinais(self):
        casos = {
            0: "zero", 1: "um", 16: "dezesseis", 21: "vinte e um", 100: "cem", 101: "cento e um",
            115: "cento e quinze", 1000: "mil", 1001: "mil e um", 1100: "mil e cem", 1250: "mil duzentos e cinquenta",
            2026: "dois mil e vinte e seis", 19126: "dezenove mil cento e vinte e seis", 1000000: "um milhão",
            1200000: "um milhão e duzentos mil", 1250300: "um milhão duzentos e cinquenta mil e trezentos",
        }
        for n, txt in casos.items():
            with self.subTest(n):
                self.assertEqual(cardinal(n), txt)

    def test_cardinais_femininos(self):
        self.assertEqual(cardinal(1, True), "uma")
        self.assertEqual(cardinal(2, True), "duas")
        self.assertEqual(cardinal(200, True), "duzentas")
        self.assertEqual(cardinal(2000, True), "duas mil")
        self.assertEqual(cardinal(1221, True), "mil duzentas e vinte e uma")

    def test_ordinais(self):
        self.assertEqual(ordinal(1), "primeiro")
        self.assertEqual(ordinal(2, True), "segunda")
        self.assertEqual(ordinal(23), "vigésimo terceiro")
        self.assertEqual(ordinal(101, True), "centésima primeira")


class TestLexicoEPrivacidade(unittest.TestCase):
    def test_lexico_de_outro_arquivo(self):
        with tempfile.TemporaryDirectory() as d:
            lex = json.loads(Path(LEX).read_text(encoding="utf-8"))
            lex["siglas"]["LPR"] = "leitura de placas"
            caminho = Path(d) / "lexico_motor.json"
            caminho.write_text(json.dumps(lex, ensure_ascii=False), encoding="utf-8")
            self.assertEqual(texto_falado("A câmera LPR leu 3 placas.", lexico=str(caminho)),
                             "A câmera leitura de placas leu três placas.")
        self.assertEqual(texto_falado("A câmera LPR leu 3 placas.", lexico=LEX),
                         "A câmera éle pê érre leu três placas.")

    def test_nada_vai_para_o_log(self):
        with self.assertNoLogs(level="DEBUG"):
            for c in _casos():
                falavel(c["entrada"], lexico=LEX)

    def test_so_biblioteca_padrao(self):
        fonte = (Path(LEX).parent / "falavel.py").read_text(encoding="utf-8")
        importados = set(re.findall(r"^(?:from|import)\s+([\w.]+)", fonte, re.M))
        self.assertLessEqual(importados, {"__future__", "json", "os", "re", "functools", "pathlib", "typing"})
        self.assertNotIn("logging", fonte)


if __name__ == "__main__":
    unittest.main()
