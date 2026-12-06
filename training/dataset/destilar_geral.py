#!/usr/bin/env python3
"""Replay geral PT-BR por auto-destilação da BASE (mistura_geral do config.yaml).

Envia ao vLLM do deploy (modelo base, SEM o adaptador LoRA, mesmas flags e
enable_thinking=false) um conjunto de prompts PT-BR gerais e operacionais,
sem nenhum dado real, e grava as respostas da própria base como exemplos de
treino. Misturados (~15%) ao dataset sintético, eles reduzem o esquecimento e
as respostas decoradas.

Dois tipos de exemplo:
- conversa geral sem system prompt (a maioria);
- pergunta conceitual de operação COM o system prompt do AccessOS e as
  ferramentas (parte ``--frac-com-tools``): ensina que nem toda pergunta exige
  chamada. Respostas com tool_calls, <think> ou <tool_call> são descartadas.

Só biblioteca padrão. Uso (normalmente via training/run_train.sh destilar):

    python3 training/dataset/destilar_geral.py --n 700 \
        --saida /srv/.../training/data/geral_ptbr.jsonl \
        --url http://127.0.0.1:8000/v1 --modelo accessos-assistant
    python3 training/dataset/destilar_geral.py --n 700 --listar   # só mostra os prompts

A chave da API, se houver, vem de VLLM_API_KEY no ambiente (nunca na linha de
comando). Com a saída já existente, os prompts já respondidos são mantidos e
só os que faltam são pedidos (retomada).
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import random
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

import mundo as M  # noqa: E402

RAIZ = AQUI.parent.parent
SHARED = RAIZ / "shared"

# ---------------------------------------------------------------------------
# Prompts gerais (combinatórios, sem dados reais)
# ---------------------------------------------------------------------------
TEMAS_EXPLICAR = [
    "o ciclo da água", "a fotossíntese", "o que é inflação", "como funciona uma vacina",
    "a diferença entre clima e tempo", "o que é energia solar fotovoltaica", "como funciona o GPS",
    "o que é um backup e por que fazer", "a diferença entre vírus e bactéria", "o que é juros compostos",
    "como funciona um disjuntor", "o que é uma senha forte", "a diferença entre RAM e armazenamento",
    "o que é coleta seletiva", "como funciona o Pix", "o que é ergonomia no trabalho",
    "por que o céu é azul", "o que é um no-break", "como funciona uma câmera de segurança IP",
    "o que é LGPD em termos gerais", "a diferença entre Wi-Fi e cabo de rede", "o que é phishing",
    "como funciona a reciclagem de alumínio", "o que é uma planilha eletrônica",
    "a diferença entre porcentagem e ponto percentual", "o que é um extintor classe ABC",
]
FORMAS_EXPLICAR = [
    "Explique {t} em linguagem simples.", "Me explica rapidinho {t}?",
    "Explique {t} em até três frases.", "Como você explicaria {t} para uma criança de 10 anos?",
    "Resuma {t} em tópicos curtos.", "O que é importante saber sobre {t}?",
    "Pode me dar uma visão geral de {t}, com um exemplo do dia a dia?",
]
TAREFAS_ESCRITA = [
    ("um aviso para o mural do prédio", "sobre a limpeza da caixa d'água no sábado"),
    ("um aviso para o mural", "sobre o horário de silêncio após as 22h"),
    ("um e-mail curto e educado", "pedindo a troca de turno de amanhã com um colega"),
    ("uma mensagem de boas-vindas", "para um novo integrante da equipe de portaria"),
    ("um comunicado", "sobre a manutenção do elevador social na quarta-feira"),
    ("uma mensagem formal", "informando atraso na entrega de um relatório"),
    ("um texto curto", "agradecendo a equipe pelo trabalho no fim de ano"),
    ("um lembrete", "sobre o uso obrigatório do crachá nas áreas internas"),
    ("um parágrafo", "sobre a importância de anotar tudo na passagem de turno"),
    ("uma lista de verificação", "para abrir a portaria no início do turno"),
    ("um roteiro curto", "para orientar um visitante que chegou sem autorização"),
    ("uma mensagem cordial", "recusando um pedido que não depende de você"),
]
FORMAS_ESCRITA = ["Escreva {o} {s}.", "Me ajuda a redigir {o} {s}?", "Preciso de {o} {s}. Pode escrever?",
                  "Faça {o} {s}, em tom profissional.", "Rascunhe {o} {s}, bem direto.",
                  "Sugira {o} {s}, com no máximo cinco linhas."]
TRADUZIR = [
    "O portão principal fica fechado depois das dez da noite.", "Por favor, apresente um documento com foto.",
    "A entrega deve ser deixada na recepção.", "O estacionamento de visitantes fica à direita.",
    "Aguarde um momento, vou confirmar com o morador.", "O elevador de serviço está em manutenção.",
    "É proibido fumar nas áreas comuns.", "A saída de emergência fica no fim do corredor.",
    "Seu acesso foi liberado até as 18h.", "Precisamos do número do apartamento para avisar o morador.",
    "Bem-vindo! Assine aqui, por favor.", "A coleta de lixo reciclável é às terças.",
    "O interfone do bloco C está com defeito.", "Não é permitido estacionar em frente à garagem.",
    "Obrigado pela paciência.",
]
FORMAS_TRADUZIR = ["Traduza para o inglês: '{f}'", "Como se diz em espanhol: '{f}'?"]
DICAS = [
    "manter a atenção em turnos longos", "organizar a mesa de trabalho", "economizar energia em casa",
    "se hidratar durante o trabalho", "escrever e-mails objetivos", "estudar com pouco tempo livre",
    "cuidar da postura", "lidar com o estresse", "planejar a semana", "melhorar a comunicação em equipe",
    "evitar golpes por telefone", "proteger o celular contra roubo de dados", "dirigir com segurança à noite",
    "preparar uma marmita saudável", "começar a fazer caminhadas", "receber bem um colega novo",
    "registrar recados sem esquecer nada", "falar em público com menos nervosismo", "reduzir o uso de papel",
    "manter a casa ventilada", "organizar documentos pessoais", "economizar no mercado",
    "dormir melhor", "fazer uma boa entrevista de emprego", "aprender a usar planilhas",
]
FORMAS_DICAS = ["Liste {n} dicas para {t}.", "Me dá {n} sugestões práticas para {t}?"]
REVISAR = [
    "Corrija a gramática desta frase: 'Fazem dois dias que os morador reclamou do portão.'",
    "Reescreva de forma mais clara: 'Informamos que a ocorrência foi verificada e constatado que não houve ocorrência.'",
    "Deixe mais formal: 'Galera, amanhã o portão dos fundos vai ficar fechado o dia todo.'",
    "Corrija: 'A visita chegou as 15h e foi encaminhada a portaria.'",
    "Reescreva em linguagem neutra e objetiva: 'O cara da moto ficou enrolando na frente do portão.'",
    "Resuma em uma frase: 'Durante a ronda das 2h, foi observado que a luz do corredor do bloco B estava apagada e o fato foi comunicado ao zelador, que informou que fará a troca pela manhã.'",
    "Troque por sinônimos as palavras repetidas: 'O portão abriu, o portão fechou e o portão travou.'",
    "Qual a diferença entre 'mas' e 'mais'? Dê um exemplo de cada.",
    "Quando se usa crase antes de horário? Dê dois exemplos.",
    "Está certo escrever 'a nível de segurança'? Sugira alternativas.",
    "Qual o plural de 'cidadão' e de 'portão'?",
    "Explique quando usar 'há' e quando usar 'a' em frases de tempo.",
]
CONTAS = [
    ("Quanto é {a}% de {b}?", lambda r: {"a": r.choice([5, 10, 12, 15, 20, 25, 30, 40]), "b": r.choice([80, 150, 240, 360, 1200, 4500])}),
    ("Se um turno começa às {h}h e dura {d} horas, a que horas termina?", lambda r: {"h": r.choice([6, 7, 14, 18, 19, 22]), "d": r.choice([6, 8, 12])}),
    ("Quantos minutos há em {h} horas e {m} minutos?", lambda r: {"h": r.randint(1, 9), "m": r.choice([5, 15, 20, 45])}),
    ("Uma ronda leva {m} minutos. Quantas rondas completas cabem em {h} horas?", lambda r: {"m": r.choice([20, 25, 35, 40, 50]), "h": r.choice([4, 6, 8, 12])}),
    ("Se {a} de {b} acessos foram negados, qual a porcentagem de negados?", lambda r: {"a": r.randint(2, 30), "b": r.choice([80, 120, 200, 250, 400])}),
    ("Converta {k} km/h para metros por segundo.", lambda r: {"k": r.choice([18, 36, 54, 72, 90, 108])}),
    ("Qual é a média de {a}, {b} e {c}?", lambda r: {"a": r.randint(1, 50), "b": r.randint(1, 50), "c": r.randint(1, 50)}),
    ("Quantos dias há entre {d1} e {d2} do mesmo mês?", lambda r: {"d1": r.randint(1, 10), "d2": r.randint(15, 28)}),
]
CONVERSA = [
    "Bom dia! Tudo bem?", "Me dá uma dica para ficar atento num plantão noturno.",
    "Como organizar melhor minhas tarefas durante o turno?", "Quais cuidados ter ao trabalhar muitas horas sentado?",
    "Sugira três perguntas para eu fazer numa reunião de equipe.", "Como dar um retorno negativo de forma respeitosa?",
    "Quais são boas práticas para criar senhas?", "Como lidar com um visitante irritado sem aumentar o conflito?",
    "Dê dicas para escrever mensagens claras pelo rádio.", "O que fazer para não esquecer recados na troca de turno?",
    "Me sugira uma rotina de alongamento de cinco minutos.", "Como explicar uma regra para alguém que discorda dela?",
    "Que hábitos ajudam a dormir bem depois de um plantão noturno?", "Dê um exemplo de comunicação assertiva.",
    "Como priorizar quando várias coisas acontecem ao mesmo tempo?", "Me conte uma curiosidade sobre o Brasil.",
    "Quais cuidados ter ao receber encomendas para terceiros?", "Como manter a calma em uma situação de emergência?",
    "Dê dicas para atender bem por telefone.", "Como anotar informações de forma objetiva?",
]
DOMINIO_SEM_FERRAMENTA = [
    "O que significa antipassback no controle de acesso?", "Para que serve um livro do posto?",
    "Qual a diferença entre um alarme reconhecido e um alarme encerrado?",
    "O que é uma leitura LPR?", "O que quer dizer 'acesso negado por fora do horário'?",
    "Como escrever uma boa anotação de passagem de turno?", "O que é MTTA em alarmes?",
    "Qual a diferença entre ocorrência e alarme?", "O que é um evento de câmera pendente de triagem?",
    "Por que registrar a saída de um prestador de serviço?", "O que é um radar de velocidade numa portaria?",
    "O que você consegue consultar para mim?", "Você consegue abrir o portão?",
    "Quais cuidados ao repassar informações de moradores por telefone?",
    "Explique o que é uma credencial temporária de visitante.",
    "Que informações uma boa descrição de ocorrência deve ter?",
    "O que significa uma placa estar bloqueada no cadastro?",
    "Como confirmar a identidade de um visitante sem constrangê-lo?",
    "O que é um falso alarme e por que ele precisa ser registrado?",
    "Qual a diferença entre visitante e prestador de serviço?",
]

# ---------------------------------------------------------------------------
# Rodada 2 (3x exemplos): o treino com --n 12000 tem ~10.800 exemplos de
# treino; com mistura_geral.fracao 0,15 o train.py usa ~1.906 exemplos gerais
# (10.800 x 0,15 / 0,85). Recomendado: destilar --n 2200 (folga para descartes).
# As listas abaixo ampliam o pool para ~2.120 prompts gerais DISTINTOS e
# 160 de domínio (cada um usado no máximo 3x), para não repetir prompt geral.
# ---------------------------------------------------------------------------
TEMAS_EXPLICAR += [
    "o que é efeito estufa", "como funciona a energia eólica", "o que é um orçamento doméstico",
    "a diferença entre débito e crédito", "o que é uma nuvem de computação", "como funciona o 5G",
    "o que é autenticação em dois fatores", "o que é um roteador", "como funciona um elevador",
    "o que é aquecimento global", "a diferença entre reciclar e reutilizar", "o que é um currículo",
    "o que são primeiros socorros", "como funciona um interfone", "o que é um QR Code",
    "a diferença entre hardware e software", "o que é uma rede elétrica trifásica", "como funciona a bateria do celular",
    "o que é imposto de renda em termos gerais", "o que é um contrato de trabalho", "como funciona um termômetro",
    "o que é poupança", "o que é um sistema operacional", "a diferença entre arquivo PDF e Word",
    "o que é inteligência artificial", "como funciona a internet", "o que é um vírus de computador",
    "por que o pão cresce", "o que é a camada de ozônio", "como funciona um ar-condicionado",
    "o que é um condomínio", "o que faz um síndico", "o que é uma assembleia de condomínio",
    "como funciona a coleta de esgoto", "o que é economia circular", "o que é um marca-passo",
    "como funciona o sistema de bandeiras na conta de luz", "o que é uma reação alérgica",
    "a diferença entre hipótese e teoria", "o que é um eclipse", "como se formam as chuvas de granizo",
    "o que é desidratação", "o que é um seguro residencial", "como funciona uma câmera com visão noturna",
    "o que é um fusível", "a diferença entre tensão e corrente elétrica", "o que é ergonomia visual",
    "como funciona o cartão de vacinação", "o que é um plano de evacuação", "o que é sinal de trânsito com radar",
    "como funciona o airbag", "o que é uma marmita congelada segura", "o que é uma pirâmide alimentar",
    "o que é um boleto bancário", "como funciona uma fechadura eletrônica", "o que é criptografia",
    "por que a lua muda de fase", "o que é um terremoto", "como funciona um painel de alarme",
    "o que é um extintor de CO2",
]
FORMAS_EXPLICAR += [
    "Em poucas palavras, o que é {t}?", "Qual é a ideia principal de {t}?",
    "Me dá uma explicação curta sobre {t}, sem termos técnicos.",
]
TAREFAS_ESCRITA += [
    ("um aviso", "sobre a dedetização das áreas comuns na sexta"),
    ("um comunicado curto", "sobre a troca do sistema de interfones"),
    ("uma mensagem educada", "lembrando os moradores de retirar encomendas"),
    ("um e-mail", "pedindo orçamento para conserto de um portão"),
    ("uma mensagem", "avisando que vou chegar 20 minutos atrasado ao turno"),
    ("um aviso", "sobre a proibição de bicicletas no elevador social"),
    ("um texto", "explicando as regras de uso do salão de festas"),
    ("uma mensagem de agradecimento", "a um morador que elogiou o atendimento"),
    ("um comunicado", "sobre o novo horário da coleta de lixo"),
    ("um e-mail", "solicitando férias ao supervisor"),
    ("um aviso", "sobre a vacinação de animais de estimação no condomínio"),
    ("uma mensagem", "convidando a equipe para um café de confraternização"),
    ("um resumo", "de uma reunião sobre segurança do prédio"),
    ("um texto curto", "pedindo desculpas por um atraso no atendimento"),
    ("uma orientação escrita", "sobre como agir em caso de falta de energia"),
    ("um aviso", "sobre a lavagem da garagem no domingo"),
    ("um e-mail cordial", "cobrando a devolução de uma chave emprestada"),
    ("uma mensagem", "avisando sobre a interdição temporária da piscina"),
    ("um lembrete", "sobre a reunião de condomínio da próxima semana"),
    ("um aviso", "sobre o uso de máscara em caso de gripe"),
    ("uma lista de itens", "para um kit de primeiros socorros da portaria"),
    ("um texto", "de apresentação pessoal para uma vaga de emprego"),
    ("uma carta formal", "de recomendação para um colega de trabalho"),
    ("um passo a passo", "para registrar uma encomenda recebida"),
    ("um comunicado", "sobre a pintura da fachada"),
    ("uma mensagem curta", "confirmando presença num treinamento"),
    ("um texto", "orientando sobre o descarte correto de pilhas"),
    ("um aviso", "sobre o teste do gerador na terça de manhã"),
]
FORMAS_ESCRITA += ["Crie {o} {s}, com linguagem simples.", "Monte {o} {s}, em tom cordial."]
TRADUZIR += [
    "O horário de visitas é das 9h às 21h.", "Por favor, aguarde na recepção.",
    "O senhor precisa se identificar na portaria.", "A encomenda chegou hoje de manhã.",
    "O banheiro fica no fim do corredor, à esquerda.", "Desculpe, o sistema está fora do ar.",
    "Use o elevador de serviço para mudanças.", "A garagem fecha às 23h.",
    "Pode repetir mais devagar, por favor?", "O responsável chega em dez minutos.",
    "É necessário agendar a visita com antecedência.", "Não é permitido entrar com animais no salão.",
    "Seu crachá deve ficar visível o tempo todo.", "O táxi está esperando no portão.",
    "Tenha um bom dia!",
]
FORMAS_TRADUZIR += ["Como fica em inglês, de forma educada: '{f}'", "Traduza para o espanhol: '{f}'"]
DICAS += [
    "organizar a passagem de turno", "economizar água no trabalho", "manter o foco no computador",
    "fazer uma pausa produtiva", "evitar acidentes no trabalho", "cuidar da saúde mental",
    "preparar-se para uma prova", "começar a poupar dinheiro", "manter o celular com bateria",
    "lembrar de tomar remédios no horário", "reduzir o consumo de açúcar", "organizar a rotina com filhos",
    "evitar fadiga visual", "manter um ambiente de trabalho limpo", "resolver conflitos com vizinhos",
    "fazer um orçamento mensal", "ler mais livros", "aprender um idioma novo", "usar senhas diferentes",
    "conservar alimentos na geladeira", "evitar o desperdício de comida", "ser mais pontual",
    "manter a calma no trânsito", "cuidar de plantas em apartamento", "melhorar a letra à mão",
]
FORMAS_DICAS += ["Quais são {n} cuidados importantes para {t}?", "Sugira {n} hábitos simples para {t}."]
REVISAR += [
    "Corrija: 'Houveram muitos problemas na portaria ontem.'",
    "Corrija: 'O morador pediu para mim abrir o portão.'",
    "Reescreva de forma educada: 'Não pode estacionar aí, tira o carro.'",
    "Deixe mais claro: 'Foi feito a verificação do equipamento e o mesmo encontra-se funcionando.'",
    "Corrija a concordância: 'Chegou as encomendas do bloco A.'",
    "Resuma em uma frase: 'Às 14h o técnico da empresa de interfones chegou, testou todos os aparelhos do bloco C, trocou dois cabos e saiu às 16h sem pendências.'",
    "Reescreva sem gírias: 'O mano da entrega ficou de boa esperando lá fora.'",
    "Qual a diferença entre 'onde' e 'aonde'? Dê exemplos.",
    "Quando usar 'por que', 'porque', 'por quê' e 'porquê'?",
    "Está certo dizer 'menas'? Explique.",
    "Qual o certo: 'meio-dia e meia' ou 'meio-dia e meio'?",
    "Corrija: 'Fazem três meses que eu trabalho aqui.'",
    "Escreva de forma mais objetiva: 'Venho por meio desta informar que o portão encontra-se quebrado.'",
    "Qual a diferença entre 'mal' e 'mau'?",
    "Corrija a pontuação: 'Bom dia senhor o seu pacote chegou pode retirar na portaria.'",
    "Reescreva no passado: 'O vigilante faz a ronda e anota tudo no livro.'",
    "O que é um pronome de tratamento? Dê três exemplos.",
    "Qual o certo: 'a partir de' ou 'à partir de'?",
    "Transforme em lista: 'Levar crachá, conferir rádio, ler o livro do posto e testar a lanterna.'",
    "Reescreva de forma mais gentil: 'Sem autorização não entra.'",
]
CONVERSA += [
    "Boa noite! Começando o plantão agora.", "Me dá uma frase motivacional curta para o turno.",
    "Como posso ser mais organizado no trabalho?", "Quais perguntas fazer antes de aceitar um emprego?",
    "Como me preparar para trabalhar de madrugada?", "Me ajuda a pensar em um presente barato para um colega?",
    "Como lidar com um colega que sempre se atrasa?", "Que lanche leve é bom para comer de madrugada?",
    "Como pedir ajuda ao supervisor sem parecer despreparado?", "Me sugere um jeito de lembrar nomes de pessoas.",
    "Qual a melhor forma de anotar placas de carro rapidamente?", "Como agir quando não sei a resposta de algo?",
    "O que fazer se eu presenciar um acidente na rua?", "Dê dicas para ter paciência com pessoas difíceis.",
    "Como montar uma rotina de estudos para concurso?", "Como explicar uma tarefa para um colega novo?",
    "Que exercícios simples posso fazer sentado?", "Como evitar sono depois do almoço?",
    "Me conte uma curiosidade sobre o espaço.", "Qual a diferença entre ser educado e ser submisso?",
    "Como recusar um favor sem ser grosseiro?", "Como guardar dinheiro ganhando pouco?",
    "Dê três ideias de atividades para o fim de semana.", "Como me comunicar melhor por mensagens de texto?",
    "O que é importante numa boa passagem de plantão?", "Como reagir a uma crítica no trabalho?",
    "Como cuidar dos olhos trabalhando com monitores?", "Qual a importância de beber água no calor?",
    "Me dá um exemplo de pedido de desculpas sincero.", "Como fazer uma lista de prioridades do dia?",
]
PLANEJAR = [
    "a abertura da portaria no início do turno", "uma ronda noturna", "a recepção de uma mudança de morador",
    "o recebimento de uma entrega grande", "um treinamento de brigada de incêndio", "uma festa no salão do prédio",
    "a chegada de um técnico de manutenção", "o fechamento do turno", "a organização das chaves da portaria",
    "uma simulação de evacuação", "uma reunião de equipe de 15 minutos", "a limpeza da guarita",
    "a semana de um estudante que trabalha à noite", "uma viagem curta de fim de semana", "uma faxina de casa em duas horas",
    "as compras do mês com orçamento apertado", "a volta ao trabalho depois das férias", "a organização de documentos de casa",
    "o primeiro dia de um funcionário novo", "uma conversa difícil com um colega",
]
FORMAS_PLANEJAR = ["Monte um checklist para {p}.", "Como planejar {p}? Liste os passos.", "Sugira um roteiro simples para {p}."]
COMPARAR = [
    ("fechadura eletrônica", "fechadura tradicional"), ("cartão de acesso", "biometria"), ("câmera com fio", "câmera Wi-Fi"),
    ("trabalhar de dia", "trabalhar à noite"), ("pagar à vista", "parcelar"), ("e-mail", "mensagem instantânea"),
    ("lâmpada LED", "lâmpada fluorescente"), ("notebook", "computador de mesa"), ("ônibus", "bicicleta para ir ao trabalho"),
    ("anotação em papel", "anotação no celular"), ("chuveiro elétrico", "aquecedor a gás"), ("senha", "reconhecimento facial"),
    ("caminhada", "corrida"), ("estudar sozinho", "estudar em grupo"), ("aluguel", "financiamento de imóvel"),
]
FORMAS_COMPARAR = ["Quais as vantagens e desvantagens de {a} e {b}?", "Compare {a} com {b} em poucos tópicos."]
# Domínio sem ferramenta (com system prompt + tools): conceitos e capacidades,
# perguntas que NÃO pedem consulta de dados.
DOMINIO_CONCEITOS = [
    "o intertravamento de eclusa", "a cerca virtual nas câmeras", "o reconhecimento facial na catraca",
    "a lista de bloqueio de placas", "a triagem de eventos de câmera", "o SLA de primeira resposta de alarmes",
    "o MTTR de alarmes", "a detecção de objeto abandonado", "o convite de visitante", "a janela de horário de um prestador",
    "a ronda de vigilância", "a passagem de turno", "a severidade de um alarme", "a tag veicular",
    "o QR Code de acesso", "o controle de acesso por horário", "o alarme de porta forçada",
    "o alarme de porta aberta por tempo excessivo", "o alerta de dispositivo offline", "a localização RTLS",
    "a catraca de entrada e saída", "a leitora biométrica", "o CPF mascarado no cadastro", "o log de acesso",
    "a cancela com leitura de placa", "o escalonamento de alarmes", "o botão de pânico", "a aprovação de visitantes",
    "o radar de velocidade na via de acesso", "a detecção de aglomeração",
]
FORMAS_DOMINIO = [
    "O que significa {c} no controle de acesso?", "Me explica {c} de forma simples.",
    "Como funciona {c}?", "Por que {c} é importante na rotina da portaria?",
]
DOMINIO_CAPACIDADES = [
    "Você consegue cadastrar um visitante?", "Você pode bloquear uma placa?", "Você lembra das nossas conversas de ontem?",
    "Você consegue ver as câmeras ao vivo?", "Você pode reconhecer um alarme por mim?", "Você consegue escrever no livro do posto?",
    "Você tem acesso a dados de outros sites?", "Você pode me mostrar o CPF completo de alguém?",
    "Você consegue liberar uma catraca?", "Você pode abrir uma ocorrência?", "Você funciona sem internet?",
    "Que tipo de pergunta você não consegue responder?", "Você pode mudar o cadastro de um morador?",
    "Você guarda o que eu pergunto?", "Por que você cita a fonte nas respostas?",
    "Por que você sempre informa o período consultado?", "O que acontece se eu não disser o período da consulta?",
    "Você consegue gerar gráficos?", "Você pode desligar um alarme sonoro?", "Quem pode ver as respostas que você me dá?",
]


def montar_prompts(rng: random.Random) -> tuple[list[str], list[str]]:
    gerais: list[str] = []
    for t in TEMAS_EXPLICAR:
        for f in FORMAS_EXPLICAR:
            gerais.append(f.format(t=t))
    for o, s in TAREFAS_ESCRITA:
        for f in FORMAS_ESCRITA:
            gerais.append(f.format(o=o, s=s))
    for f in TRADUZIR:
        for forma in FORMAS_TRADUZIR:
            gerais.append(forma.format(f=f))
    for t in DICAS:
        for forma in FORMAS_DICAS:
            gerais.append(forma.format(n=rng.choice(["três", "cinco"]), t=t))
    for p in PLANEJAR:
        for forma in FORMAS_PLANEJAR:
            gerais.append(forma.format(p=p))
    for a, b in COMPARAR:
        for forma in FORMAS_COMPARAR:
            gerais.append(forma.format(a=a, b=b))
    gerais += REVISAR + CONVERSA
    gerais = list(dict.fromkeys(gerais))
    vistos = set(gerais)
    contas = 0
    for _ in range(6000):
        if contas >= 450:
            break
        f, sorteio = rng.choice(CONTAS)
        p = f.format(**sorteio(rng))
        if p not in vistos:
            vistos.add(p)
            gerais.append(p)
            contas += 1
    dominio = list(DOMINIO_SEM_FERRAMENTA) + DOMINIO_CAPACIDADES
    dominio += [f.format(c=c) for c in DOMINIO_CONCEITOS for f in FORMAS_DOMINIO]
    return gerais, list(dict.fromkeys(dominio))


def system_accessos(rng: random.Random) -> str:
    tpl = (SHARED / "system_prompt.md").read_text(encoding="utf-8")
    nome_fuso, off, _ = rng.choice(M.FUSOS)
    tz = timezone(timedelta(hours=off))
    agora = datetime(2026, rng.randint(1, 11), rng.randint(1, 28), rng.randint(0, 23), rng.randint(0, 59), tzinfo=tz)
    sinal = "-" if off < 0 else "+"
    agora_txt = f"{M.DIAS_SEMANA[agora.weekday()]}, {agora.strftime('%d/%m/%Y %H:%M')} ({agora.isoformat(timespec='seconds')})"
    site = rng.choice(M.SITES)[0]
    usuario = f"{rng.choice(M.PRENOMES)} {rng.choice(M.SOBRENOMES)} ({rng.choice(M.OPERADOR_PAPEIS)})"
    return (tpl.replace("{{agora}}", agora_txt)
            .replace("{{timezone}}", f"{nome_fuso} (UTC{sinal}{abs(off):02d}:00)")
            .replace("{{site}}", site).replace("{{usuario}}", usuario))


def planejar(n: int, frac_tools: float, seed: int) -> list[dict]:
    rng = random.Random(seed)
    gerais, dominio = montar_prompts(rng)
    rng.shuffle(gerais)
    # Cada prompt de domínio aparece no máximo 3 vezes (com system prompts diferentes).
    n_tools = min(len(dominio) * 3, int(round(n * frac_tools)))
    n_ger = max(0, n - n_tools)
    if n_ger > len(gerais):
        print(f"aviso: só há {len(gerais)} prompts gerais distintos; pedidos {n_ger}", file=sys.stderr)
    plano = [{"tipo": "geral", "messages": [{"role": "user", "content": p}]} for p in gerais[:n_ger]]
    for i in range(n_tools):
        p = dominio[i % len(dominio)]
        plano.append({"tipo": "com_tools", "messages": [{"role": "system", "content": system_accessos(rng)},
                                                         {"role": "user", "content": p}]})
    rng.shuffle(plano)
    return plano


def chave(item: dict) -> str:
    return json.dumps([item.get("tipo"), item["messages"][-1]["content"],
                       item["messages"][0]["content"][-200:]], ensure_ascii=False)


def pedir(url: str, modelo: str, chave_api: str, item: dict, tools, temperatura: float, max_tokens: int) -> dict:
    corpo = {"model": modelo, "messages": item["messages"], "temperature": temperatura, "max_tokens": max_tokens,
             "chat_template_kwargs": {"enable_thinking": False}}
    if item["tipo"] == "com_tools":
        corpo["tools"] = tools
    cab = {"Content-Type": "application/json"}
    if chave_api:
        cab["Authorization"] = "Bearer " + chave_api
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions", data=json.dumps(corpo).encode(), headers=cab)
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)


def aceitar(resp: dict) -> tuple[str | None, str]:
    esc = resp["choices"][0]
    msg = esc.get("message") or {}
    if msg.get("tool_calls"):
        return None, "tool_calls"
    if esc.get("finish_reason") != "stop":
        return None, f"finish_reason={esc.get('finish_reason')}"
    txt = (msg.get("content") or "").strip()
    if not txt or len(txt) < 8:
        return None, "vazia"
    if "<think>" in txt or "</think>" in txt or "<tool_call>" in txt or "<|im_" in txt:
        return None, "marcadores"
    return txt, "ok"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=650)
    ap.add_argument("--saida", type=Path, required=False)
    ap.add_argument("--url", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--modelo", default="accessos-assistant", help="nome servido da BASE (nunca o do adaptador)")
    ap.add_argument("--seed", type=int, default=3407)
    ap.add_argument("--frac-com-tools", type=float, default=0.25,
                    help="fração com system prompt + tools (0,25 x 15%% de mistura = ~4%% do treino)")
    ap.add_argument("--temperatura", type=float, default=0.3)
    ap.add_argument("--max-tokens", type=int, default=700)
    ap.add_argument("--paralelo", type=int, default=4)
    ap.add_argument("--listar", action="store_true", help="só imprime os prompts planejados (sem HTTP)")
    args = ap.parse_args(argv)

    plano = planejar(args.n, args.frac_com_tools, args.seed)
    if args.listar:
        for it in plano:
            print(f"[{it['tipo']}] {it['messages'][-1]['content']}")
        print(f"total: {len(plano)}", file=sys.stderr)
        return 0
    if args.saida is None:
        ap.error("--saida é obrigatório (exceto com --listar)")
    if "lora" in args.modelo.lower():
        ap.error("--modelo deve ser a BASE servida (VLLM_SERVED_MODEL_NAME), não o adaptador")

    tools = json.loads((SHARED / "tools.json").read_text(encoding="utf-8"))
    chave_api = os.environ.get("VLLM_API_KEY", "")
    feitos: dict[str, dict] = {}
    if args.saida.exists():
        for linha in args.saida.read_text(encoding="utf-8").splitlines():
            if linha.strip():
                d = json.loads(linha)
                feitos[d["_chave"]] = d
    pendentes = [it for it in plano if chave(it) not in feitos]
    print(f"plano: {len(plano)} prompts | já respondidos: {len(plano) - len(pendentes)} | a pedir: {len(pendentes)}")

    descartes: dict[str, int] = {}
    novos: list[dict] = []
    with cf.ThreadPoolExecutor(max_workers=max(1, args.paralelo)) as ex:
        futs = {ex.submit(pedir, args.url, args.modelo, chave_api, it, tools, args.temperatura, args.max_tokens): it
                for it in pendentes}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            it = futs[fut]
            try:
                txt, motivo = aceitar(fut.result())
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
                txt, motivo = None, f"erro: {type(e).__name__}"
            if txt is None:
                descartes[motivo] = descartes.get(motivo, 0) + 1
            else:
                d = {"messages": it["messages"] + [{"role": "assistant", "content": txt}], "_chave": chave(it),
                     "_tipo": it["tipo"]}
                if it["tipo"] == "com_tools":
                    d["tools"] = tools
                novos.append(d)
            if i % 50 == 0:
                print(f"  {i}/{len(pendentes)} (aceitos {len(novos)})")

    if not feitos and not novos:
        print("ERRO: nenhum exemplo aceito; nada foi gravado. O vLLM está no ar (./deploy/scripts/subir.sh) "
              f"e servindo a base? Descartes: {descartes}", file=sys.stderr)
        return 1
    args.saida.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.saida.with_suffix(args.saida.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for d in list(feitos.values()) + novos:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    tmp.replace(args.saida)
    total = len(feitos) + len(novos)
    print(f"gravado {args.saida}: {total} exemplos ({len(novos)} novos); descartes: {descartes or 'nenhum'}")
    return 0 if total >= 0.8 * len(plano) else 2


if __name__ == "__main__":
    sys.exit(main())
