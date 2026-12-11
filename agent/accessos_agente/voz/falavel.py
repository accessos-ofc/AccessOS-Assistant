"""Texto falável: a resposta do assistente reescrita para ser ouvida (voz, fase 3).

docs/PLANO_VOZ_FASE3.md §2. A tela continua mostrando a resposta inteira; a fala é uma
conversa curta: sem fontes, períodos, links, ponteiros para a Wiki ou para a tela e sem
documentos, com números, horários, datas e placas por extenso em português do Brasil.

    falavel(texto, max_chars=450) -> list[str]   segmentos para o TTS ([] = TEXTO_VAZIO)
    texto_falado(texto)           -> str         os segmentos juntos (casos de teste, PWA)

Etapas, nesta ordem:
1. Estrutura, linha a linha: blocos de código, tabelas e imagens saem (e o fechamento "Os
   detalhes estão na tela." vai no fim); títulos, citações, réguas, ênfases e emoji perdem a marcação; link vira o
   rótulo; URL sai ("está em <URL>" vira "está no link na tela"; frase que vira toco sai inteira).
2. Fontes: linha "Fonte:", "Fontes:" ou "Período:" (também com marcador de lista) sai; a
   frase "Fonte: ..." no meio da linha sai até o fim da linha; "— período: ..." no fim sai.
3. Wiki e tela: frase (ou oração) com "link/botão da Wiki ... abaixo", "veja na tela" ou
   "abrir tela" sai; "artigo “X” da Wiki" vira "artigo X, da Wiki"; "A > B" e "A → B"
   viram "A, depois B".
4. "hoje (03/12)" vira "hoje"; "ontem (02/12)" vira "ontem".
5. CPF, CNPJ, RG, cartão mascarado, e-mail e telefone (com ou sem DDD, 0800) nunca são falados, nem
   qualquer sequência de 8 dígitos ou mais em grupos (cartão, CEP, protocolo). O trecho sai;
   se a frase fica sem conteúdo, vira "O documento está na tela." (ou "O contato está na
   tela.", para telefone e e-mail), no máximo uma vez cada.
6. Listas: até 3 itens, todos; mais de 3, os 3 primeiros, "e mais N" e "A lista completa
   está na tela."; lista de escolha (pergunta antes ou depois) lê até 5, com "ou". Item com
   mais de 90 caracteres falados é cortado no primeiro campo (vírgula ou travessão).
7. Normalização pt-BR (números, dinheiro, gênero, horários, datas, placas, #, ordinais,
   letras de bloco/torre, unidades, abreviações e o léxico de pronúncia).
8. Fechamento: se algo visível ficou de fora (regras 1, 3, 5 ou listas), uma frase
   "Os detalhes estão na tela." no fim, a não ser que já exista uma frase "... na tela".
9. Limite de max_chars (padrão 450) depois da expansão, cortando em fim de frase e
   terminando com "O restante está na tela."
10. Segmentos: o primeiro com até 120 caracteres (o primeiro som sai cedo), os outros com
   até 220, cortados em fim de frase ou, se preciso, em vírgula.

Só biblioteca padrão. Nunca registra o texto em log.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

LEXICO_PADRAO = Path(__file__).with_name("fala_lexico.json")
MAX_CHARS = 450
MAX_PRIMEIRO = 120
MAX_SEGMENTO = 220
MAX_ITEM = 90
MAX_ENTRADA = 8000

DETALHES = "Os detalhes estão na tela."
RESTANTE = "O restante está na tela."
LISTA_COMPLETA = "A lista completa está na tela."
LINK_WIKI = "O link da Wiki está na tela."
DOCUMENTO = "O documento está na tela."
CONTATO = "O contato está na tela."

# Marcadores internos (área de uso privado do Unicode): nunca chegam à saída.
_M_DOC = "\ue000"        # dado pessoal (documento) removido
_M_CONTATO = "\ue001"    # telefone ou e-mail removido
_SEP_SOLETRA = "\ue010"  # vírgula entre letras e dígitos de uma placa (não é campo de item)

# ---------------------------------------------------------------------------
# Números por extenso
# ---------------------------------------------------------------------------
_UNI_M = ("zero", "um", "dois", "três", "quatro", "cinco", "seis", "sete", "oito", "nove")
_UNI_F = ("zero", "uma", "duas", "três", "quatro", "cinco", "seis", "sete", "oito", "nove")
_DEZ = ("dez", "onze", "doze", "treze", "catorze", "quinze", "dezesseis", "dezessete", "dezoito", "dezenove")
_DEZENAS = ("", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta", "oitenta", "noventa")
_CENT_M = ("", "cento", "duzentos", "trezentos", "quatrocentos", "quinhentos", "seiscentos", "setecentos",
           "oitocentos", "novecentos")
_CENT_F = ("", "cento", "duzentas", "trezentas", "quatrocentas", "quinhentas", "seiscentas", "setecentas",
           "oitocentas", "novecentas")
_MESES = ("", "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
          "outubro", "novembro", "dezembro")
_ORD_UNI = ("", "primeiro", "segundo", "terceiro", "quarto", "quinto", "sexto", "sétimo", "oitavo", "nono")
_ORD_DEZ = ("", "décimo", "vigésimo", "trigésimo", "quadragésimo", "quinquagésimo", "sexagésimo", "septuagésimo",
            "octogésimo", "nonagésimo")
_LETRAS = {
    "A": "á", "B": "bê", "C": "cê", "D": "dê", "E": "é", "F": "éfe", "G": "gê", "H": "agá", "I": "i",
    "J": "jota", "K": "cá", "L": "éle", "M": "ême", "N": "êne", "O": "ó", "P": "pê", "Q": "quê", "R": "érre",
    "S": "ésse", "T": "tê", "U": "u", "V": "vê", "W": "dáblio", "X": "xis", "Y": "ípsilon", "Z": "zê",
}


def _ate_999(n: int, fem: bool) -> str:
    if n == 100:
        return "cem"
    c, r = divmod(n, 100)
    partes = []
    if c:
        partes.append((_CENT_F if fem else _CENT_M)[c])
    if r:
        uni = _UNI_F if fem else _UNI_M
        if r < 10:
            partes.append(uni[r])
        elif r < 20:
            partes.append(_DEZ[r - 10])
        else:
            d, u = divmod(r, 10)
            partes.append(_DEZENAS[d] + (" e " + uni[u] if u else ""))
    return " e ".join(partes)


def cardinal(n: int, fem: bool = False) -> str:
    """Número inteiro >= 0 por extenso ("mil duzentos e cinquenta", "duas mil pessoas")."""
    if n < 0:
        return "menos " + cardinal(-n, fem)
    if n == 0:
        return "zero"
    if n >= 10 ** 12:
        return digitos(str(n))
    grupos = []  # (valor do grupo, texto)
    b, r = divmod(n, 10 ** 9)
    m, r = divmod(r, 10 ** 6)
    k, u = divmod(r, 1000)
    if b:
        grupos.append((b, _ate_999(b, False) + (" bilhão" if b == 1 else " bilhões")))
    if m:
        grupos.append((m, _ate_999(m, False) + (" milhão" if m == 1 else " milhões")))
    if k:
        grupos.append((k, "mil" if k == 1 else _ate_999(k, fem) + " mil"))
    if u:
        grupos.append((u, _ate_999(u, fem)))
    if len(grupos) == 1:
        return grupos[0][1]
    ultimo_valor, ultimo = grupos[-1]
    cabeca = " ".join(t for _, t in grupos[:-1])
    liga = " e " if (ultimo_valor < 100 or ultimo_valor % 100 == 0) else " "
    return cabeca + liga + ultimo


def ordinal(n: int, fem: bool = False) -> str:
    if not 1 <= n <= 199:
        return cardinal(n, fem)
    partes = []
    if n >= 100:
        partes.append("centésimo")
        n -= 100
    d, u = divmod(n, 10)
    if d:
        partes.append(_ORD_DEZ[d])
    if u:
        partes.append(_ORD_UNI[u])
    txt = " ".join(partes)
    if fem:
        txt = " ".join(p[:-1] + "a" for p in txt.split())
    return txt


def digitos(s: str) -> str:
    """Dígito a dígito ("1203" -> "um dois zero três")."""
    return " ".join(_UNI_M[int(c)] for c in s if c.isdigit())


def _par_unidade(s: str) -> str:
    """Número de unidade: 3 dígitos ou menos por extenso; 4 dígitos em dois pares (1203 -> doze zero três)."""
    if len(s) == 4 and s[0] != "0":
        a, b = s[:2], s[2:]
        segundo = ("zero " + _UNI_M[int(b[1])]) if b[0] == "0" else cardinal(int(b))
        return f"{cardinal(int(a))} {segundo}"
    if s.startswith("0") and len(s) > 1:
        return digitos(s)
    return cardinal(int(s))


def _int(s: str) -> int:
    return int(s.replace(".", ""))


# ---------------------------------------------------------------------------
# Gênero: substantivos femininos que pedem "uma", "duas", "duzentas"...
# ---------------------------------------------------------------------------
_FEMININOS = frozenset("""
entrega entregas encomenda encomendas ocorrência ocorrências pessoa pessoas visita visitas vaga vagas hora horas
câmera câmeras camera cameras placa placas passagem passagens reserva reservas porta portas unidade unidades
leitura leituras tentativa tentativas vez vezes área áreas liberada liberadas negada negadas semana semanas
noite noites chamada chamadas tag tags credencial credenciais mensagem mensagens notificação notificações
imagem imagens gravação gravações ronda rondas inscrição inscrições sacola sacolas caixa caixas moradora moradoras
torre torres sala salas casa casas garagem garagens catraca catracas cancela cancelas leitora leitoras
controladora controladoras zona zonas estadia estadias pendência pendências falha falhas queda quedas
alteração alterações anotação anotações entrada entradas saída saídas planta plantas chave chaves linha linhas
página páginas foto fotos solicitação solicitações autorização autorizações permissão permissões regra regras
equipe equipes portaria portarias guarita guaritas viatura viaturas moto motos bicicleta bicicletas
nova novas outra outras última últimas primeira primeiras antiga antigas aberta abertas fechada fechadas
encerrada encerradas ativa ativas
filha filhas senha senhas conta contas rua ruas loja lojas tela telas janela janelas lâmpada lâmpadas
bateria baterias sirene sirenes rede redes lista listas ligação ligações versão versões opção opções
sessão sessões vítima vítimas empresa empresas van vans viagem viagens criança crianças mulher mulheres
funcionária funcionárias cobrança cobranças multa multas licença licenças
ordem ordens informação informações instrução instruções liberação liberações configuração configurações
ação ações operação operações situação situações violação violações resposta respostas pergunta perguntas
consulta consultas busca buscas data datas madrugada madrugadas manhã manhãs tarde tardes região regiões
cidade cidades festa festas reunião reuniões assembleia assembleias obra obras mudança mudanças
rampa rampas escada escadas grade grades cerca cercas parede paredes luz luzes lente lentes tomada tomadas
peça peças carta cartas correspondência correspondências embalagem embalagens retirada retiradas
devolução devoluções biometria biometrias digital digitais face faces conexão conexões interrupção
interrupções escala escalas folga folgas troca trocas denúncia denúncias reclamação reclamações
advertência advertências infração infrações caminhonete caminhonetes carreta carretas ambulância ambulâncias
eclusa eclusas avenida avenidas quadra quadras piscina piscinas academia academias churrasqueira churrasqueiras
ocupada ocupadas reservada reservadas contestada contestadas
""".split())


def _proxima_palavra(resto: str) -> str:
    m = re.match(r"\s+(?:mil\s+)?([^\W\d_][\w-]*)", resto)
    return m.group(1) if m else ""


def _fem_depois(resto: str) -> bool:
    """O número concorda com o substantivo comum seguinte ("2 entregas"); nome próprio ("Catraca 1 Garagem") não."""
    p = _proxima_palavra(resto)
    return bool(p) and p[0].islower() and p in _FEMININOS


_LIGA_DEPOIS_DE_MILHAO = frozenset({"de", "do", "da", "dos", "das", "e", "ou"})


def _cardinal_antes(n: int, resto: str) -> str:
    """Inteiro por extenso que concorda com o que vem depois: "2 entregas" -> "duas"; "2.000.000 pessoas" ->
    "dois milhões de pessoas"."""
    txt = cardinal(n, _fem_depois(resto))
    if n >= 10 ** 6 and n % 10 ** 6 == 0 and n < 10 ** 12:
        m = re.match(r"\s+([^\W\d_][\w-]*)", resto)
        if m and m.group(1)[0].islower() and m.group(1) not in _LIGA_DEPOIS_DE_MILHAO:
            txt += " de"
    return txt


# ---------------------------------------------------------------------------
# Léxico
# ---------------------------------------------------------------------------
@lru_cache(maxsize=8)
def _lexico_de(caminho: str) -> tuple:
    with open(caminho, encoding="utf-8") as f:
        dados = json.load(f)
    siglas = dados.get("siglas") or {}
    abrev = dados.get("abreviacoes") or {}
    unidades = dados.get("unidades") or {}
    re_siglas = None
    if siglas:
        chaves = sorted(siglas, key=len, reverse=True)
        re_siglas = re.compile(r"(?<![\w-])(" + "|".join(re.escape(c) for c in chaves) + r")(?![\w-])")
    re_abrev = None
    if abrev:
        chaves = sorted(abrev, key=len, reverse=True)
        alts = []
        for c in chaves:
            fim = r"" if not c[-1].isalnum() else r"(?!\w)"
            alts.append(re.escape(c) + fim)
        re_abrev = re.compile(r"(?<!\w)(" + "|".join(alts) + r")", re.IGNORECASE)
    abrev_min = {k.lower(): v for k, v in abrev.items()}
    re_unid = None
    if unidades:
        chaves = sorted(unidades, key=len, reverse=True)
        re_unid = re.compile(r"(?<![\w.,])(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d+))?\s?("
                             + "|".join(re.escape(c) for c in chaves) + r")(?![\w²])")
    return siglas, re_siglas, abrev_min, re_abrev, unidades, re_unid


def _lexico(caminho: Optional[str]) -> tuple:
    if not caminho:
        caminho = os.environ.get("FALA_LEXICO") or str(LEXICO_PADRAO)
    return _lexico_de(str(caminho))


# ---------------------------------------------------------------------------
# Expressões regulares
# ---------------------------------------------------------------------------
_RE_CERCA = re.compile(r"^\s*(```|~~~)")
_RE_REGUA = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_RE_TABELA = re.compile(r"^\s*\|.*\|\s*$|^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_RE_TITULO = re.compile(r"^\s{0,3}#{1,6}\s+")
_RE_CITACAO = re.compile(r"^\s*>\s?")
_RE_MARCADOR = re.compile(r"^\s*(?:[-*+•▪◦‣]|\d{1,2}[.)])\s+")
_RE_FONTE_LINHA = re.compile(r"^\s*(?:Fontes?|Per[íi]odo)\s*:", re.IGNORECASE)
# "Fonte:" no meio da linha (depois de ponto, parêntese ou até sem pontuação, como nos itens aninhados
# do historico_placa) apaga até o fim da linha. Só com F maiúsculo, que é como o modelo escreve.
_RE_FONTE_INLINE = re.compile(r"(?:^|(?<=\s))\s*Fontes?:\s.*$")
_RE_FONTE_PARENTESE = re.compile(r"\s*\(\s*Fontes?:[^)]*\)")
_RE_PERIODO_FIM = re.compile(r"\s*[—–-]\s*per[íi]odo:.*$", re.IGNORECASE)
_RE_IMAGEM = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_RE_LINK_MD = re.compile(r"\[([^\]]+)\]\((?:[^()]|\([^)]*\))*\)")
_RE_URL = re.compile(r"(?:(?:^|\s+)(em|no|na|pelo|pela|via|acesse|aqui)\s*:?)?\s*(?:https?://|www\.)[^\s<>()\[\]]+"
                     r"[^\s<>()\[\].,;:!?”\"']", re.IGNORECASE)
# O que a URL vira quando era o complemento ("está em <URL>" -> "está no link na tela").
_URL_TROCA = {"em": "no link na tela", "no": "no link na tela", "na": "no link na tela", "aqui": "no link na tela",
              "pelo": "pelo link na tela", "pela": "pelo link na tela", "via": "pelo link na tela",
              "acesse": "acesse o link na tela"}
_PENDENTES = frozenset({"é", "são", "de", "do", "da", "o", "a", "os", "as", "para", "com", "e", "ou", "no", "na",
                        "pelo", "pela", "número", "seu", "sua", "nº"})
_RE_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\uFE0F\u200D\u20E3]")
_RE_ENFASE = re.compile(r"\*\*|__|~~|`")
_RE_ITALICO_SUB = re.compile(r"(?<![\w_])_(?=\S)([^_\n]+?)(?<=\S)_(?![\w_])")
_RE_ITALICO = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")

_RE_PONTEIRO_WIKI = re.compile(r"\b(?:link|bot[ãa]o)\s+da\s+Wiki\b", re.IGNORECASE)
_RE_ABAIXO = re.compile(r"\babaixo\b", re.IGNORECASE)
# "Veja na tela", "abrir (a) tela" e o rótulo "Abrir tela" apontam para o botão do cartão; o imperativo
# "abra a tela Visitantes" é instrução (regra 6 do prompt) e fica.
_RE_PONTEIRO_TELA = re.compile(r"\bveja\s+na\s+tela\b|\babrir\s+(?:a\s+)?tela\b", re.IGNORECASE)
_RE_ARTIGO_WIKI = re.compile(r"\bartigo\s+[“\"«]([^”\"»]+)[”\"»]\s+da\s+Wiki\b")
_RE_MENU = re.compile(r"\s*(?:→|➔|➜|›)\s*(?=\S)|\s+>\s+(?=[A-ZÀ-Ú])")
_RE_DATA_REDUNDANTE = re.compile(r"\b(hoje|ontem|amanhã)\s*\(\s*\d{1,2}/\d{1,2}(?:/\d{2,4})?\s*\)", re.IGNORECASE)

# Dados pessoais (regra 5).
_D = r"[\d*xX•]"
_PII_DOC = [
    # CNPJ (12.345.678/0001-90, 12345678/0001-90)
    re.compile(r"(?<![\w*])" + _D + r"{2}\.?" + _D + r"{3}\.?" + _D + r"{3}/" + _D + r"{4}-?" + _D + r"{2}(?![\w*])"),
    # CPF (123.456.789-09, 123456789-09)
    re.compile(r"(?<![\w*])" + _D + r"{3}\.?" + _D + r"{3}\.?" + _D + r"{3}-" + _D + r"{2}(?![\w*])"),
    re.compile(r"(?<![\w*.])\d{1,2}\.?\d{3}\.?\d{3}-[\dXx](?![\w*])"),  # RG (12.345.678-9, 12345678-X)
    re.compile(r"(?<![\w-])[A-Z]{2}-?\d{1,2}\.?\d{3}\.?\d{3}(?:-[\dXx])?(?![\w*])"),  # RG com UF: MG-12.345.678
    re.compile(r"(?<!\*)\*{3,}[ .-]?\d+"),  # cartão ou documento mascarado: ****1234
    re.compile(r"(?<![\w/])(?<!\d[.,])\d{11}(?:\d{3})?(?![\w/]|[.,]\d)"),  # CPF ou CNPJ sem pontuação
]
_PII_CONTATO = [
    re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    # Com rótulo de telefone (ou "ligue", "ligou do"), qualquer 8 ou 9 dígitos: "Telefone: 3312-3398" (sem rótulo,
    # parece intervalo). Só o grupo "dado" sai; o rótulo segue a regra dos outros ("O telefone ... foi salvo" fica
    # com "O telefone").
    re.compile(r"(?<!\w)(?:telefone|tel\.?|fone|celular|cel\.?|whats(?:app)?|contato|ligue(?:\s+para)?|ligar\s+para|"
               r"ligou\s+(?:d[oae]|para))(?:\s+(?:n[º°o]\.?|número))?"
               r"\s*:?\s*(?P<dado>(?:9[\s.]?)?\d{4}[\s.-]?\d{4})(?![\w/-]|[.,]\d|\s\d)", re.IGNORECASE),
    # Com DDD: (11) 98765-4321, (11) 9 8765-4321, 011 98765-4321, +55 11 987654321. Nenhum telefone começa logo
    # depois de "dígito + separador": "9545 5592 5415 3760" é cartão (rede de segurança), não "55 92 5415 3760".
    re.compile(r"(?<![\w/])(?<!\d[\s.-])(?:\+?55[\s.-]?)?\(?0?\d{2}\)?[\s.-]?(?:9[\s.-]?)?\d{4}[\s.-]?\d{4}"
               r"(?![\w/]|[\s.-]\d)"),
    # Sem DDD: celular 98765-4321 / 9 8765-4321; fixo 3333-4444 (não "2025-2026" nem "2101-2104": os dois
    # primeiros dígitos iguais dos dois lados são intervalo, não telefone).
    re.compile(r"(?<![\w/.,-])(?<!\d[\s.-])9[\s.]?\d{4}-\d{4}(?![\w/-]|[.,]\d|\s\d)"),
    re.compile(r"(?<![\w/.,-])(?<!\d[\s.-])(?!(\d\d)\d\d-\1)[2-5]\d{3}-\d{4}(?![\w/-]|[.,]\d|\s\d)"),
    re.compile(r"(?<![\w/])(?<!\d[\s.-])0[3589]00[\s.-]?\d{3}[\s.-]?\d{4}(?![\w/]|[\s.-]\d)"),  # 0800 123 4567
]
# Rede de segurança, depois dos contatos: 8 dígitos ou mais em grupos (espaço, ponto, hífen ou barra entre
# eles) são identificador (cartão 1234 5678 9012 3456, RG 12345678-9, CEP, protocolo). Não pega milhar
# ("12.345.678 acessos"), intervalo de anos ou de unidades ("2101-2104"), data nem data ISO.
_PII_RESTO = re.compile(
    r"(?<![\w.,/-])"
    r"(?!\d{1,3}(?:\.\d{3})+(?![ \-/]?\d))"
    r"(?!(?:19|20)\d\d ?[-–/] ?(?:19|20)\d\d(?!\d))"
    r"(?!(\d\d)\d\d ?[-–] ?\1\d\d(?!\d))"
    r"(?!\d{1,2}[./-]\d{1,2}[./-]\d{2,4}(?!\d))"
    r"(?!\d{4}-\d{2}-\d{2}(?!\d))"
    r"\d(?:[ .\-/]?\d){7,}(?![\w]|[.,/-]?\d)")
_ROTULO_PII = (r"(?:(?:o|a|seu|sua|com|e)\s+)?(?:CPF|CNPJ|RG|documento|doc\.?|telefone|tel\.?|celular|cel\.?|fone|"
               r"whats(?:app)?|e-?mail|cartão)(?:\s+(?:n[º°o]\.?|número))?\s*(?::|é|=)?\s*")
_RE_ROTULO_ANTES = re.compile(r"(?:\s*[,(]\s*|\s+|^)" + _ROTULO_PII + r"$", re.IGNORECASE)

# Normalização.
_RE_DINHEIRO = re.compile(r"R\$\s?(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?(?!\d)")
_RE_PLACA = re.compile(r"(?<![\w-])([A-Z]{3})-?(\d[A-Z0-9]\d{2})(?![\w-])")
_RE_PLACA_MIN = re.compile(r"(\bplacas?\s+)([a-zA-Z]{3})-?(\d[a-zA-Z0-9]\d{2})(?![\w-])", re.IGNORECASE)
_RE_LETRA_NUM = re.compile(r"(?<![\w-])([A-Z])(\d{1,3})(?![\w-])")
_LUGAR = (r"(?:[Bb]loco|[Tt]orre|[Qq]uadra|[Pp]rédio|[Ee]difício|[Aa]la|[Cc]asa|[Ll]ote|[Ss]etor|[Gg]alpão|[Pp]avilhão|"
          r"[Pp]ortão|[Pp]ortaria|[Gg]uarita|[Gg]aragem|[Ee]ntrada|[Ss]aída|[Ss]ubsolo|[Áá]rea|[Pp]avimento|[Aa]ndar|"
          r"[Vv]aga|[Ss]ala|[Dd]oca|[Cc]ancela|[Cc]atraca|[Ee]levador|[Ee]scada|[Hh]all|[Rr]ua|[Ll]ado|[Zz]ona|"
          r"[Pp]ista|[Rr]ampa|[Ee]clusa|[Ll]eitora|[Cc]âmera|[Cc]amera|[Tt]erminal|[Pp]iso|[Nn]úcleo|[Mm]ódulo)")
_RE_BLOCO_UNIDADE = re.compile(r"\b(" + _LUGAR + r")\s+([A-Z]|\d{1,2})\s*[-–]\s*(\d{2,4})\b")
_RE_UNIDADE_NUM = re.compile(r"\b([Aa]partamento|[Uu]nidade|[Ss]ala|[Cc]asa|[Ll]oja|[Ll]ote)(\s*:?\s+)(\d{2,4})\b")
_RE_LUGAR_LETRA = re.compile(r"\b(" + _LUGAR + r")\s+([A-Z])(?![\w-])")
_RE_HASH_TITULO = re.compile(r"#\s?(\d+)\s+[“\"«]([^”\"»]+)[”\"»](?=\s+[a-zà-ú])")
_RE_HASH = re.compile(r"#\s?(\d+)(\s+(?=[“\"«A-ZÀ-Ú(]))?")
# Data: "11/12", "1/12", "11/12/2026", "1/2/2026". Sem ano, o mês tem 2 dígitos ("24/7" e "1/3" não são datas).
_RE_DATA_ANO = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?![\d/])")
_RE_DATA = re.compile(r"(?<![\d/])(\d{1,2})/(\d{2})(?![\d/])")
# O que sobra de "N/M" é uma razão ("3/5 câmeras" -> "três de cinco câmeras"); "24/7" é "vinte e quatro por sete".
_RE_BARRA_NUM = re.compile(r"(?<![\w/.,])(\d+)/(\d+)(?![\w/]|[.,]\d)")
_RE_DATA_ISO = re.compile(r"(?<![\d-])(\d{4})-(\d{2})-(\d{2})(?![\d-])")
_RE_INTERVALO = re.compile(r"(?<=\d) ?[-–] ?(?=\d)")
# "3x" e "1x" (vezes); "4x4" e "1920x1080" ficam.
_RE_VEZES = re.compile(r"(?<![\w.,])(\d{1,3})x(?!\w)")
_RE_HORA_TXT = r"(\d{1,2}):(\d{2})(?!\d|:\d)"
_RE_DATA_HORA = re.compile(r"(?<![\d/])(\d{2}/\d{2}(?:/\d{4})?)\s+(?:às\s+)?(?=\d{1,2}:\d{2}(?!\d)(?!\s*[–-]\s*\d))")
# "10:00-12:00" (com "de"/"das" antes, que a faixa já diz: "das dez ao meio-dia", não "das das").
_RE_FAIXA_TRACO = re.compile(r"(?:\b([Dd]e|[Dd]as)\s+)?(?<![\d:])(?:(\d{2}/\d{2}(?:/\d{4})?)\s+)?"
                             r"(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})(?![\d:])")
_RE_FAIXA = re.compile(r"\b([Dd]e|[Dd]as|[Ee]ntre)\s+(?:as\s+)?" + _RE_HORA_TXT + r"\s+(a|às|até|e)\s+(?:as\s+)?" + _RE_HORA_TXT)
_RE_FAIXA_H = re.compile(r"\b([Dd]e|[Dd]as)\s+(\d{1,2})h(?:(\d{2})(?:min)?)?\s+(a|às|até)\s+(\d{1,2})h"
                         r"(?:(\d{2})(?:min)?)?(?!\w)")
_RE_DESDE_HORA = re.compile(r"\b([Dd]esde|[Aa]té|[Aa]pós)\s+(?=\d{1,2}(?::\d{2}|h)(?!\d))")
_RE_A_PARTIR_HORA = re.compile(r"\b([Aa]\s+partir\s+)de\s+(?=\d{1,2}(?::\d{2}|h)(?!\d))")
_RE_REL_HORA = re.compile(r"\b(hoje|ontem|amanhã)\s+(?=\d{1,2}:\d{2}(?!\d))", re.IGNORECASE)
_RE_HORA_PREP = re.compile(r"(?:\b([Àà]s|[Aa]s|[Dd]as|[Àà]|[Aa]o)\s+)?(?<![\d:])" + _RE_HORA_TXT)
_RE_HORA_H = re.compile(r"(?:\b([Àà]s|[Aa]s|[Dd]as)\s+)?(?<![\w:])(\d{1,2})h(?:(\d{2})(?:min)?)?(?!\w)")
_RE_PORCENTO = re.compile(r"(?<![\d,.])(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d+))?\s?%")
_RE_ORDINAL = re.compile(r"(?<![\w.])(\d{1,3})\s?([ºª°])(?![\w])")
_RE_DECIMAL = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+),(\d+)(?![\d,])")
_RE_NUM_DE_NUM = re.compile(r"(?<![\w.,/:])(\d+)\s+de\s+(\d+)(?=\s+([^\W\d_][\w-]*))")
_RE_MILHAR = re.compile(r"(?<![\w.,])(\d{1,3}(?:\.\d{3})+)(?![\w]|[.,]\d)")
_RE_NEGATIVO = re.compile(r"(?<![\w-])-(\d+)(?![\w])")
_RE_INTEIRO = re.compile(r"\d+")


def _soletrar_placa(letras: str, resto: str) -> str:
    partes = [_LETRAS[c] for c in letras.upper()]
    for c in resto.upper():
        partes.append(_UNI_M[int(c)] if c.isdigit() else _LETRAS[c])
    return _SEP_SOLETRA.join(partes)


def _hora_base(h: int) -> str:
    if h == 0:
        return "meia-noite"
    if h == 12:
        return "meio-dia"
    return cardinal(h, fem=True)


def _hora(h: int, m: int, faixa: bool = False) -> str:
    base = _hora_base(h)
    if m:
        return f"{base} e {cardinal(m)}"
    if h in (0, 12) or faixa:
        return base
    return "uma hora" if h == 1 else f"{base} horas"


def _artigo(prep: str, h: int) -> str:
    """Ajusta 'às', 'as', 'das', 'à', 'ao' ao gênero e número da hora."""
    if not prep:
        return ""
    p = prep.lower()
    maiusc = prep[0].isupper()
    if h == 12:
        novo = {"às": "ao", "as": "o", "das": "do", "à": "ao", "ao": "ao"}.get(p, p)
    elif h in (0, 1):
        novo = {"às": "à", "as": "a", "das": "da", "à": "à", "ao": "à"}.get(p, p)
    else:
        novo = {"às": "às", "as": "as", "das": "das", "à": "às", "ao": "às"}.get(p, p)
    return (novo[0].upper() + novo[1:]) if maiusc else novo


def _hora_valida(h: str, m: str) -> bool:
    return int(h) <= 23 and int(m) <= 59


def _data(d: str, m: str, a: Optional[str]) -> Optional[str]:
    dia, mes = int(d), int(m)
    if not (1 <= dia <= 31 and 1 <= mes <= 12):
        return None
    txt = f"{'primeiro' if dia == 1 else cardinal(dia)} de {_MESES[mes]}"
    if a:
        ano = int(a)
        if len(a) == 2:
            ano += 2000
        txt += f" de {cardinal(ano)}"
    return txt


def _cap(s: str) -> str:
    for i, c in enumerate(s):
        if c.isalpha():
            return s[:i] + c.upper() + s[i + 1:]
    return s


def normalizar(t: str, lexico: Optional[str] = None) -> str:
    """Expande números, horários, datas, placas, siglas e abreviações de um trecho já limpo."""
    siglas, re_siglas, abrev, re_abrev, unidades, re_unid = _lexico(lexico)

    # Abreviações (antes de tudo: "nº 5", "máx. 60 km/h", "apto 101").
    if re_abrev is not None:
        def _abrev(m: re.Match) -> str:
            orig = m.group(1)
            novo = abrev.get(orig.lower(), orig)
            if orig[0].isupper():
                novo = novo[0].upper() + novo[1:]
            depois = m.string[m.end():]
            fim_de_frase = not depois.strip() or (orig.lower() == "etc." and re.match(r"\s+[A-ZÀ-Ú]", depois))
            if orig.endswith(".") and fim_de_frase:
                novo += "."
            return novo
        t = re_abrev.sub(_abrev, t)
    t = re.sub(r"\be/ou\b", "ou", t)
    t = re.sub(r"\bv(\d{1,3})\b", r"versão \1", t)

    # Dinheiro.
    def _dinheiro(m: re.Match) -> str:
        reais = _int(m.group(1))
        cent = int((m.group(2) or "0").ljust(2, "0"))
        partes = []
        if reais:
            de = " de" if reais >= 10 ** 6 and reais % 10 ** 6 == 0 else ""
            partes.append(f"{cardinal(reais)}{de} {'real' if reais == 1 else 'reais'}")
        if cent:
            partes.append(f"{cardinal(cent)} {'centavo' if cent == 1 else 'centavos'}")
        return " e ".join(partes) if partes else "zero real"
    t = _RE_DINHEIRO.sub(_dinheiro, t)

    # Placas, letra mais número (G2), bloco/torre com número de unidade.
    t = _RE_PLACA_MIN.sub(lambda m: m.group(1) + _soletrar_placa(m.group(2), m.group(3)), t)
    t = _RE_PLACA.sub(lambda m: _soletrar_placa(m.group(1), m.group(2)), t)
    t = _RE_LETRA_NUM.sub(lambda m: f"{_LETRAS[m.group(1)]} {cardinal(int(m.group(2)))}", t)
    t = _RE_BLOCO_UNIDADE.sub(lambda m: f"{m.group(1)} {m.group(2)}, {_par_unidade(m.group(3))}", t)
    t = _RE_UNIDADE_NUM.sub(lambda m: f"{m.group(1)}{m.group(2)}{_par_unidade(m.group(3))}", t)

    # Número de registro ("#7862 “Título” foi encerrada" -> "número ..., Título, foi encerrada").
    t = _RE_HASH_TITULO.sub(lambda m: f"número {cardinal(int(m.group(1)))}, {m.group(2)},", t)
    t = _RE_HASH.sub(lambda m: f"número {cardinal(int(m.group(1)))}" + (", " if m.group(2) else ""), t)

    # Datas e horários.
    t = _RE_REL_HORA.sub(lambda m: m.group(1) + " às ", t)
    t = _RE_DESDE_HORA.sub(lambda m: m.group(1) + " as ", t)
    t = _RE_A_PARTIR_HORA.sub(lambda m: m.group(1) + "das ", t)
    t = _RE_DATA_HORA.sub(lambda m: m.group(1) + " às ", t)

    def _faixa(m: re.Match) -> str:
        prep, h1, m1, liga, h2, m2 = m.groups()
        if not (_hora_valida(h1, m1) and _hora_valida(h2, m2)):
            return m.group(0)
        a, b = int(h1), int(h2)
        maiusc = prep[0].isupper()
        if prep.lower() == "entre":
            ini = f"{prep} {_artigo('as', a)} {_hora(a, int(m1), True)}"
            return f"{ini} e {_artigo('as', b)} {_hora(b, int(m2), True)}"
        ini = _artigo("Das" if maiusc else "das", a)
        fim = f"até {_artigo('as', b)}" if liga == "até" else _artigo("às", b)
        return f"{ini} {_hora(a, int(m1), True)} {fim} {_hora(b, int(m2), True)}"
    t = _RE_FAIXA.sub(_faixa, t)

    def _faixa_traco(m: re.Match) -> str:
        prep, data, h1, m1, h2, m2 = m.groups()
        if not (_hora_valida(h1, m1) and _hora_valida(h2, m2)):
            return m.group(0)
        a, b = int(h1), int(h2)
        ini = _artigo("Das" if prep and prep[0].isupper() and not data else "das", a)
        txt = f"{ini} {_hora(a, int(m1), True)} {_artigo('às', b)} {_hora(b, int(m2), True)}"
        if data:
            return f"{prep} {data}, {txt}" if prep else f"{data}, {txt}"
        return txt
    t = _RE_FAIXA_TRACO.sub(_faixa_traco, t)

    def _faixa_h(m: re.Match) -> str:
        prep, h1, m1, liga, h2, m2 = m.groups()
        m1, m2 = m1 or "00", m2 or "00"
        if not (_hora_valida(h1, m1) and _hora_valida(h2, m2)):
            return m.group(0)
        a, b = int(h1), int(h2)
        ini = _artigo("Das" if prep[0].isupper() else "das", a)
        fim = f"até {_artigo('as', b)}" if liga == "até" else _artigo("às", b)
        return f"{ini} {_hora(a, int(m1), True)} {fim} {_hora(b, int(m2), True)}"
    t = _RE_FAIXA_H.sub(_faixa_h, t)

    def _data_sub(m: re.Match) -> str:
        txt = _data(m.group(1), m.group(2), m.group(3) if m.re is _RE_DATA_ANO else None)
        return txt if txt else m.group(0)
    t = _RE_DATA_ISO.sub(lambda m: _data(m.group(3), m.group(2), m.group(1)) or m.group(0), t)
    t = _RE_DATA_ANO.sub(_data_sub, t)
    t = _RE_DATA.sub(_data_sub, t)

    def _hora_sub(m: re.Match) -> str:
        prep, h, mi = m.group(1), m.group(2), m.group(3)
        if not _hora_valida(h, mi):
            return m.group(0)
        hh = int(h)
        art = _artigo(prep, hh) if prep else ""
        return (art + " " if art else "") + _hora(hh, int(mi))
    t = _RE_HORA_PREP.sub(_hora_sub, t)

    def _hora_h(m: re.Match) -> str:
        prep, h, mi = m.group(1), m.group(2), m.group(3) or "00"
        hh = int(h)
        if hh > 23 or int(mi) > 59:
            if m.group(3):
                return m.group(0)
            return (prep + " " if prep else "") + f"{cardinal(hh, fem=True)} horas"
        art = _artigo(prep, hh) if prep else ""
        return (art + " " if art else "") + _hora(hh, int(mi))
    t = _RE_HORA_H.sub(_hora_h, t)

    # Porcentagem, ordinais, números negativos.
    def _porcento(m: re.Match) -> str:
        inteiro = cardinal(_int(m.group(1)))
        if m.group(2):
            dec = m.group(2)
            dec_txt = digitos(dec) if dec.startswith("0") else cardinal(int(dec))
            return f"{inteiro} vírgula {dec_txt} por cento"
        return f"{inteiro} por cento"
    t = _RE_PORCENTO.sub(_porcento, t)
    t = _RE_ORDINAL.sub(lambda m: ordinal(int(m.group(1)), fem=(m.group(2) == "ª")), t)
    t = _RE_VEZES.sub(lambda m: f"{cardinal(int(m.group(1)), True)} {'vez' if int(m.group(1)) == 1 else 'vezes'}", t)
    t = _RE_NEGATIVO.sub(lambda m: "menos " + cardinal(int(m.group(1))), t)
    # Intervalo de números ("2025-2026", "101-104"): "a".
    t = _RE_INTERVALO.sub(" a ", t)

    # Número com unidade (km/h, min, kg...), decimal com vírgula.
    if re_unid is not None:
        def _num_unid(m: re.Match) -> str:
            sing, plur, gen = unidades[m.group(3)]
            fem = gen == "f"
            n = _int(m.group(1))
            if m.group(2):
                dec = m.group(2)
                dec_txt = digitos(dec) if dec.startswith("0") else cardinal(int(dec))
                return f"{cardinal(n, fem)} vírgula {dec_txt} {plur}"
            return f"{cardinal(n, fem)} {sing if n == 1 else plur}"
        t = re_unid.sub(_num_unid, t)

    def _decimal(m: re.Match) -> str:
        dec = m.group(2)
        dec_txt = digitos(dec) if dec.startswith("0") else cardinal(int(dec))
        return f"{cardinal(_int(m.group(1)))} vírgula {dec_txt}"
    t = _RE_DECIMAL.sub(_decimal, t)

    t = _RE_BARRA_NUM.sub(lambda m: f"{m.group(1)} {'por' if (m.group(1), m.group(2)) == ('24', '7') else 'de'} "
                                    f"{m.group(2)}", t)

    # "2 de 5 câmeras": os dois números concordam com o substantivo.
    def _num_de_num(m: re.Match) -> str:
        nome = m.group(3) or ""
        fem = bool(nome) and nome[0].islower() and nome in _FEMININOS
        return f"{cardinal(int(m.group(1)), fem)} de {m.group(2)}"
    t = _RE_NUM_DE_NUM.sub(_num_de_num, t)

    # Milhares com ponto e inteiros, com concordância de gênero pela palavra seguinte.
    t = _RE_MILHAR.sub(lambda m: _cardinal_antes(_int(m.group(1)), m.string[m.end():]), t)
    # Ponto entre dígitos que não é milhar ("versão 2.0", "1.2.3"): "ponto".
    t = re.sub(r"(?<=\d)\.(?=\d)", " ponto ", t)
    t = re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", t)
    t = _RE_INTEIRO.sub(lambda m: _cardinal_antes(int(m.group(0)), m.string[m.end():]) if len(m.group(0)) <= 12
                        else digitos(m.group(0)), t)

    # Letra única depois de nome de lugar ("bloco B", "torre A", "portão C").
    t = _RE_LUGAR_LETRA.sub(lambda m: f"{m.group(1)} {_LETRAS[m.group(2)]}", t)

    # Léxico de pronúncia.
    if re_siglas is not None:
        t = re_siglas.sub(lambda m: siglas[m.group(1)], t)
    return t


# ---------------------------------------------------------------------------
# Limpeza de um trecho (linha ou item) antes da normalização
# ---------------------------------------------------------------------------
class _Estado:
    def __init__(self) -> None:
        self.motivos: set[str] = set()   # "visivel" (regras 1, 5, listas) ou "wiki" (regra 3, link da Wiki)
        self.doc_falado = False
        self.contato_falado = False


def _trocar_pii(linha: str, regex: re.Pattern, marcador: str) -> str:
    saida = ""
    while True:
        m = regex.search(linha)
        if not m:
            return saida + linha
        ini, fim = (m.span("dado") if "dado" in regex.groupindex else m.span())
        antes, depois = linha[:ini], linha[fim:]
        abre = ""
        rot = _RE_ROTULO_ANTES.search(antes)
        # O rótulo ("CPF", "telefone") só sai junto com o dado quando é um aposto (", CPF X," ou "(CPF X)"),
        # quando vem com dois-pontos ("CPF: X") ou abre a frase. "Cartão ****1234 bloqueado" e "pelo
        # documento X" mantêm o rótulo.
        if rot:
            previo = antes[:rot.start()].rstrip()
            if not (rot.group(0).lstrip()[:1] in ",(" or re.search(r"(?::|é|=)\s*$", rot.group(0))
                    or ((not previo or previo[-1] in ".!?;:") and re.match(r"\s*(?:[,;.)!?]|$)", depois))):
                rot = None
        if rot:
            sep = rot.group(0).lstrip()[:1]
            abre = sep if sep in ",(" else ""
            antes = antes[:rot.start()]
        else:
            sep = re.search(r"\s*([,(])\s*$", antes)
            if sep:
                abre = sep.group(1)
                antes = antes[:sep.start()]
        fecha = re.match(r"\s*([,)])", depois)
        if fecha and ((abre == "(" and fecha.group(1) == ")") or (abre == "," and fecha.group(1) == ",")
                      or (not abre and fecha.group(1) == "," and not antes.strip())):
            depois = depois[fecha.end():]
        saida += antes.rstrip() + " " + marcador
        linha = depois


def _remover_pii(linha: str) -> str:
    """Troca documento, telefone e e-mail (com o rótulo colado antes) por um marcador."""
    for r in _PII_DOC:
        linha = _trocar_pii(linha, r, _M_DOC)
    for r in _PII_CONTATO:
        linha = _trocar_pii(linha, r, _M_CONTATO)
    return _trocar_pii(linha, _PII_RESTO, _M_DOC)


def _url_some(m: re.Match) -> str:
    """A URL sai com a preposição; "acesse" é verbo e fica."""
    prep = m.group(1)
    return m.group(0)[:m.end(1) - m.start()] if prep and prep.lower() == "acesse" else ""


def _url_troca(m: re.Match) -> str:
    """'em <URL>' -> 'no link na tela'; sem preposição, a URL só sai."""
    prep = m.group(1)
    if not prep:
        return ""
    novo = _URL_TROCA[prep.lower()]
    return m.group(0)[:m.start(1) - m.start()] + (_cap(novo) if prep[0].isupper() else novo)


def _frase_sem_url(frase: str) -> Optional[str]:
    """Frase com URL: "O manual está em <URL>." -> "O manual está no link na tela."; um toco ("Mais detalhes
    em <URL>.", "O endereço é <URL>.", "Link: <URL>") sai inteiro (None)."""
    sem = _RE_URL.sub(_url_some, frase)
    if sem == frase:
        return frase
    palavras = re.findall(r"[^\W\d_]+", sem.lower())
    corpo = sem.rstrip(" .!?")
    if len(palavras) < 3 or corpo.endswith(":") or (corpo[-1:].isalpha() and palavras[-1] in _PENDENTES):
        return None
    return _RE_URL.sub(_url_troca, frase)


def _limpar_markdown(linha: str, est: _Estado) -> str:
    if _RE_IMAGEM.search(linha):
        linha = _RE_IMAGEM.sub("", linha)
        est.motivos.add("visivel")
    linha = _RE_LINK_MD.sub(r"\1", linha)
    if _RE_URL.search(linha):
        est.motivos.add("visivel")
        restam = []
        for frase in _frases(linha):
            nova = _frase_sem_url(frase)
            if nova is not None:
                restam.append(nova)
        linha = " ".join(restam)
    linha = _RE_EMOJI.sub("", linha)
    linha = _RE_ENFASE.sub("", linha)
    linha = _RE_ITALICO.sub(r"\1", linha)
    linha = _RE_ITALICO_SUB.sub(r"\1", linha)
    return linha


_RE_FIM_FRASE = re.compile(r"(?<=[.!?])\s+")


def _frases(texto: str) -> list[str]:
    return [f for f in _RE_FIM_FRASE.split(texto.strip()) if f.strip()]


def _sem_ponteiros(linha: str, est: _Estado) -> str:
    """Tira frases ou orações que apontam para o botão/link da Wiki ou para outra tela."""
    saida = []
    for frase in _frases(linha):
        wiki = _RE_PONTEIRO_WIKI.search(frase) and _RE_ABAIXO.search(frase)
        tela = _RE_PONTEIRO_TELA.search(frase)
        if not (wiki or tela):
            saida.append(frase)
            continue
        est.motivos.add("wiki" if wiki and not tela else "visivel")
        # Tenta manter as orações sem o ponteiro ("...; o link da Wiki aparece abaixo.").
        fim = frase[-1] if frase[-1] in ".!?" else "."
        oracoes = re.split(r"\s*;\s*|,\s+(?=ou\s|e\s|mas\s)", frase.rstrip(".!? "))
        restam = [o for o in oracoes
                  if not ((_RE_PONTEIRO_WIKI.search(o) and _RE_ABAIXO.search(o)) or _RE_PONTEIRO_TELA.search(o))]
        if restam and len(restam) < len(oracoes):
            txt = "; ".join(restam)
            txt = re.sub(r"^(?:ou|e|mas)\s+", "", txt)
            saida.append(_cap(txt) + fim)
    return " ".join(saida)


def _limpar_linha(linha: str, est: _Estado) -> str:
    """Regras 1 a 5 numa linha (sem o marcador de lista). Pode devolver vazio."""
    linha = _remover_pii(linha)
    linha = _limpar_markdown(linha, est)
    if _RE_FONTE_LINHA.match(linha):
        return ""
    linha = _RE_FONTE_PARENTESE.sub("", linha)
    linha = _RE_FONTE_INLINE.sub("", linha)
    linha = _RE_PERIODO_FIM.sub("", linha)
    linha = _RE_ARTIGO_WIKI.sub(r"artigo \1, da Wiki", linha)
    linha = _sem_ponteiros(linha, est)
    linha = _RE_MENU.sub(", depois ", linha)
    linha = _RE_DATA_REDUNDANTE.sub(r"\1", linha)
    return linha.strip()


def _pontuar(t: str) -> str:
    """Pontuação para a fala: parênteses, travessões e aspas viram pausas; sobras saem."""
    t = t.replace("…", ".").replace("...", ".")
    t = re.sub(r"\s*\(\s*", ", ", t)
    t = re.sub(r"\s*\)\s*", ", ", t)
    t = re.sub(r"\s*[—–]\s*", ", ", t)
    t = re.sub(r"\s+-\s+", ", ", t)
    t = re.sub(r"\s*·\s*", ", ", t)
    t = re.sub(r"[“”\"«»]", "", t)
    t = re.sub(r"(?<!\w)[‘’']|[‘’'](?!\w)", "", t)
    t = re.sub(r"(?<=[^\W\d_])/(?=[^\W\d_])", " ou ", t)
    t = re.sub(r"(?<=\w)_(?=\w)", " ", t)
    t = t.replace("&", " e ").replace("|", ", ")
    t = re.sub(r"[*#<>\[\]{}~^=\\]", " ", t)
    t = re.sub(r"\s+", " ", t)
    # Pontuação repetida ou solta.
    for _ in range(3):
        t = re.sub(r"\s+([,.;:!?])", r"\1", t)
        t = re.sub(r",\s*([,.;:!?])", r"\1", t)
        t = re.sub(r"[;:]\s*([.,;:])", r"\1", t)
        t = re.sub(r"\.\s*\.", ".", t)
        t = re.sub(r"([!?])\s*\.", r"\1", t)
        t = re.sub(r"([.!?])\s*,", r"\1", t)
    t = re.sub(r"^[\s,;:.]+", "", t)
    t = re.sub(r"[\s,;:]+$", "", t)
    t = re.sub(r"([,;:])(?=\S)", r"\1 ", t)
    return t.strip()


def _vazia(frase: str) -> bool:
    """Frase que ficou sem conteúdo depois de tirar o dado pessoal ("O CPF dela é .")."""
    palavras = re.findall(r"[^\W\d_]+", frase.lower())
    if len(palavras) < 2:
        return True
    pendentes = _PENDENTES
    corpo = re.sub(r"[\s.,;:!?]+$", "", frase)
    if re.search(r":$", corpo.strip()):
        return True
    return palavras[-1] in pendentes


# Preposição que ficaria solta no meio da frase sem o dado ("ligou do <telefone> às 10:15" -> "ligou às ...").
_RE_PREP_ANTES_PII = re.compile(r"\b(?:do|da|de|pelo|pela|para|no|na|ao|com)\s+([\ue000\ue001])(?=[\s,]*[^\W\d_])")


def _resolver_pii(frase: str, est: _Estado) -> Optional[str]:
    """Tira os marcadores de dado pessoal; frase sem conteúdo vira o aviso (uma vez de cada)."""
    tem_doc, tem_cont = _M_DOC in frase, _M_CONTATO in frase
    if not (tem_doc or tem_cont):
        return frase
    est.motivos.add("visivel")
    frase = _RE_PREP_ANTES_PII.sub(r"\1", frase)
    limpa = _pontuar(frase.replace(_M_DOC, " ").replace(_M_CONTATO, " "))
    rotulo_solto = re.search(r"(?:[:=]|\b(?:é|são)\b)\s*(?:[\ue000\ue001]\s*)+[.!?;]?\s*$", frase)
    if limpa and not rotulo_solto and not _vazia(limpa):
        if limpa[-1] not in ".!?":
            limpa += "."
        return limpa
    if tem_doc and not est.doc_falado:
        est.doc_falado = True
        return DOCUMENTO
    if tem_cont and not tem_doc and not est.contato_falado:
        est.contato_falado = True
        return CONTATO
    return None


# ---------------------------------------------------------------------------
# Estrutura: parágrafos, listas, tabelas
# ---------------------------------------------------------------------------
# Hora no início do item, com travessão ("14:32 — Fulano") ou já seguida de palavra ("21:00 entrega: ...").
_RE_HORA_INICIO = re.compile(r"^(?:(\d{2}/\d{2}(?:/\d{4})?)\s+(?:às\s+)?)?(\d{1,2}:\d{2})"
                             r"(?:\s*[—–-]\s*(?!\d{1,2}:\d{2})|\s+(?=[^\W\d_]))")
_RE_DATA_INICIO = re.compile(r"^(\d{2}/\d{2}(?:/\d{4})?)\s*[—–-]\s*")
_RE_CONTINUA = re.compile(r"^(?:\.\.\.|…)\s*mais\s+(.*)$", re.IGNORECASE)
_RE_RODAPE_LISTA = re.compile(r"^(?:Mostrando\b|São\s+\d|Lista parcial\b|Outr[oa]s\s+\d|.*\b(?:demais|restantes?|"
                              r"lista completa)\b.*\bna tela\b)", re.IGNORECASE)
_RE_NUM_SOLTO = re.compile(r"(?<![\w/:.,])(\d{1,3}(?:\.\d{3})+|\d+)(?![\w/:]|[.,]\d)")


def _preparar_item(raw: str) -> tuple[str, bool]:
    """Item cru -> texto para normalizar (hora no início vira 'às HH:MM, '). Devolve (texto, começa_com_hora)."""
    m = _RE_HORA_INICIO.match(raw)
    if m:
        data = (m.group(1) + " ") if m.group(1) else ""
        return f"{data}às {m.group(2)}, " + raw[m.end():], True
    m = _RE_DATA_INICIO.match(raw)
    if m:
        return f"{m.group(1)}, " + raw[m.end():], True
    return raw, False


_RE_PLACA_SOLETRADA = re.compile("[^\\s,%s]+(?:%s[^\\s,%s]+)+" % ((_SEP_SOLETRA,) * 3))


def _tamanho_item(txt: str) -> int:
    """Tamanho falado de um item, contando cada placa soletrada como os 7 caracteres da placa."""
    return len(_RE_PLACA_SOLETRADA.sub("XXXXXXX", txt))


def _cortar_item(txt: str, com_hora: bool, est: _Estado) -> str:
    if _tamanho_item(txt) <= MAX_ITEM:
        return txt
    campos = txt.split(", ")
    minimo = 2 if com_hora and len(campos) > 1 else 1
    saida = campos[:minimo]
    for c in campos[minimo:]:
        if _tamanho_item(", ".join(saida + [c])) > MAX_ITEM:
            break
        saida.append(c)
    if len(saida) < len(campos):
        est.motivos.add("visivel")
    return ", ".join(saida)


def _juntar(itens: list[str], conj: str) -> str:
    if len(itens) == 1:
        return itens[0]
    com_virgula = any(", " in i or ": " in i or _SEP_SOLETRA in i for i in itens)
    if com_virgula:
        return "; ".join(itens[:-1]) + f"; {conj} " + itens[-1]
    return ", ".join(itens[:-1]) + f" {conj} " + itens[-1]


def _montar_lista(lead: Optional[str], itens_raw: list[str], rodape: Optional[str], pergunta_depois: bool,
                  est: _Estado, lexico: Optional[str], contar: bool = False,
                  soltos: bool = False) -> tuple[list[str], bool]:
    """Devolve (frases, consumiu_rodape)."""
    continua = None
    if itens_raw:
        m = _RE_CONTINUA.match(itens_raw[-1])
        if m:
            continua = m.group(1).rstrip(". ")
            itens_raw = itens_raw[:-1]
    escolha = bool(lead and lead.rstrip().endswith("?")) or pergunta_depois
    limite = 5 if escolha else 3
    n = len(itens_raw)
    total = n
    consumiu = False
    if n > limite:
        if rodape:
            nums = [_int(x) for x in _RE_NUM_SOLTO.findall(rodape)]
            if nums and max(nums) > total:
                total = max(nums)
            consumiu = True
    mostrados = itens_raw[:limite] if n > limite else itens_raw
    itens = []
    multi_frase = soltos
    for raw in mostrados:
        txt, com_hora = _preparar_item(raw)
        txt = _pontuar(normalizar(txt, lexico)).rstrip(".;: ")
        if not re.sub(r"[\ue000\ue001\s.,;:!?]", "", txt):
            # Item que era só documento, telefone ou e-mail: sai (o fechamento avisa que há detalhes na tela).
            est.motivos.add("visivel")
            continue
        frase_item = bool(re.search(r"[.!?]\s", txt))
        multi_frase = multi_frase or frase_item
        if not (soltos or frase_item):
            txt = _cortar_item(txt, com_hora, est)
        itens.append(txt)
    if not itens:
        return ([_pontuar(normalizar(lead, lexico))] if lead else []), consumiu

    fem = False
    if lead:
        m = re.search(r"(?<![\w/:.,])\d[\d.]*\s+([^\W\d_][\w-]*)", lead)
        fem = bool(m and m.group(1).lower() in _FEMININOS)
    resto = total - len(mostrados) if n > limite else 0
    frases: list[str] = []
    lead_txt = _pontuar(normalizar(lead, lexico)) if lead else ""
    lead_dois_pontos = bool(lead and lead.rstrip().endswith(":"))
    if contar and n > limite and not escolha:
        lead_txt, lead_dois_pontos = f"Encontrei {cardinal(total)} itens", True

    if multi_frase:
        if lead_txt:
            frases.append(lead_txt if lead_txt[-1] in ".!?" else lead_txt + ".")
        for i in itens:
            frases.append(_cap(i) + ".")
        if resto > 0:
            frases.append(f"E mais {cardinal(resto, fem)}.")
    else:
        conj = "ou" if escolha else "e"
        if resto > 0 and not escolha:
            corpo = _juntar(itens + [f"mais {cardinal(resto, fem)}"], "e")
        elif continua:
            corpo = _juntar(itens + [f"mais {_pontuar(normalizar(continua, lexico))}"], "e")
        else:
            corpo = _juntar(itens, conj)
        if lead_txt and lead_dois_pontos:
            frases.append(lead_txt + ": " + corpo + ".")
        else:
            if lead_txt:
                frases.append(lead_txt if lead_txt[-1] in ".!?" else lead_txt + ".")
            frases.append(_cap(corpo) + ".")
    if n > limite:
        est.motivos.add("visivel")
        frases.append(LISTA_COMPLETA)
    return frases, consumiu


def _blocos(texto: str, est: _Estado) -> list[tuple[str, str]]:
    # Tipos: "texto", "item" (lista), "passo" (item lido como frase), "quebra".
    """Linhas -> blocos ('texto' | 'item' | 'quebra', conteúdo limpo). Código e tabela saem (fechamento no fim)."""
    blocos: list[tuple[str, str]] = []
    em_codigo = False
    for linha in texto.split("\n"):
        if _RE_CERCA.match(linha):
            em_codigo = not em_codigo
            est.motivos.add("visivel")
            continue
        if em_codigo:
            continue
        if _RE_TABELA.match(linha):
            est.motivos.add("visivel")
            continue
        if not linha.strip():
            blocos.append(("quebra", ""))
            continue
        if _RE_REGUA.match(linha):
            continue
        linha = _RE_TITULO.sub("", linha)
        linha = _RE_CITACAO.sub("", linha)
        m = _RE_MARCADOR.match(linha)
        tipo = "texto"
        if m:
            # Passo numerado ("1. Toque em Salvar.") ou item que é frase completa: lido como frase solta.
            tipo = "passo" if re.match(r"\s*\d", m.group(0)) or linha.rstrip().endswith(".") else "item"
            linha = linha[m.end():]
        limpa = _limpar_linha(linha, est)
        if not limpa:
            continue
        blocos.append((tipo, limpa))
    if em_codigo:
        est.motivos.add("visivel")
    return blocos


def _frases_do_texto(texto: str, est: _Estado, lexico: Optional[str]) -> list[str]:
    blocos = _blocos(texto, est)
    frases: list[str] = []
    i = 0
    while i < len(blocos):
        tipo, conteudo = blocos[i]
        if tipo == "quebra":
            i += 1
            continue
        if tipo == "texto":
            # Texto seguido de lista: vira a introdução se terminar em ":" ou "?".
            j = i + 1
            while j < len(blocos) and blocos[j][0] == "quebra":
                j += 1
            if j < len(blocos) and blocos[j][0] in ("item", "passo") and conteudo.rstrip()[-1:] in (":", "?"):
                i = _consumir_lista(blocos, j, conteudo, frases, est, lexico)
                continue
            for f in _frases(_pontuar(normalizar(conteudo, lexico))):
                frases.append(f)
            i += 1
            continue
        # Lista sem introdução.
        i = _consumir_lista(blocos, i, None, frases, est, lexico, sem_texto_antes=not frases)
    return frases


def _consumir_lista(blocos, j, lead, frases, est, lexico, sem_texto_antes=True) -> int:
    """Junta os itens a partir de blocos[j] com a introdução e o rodapé; devolve o próximo índice."""
    itens = []
    soltos = False
    while j < len(blocos) and blocos[j][0] in ("item", "passo"):
        itens.append(blocos[j][1])
        soltos = soltos or blocos[j][0] == "passo"
        j += 1
    k = j
    while k < len(blocos) and blocos[k][0] == "quebra":
        k += 1
    rodape = None
    pergunta_depois = False
    if k < len(blocos) and blocos[k][0] == "texto":
        prox = blocos[k][1]
        if _RE_RODAPE_LISTA.match(prox):
            rodape = prox
        elif prox.rstrip().endswith("?") and re.match(r"(?i)^(qual|quais|quem|de qual|em qual)\b", prox):
            pergunta_depois = True
    novas, consumiu = _montar_lista(lead, itens, rodape, pergunta_depois, est, lexico,
                                    contar=lead is None and sem_texto_antes, soltos=soltos)
    for f in novas:
        frases.extend(_frases(f))
    return k + 1 if consumiu else j


# ---------------------------------------------------------------------------
# Limite e segmentos
# ---------------------------------------------------------------------------
def _tam(s: str) -> int:
    """Tamanho falado: cada separador interno de placa vale ", " (2 caracteres)."""
    return len(s) + s.count(_SEP_SOLETRA)


def _cortar_frase(frase: str, limite: int) -> tuple[str, str]:
    """Corta uma frase longa em vírgula/ponto e vírgula (ou espaço) com até `limite` caracteres na cabeça.

    Nunca corta dentro de uma placa soletrada (o separador interno não é ", ")."""
    if _tam(frase) <= limite:
        return frase, ""
    fim = 0
    while fim < len(frase) and _tam(frase[:fim + 1]) <= limite:
        fim += 1
    janela = frase[:fim + 1]
    corte = max(janela.rfind("; "), janela.rfind(", "))
    if corte >= fim // 3:
        return frase[:corte + 1], frase[corte + 2:]
    corte = janela.rfind(" ")
    if corte <= 0:
        corte = fim
    return frase[:corte], frase[corte:].lstrip()


def _limitar(frases: list[str], max_chars: int) -> list[str]:
    if _tam(" ".join(frases)) <= max_chars:
        return frases
    saida: list[str] = []
    for f in frases:
        if _tam(" ".join(saida + [f, RESTANTE])) <= max_chars:
            saida.append(f)
            continue
        # Frase de lista longa: corta entre itens ("; ") para não perder a lista inteira.
        sobra = max_chars - _tam(" ".join(saida + [RESTANTE])) - 1
        pos = f.rfind("; ", 0, max(0, sobra))
        while pos > 0 and _tam(f[:pos] + ".") > sobra:
            pos = f.rfind("; ", 0, pos)
        if pos > 0 and sobra >= 40:
            saida.append(f[:pos] + ".")
        break
    if not saida:
        orc = max(20, max_chars - len(RESTANTE) - 2)
        cabeca, _ = _cortar_frase(frases[0], orc)
        saida = [cabeca.rstrip(",; ") + "."]
    return saida + [RESTANTE]


def _segmentar(frases: list[str], max_primeiro: int = MAX_PRIMEIRO, max_demais: int = MAX_SEGMENTO) -> list[str]:
    segmentos: list[str] = []
    atual = ""
    fila = list(frases)
    while fila:
        f = fila.pop(0)
        limite = max_primeiro if not segmentos else max_demais
        cand = (atual + " " + f).strip()
        if _tam(cand) <= limite:
            atual = cand
            continue
        if atual:
            segmentos.append(atual)
            atual = ""
            fila.insert(0, f)
            continue
        cabeca, cauda = _cortar_frase(f, limite)
        segmentos.append(cabeca)
        if cauda:
            fila.insert(0, cauda)
    if atual:
        segmentos.append(atual)
    return [seg.replace(_SEP_SOLETRA, ", ") for seg in segmentos]


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def falavel(texto: str, max_chars: int = MAX_CHARS, *, lexico: Optional[str] = None) -> list[str]:
    """Segmentos de texto falável para o TTS. Lista vazia = nada a falar (TEXTO_VAZIO)."""
    if not isinstance(texto, str) or not texto.strip():
        return []
    texto = texto[:MAX_ENTRADA].replace("\r\n", "\n").replace("\r", "\n")
    # \ufeff sai como \u200b e \u2060: para o JavaScript (porte no PWA) ele é espaço, para o Python não.
    texto = texto.replace("\u00a0", " ").replace("\u200b", "").replace("\u2060", "").replace("\ufeff", "")
    # Dígitos de outras escritas viram ASCII (os padrões com dígito literal, como "0800" e "9 8765", valem
    # para eles também; o porte no PWA faz o mesmo).
    texto = re.sub(r"(?![0-9])\d", lambda m: str(int(m.group(0))), texto)
    # Espaços repetidos viram um: além de não mudarem a fala, evitam tempo quadrático nas expressões com \s*.
    texto = re.sub(r"[^\S\n]{2,}", " ", texto)
    est = _Estado()
    brutas = _frases_do_texto(texto, est, lexico)

    frases: list[str] = []
    for f in brutas:
        f = _resolver_pii(f, est)
        if f is None:
            continue
        f = _pontuar(f)
        if not f or not re.search(r"[^\W\d_]", f):
            continue
        if f[-1] not in ".!?":
            f += "."
        f = _cap(f)
        frases.append(f)

    tem_conteudo = any(f not in (DETALHES, RESTANTE, LISTA_COMPLETA) for f in frases)
    if not frases or not tem_conteudo:
        if est.motivos or frases:
            frases = [DETALHES]
        else:
            return []
    elif est.motivos and not any(re.search(r"\bna tela\b", f) for f in frases):
        fecho = LINK_WIKI if est.motivos == {"wiki"} else DETALHES
        frases.append(_pontuar(normalizar(fecho, lexico)))

    frases = _limitar(frases, max(60, int(max_chars)))
    return _segmentar(frases)


def texto_falado(texto: str, max_chars: int = MAX_CHARS, *, lexico: Optional[str] = None) -> str:
    """Os segmentos de falavel() juntos por espaço ("" quando não há nada a falar)."""
    return " ".join(falavel(texto, max_chars, lexico=lexico))


__all__ = ["falavel", "texto_falado", "normalizar", "cardinal", "ordinal", "LEXICO_PADRAO", "MAX_CHARS"]
