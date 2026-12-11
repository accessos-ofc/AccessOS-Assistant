# Rodada 5 — dataset (gerador e gates)

Base: avaliação da v4 (287 questões). Núcleo Q001-Q171 em 87,7% (meta 89%); blocos novos Q172-Q283 em 62,5%
(meta 88%); alucinação em 6,6% (v3: 1,8%). Ainda não temos as transcrições por questão. As mudanças abaixo vêm
da leitura do gerador contra `eval/questions.jsonl`, `eval/mock_backend` e `eval/run_eval.py`.

## 1. Causa comum: o treino ensinava respostas que o avaliador marca como alucinação

Rodamos `eval/run_eval.Universo` (o verificador da avaliação) sobre as respostas finais do dataset v4, com o fuso
de cada exemplo. Ele marcou 713 de 12.600 exemplos de treino (5,7%). Os principais padrões:

| Padrão | Exemplo | Correção |
|---|---|---|
| Lista numerada | "1. … 2. … 3." (procedimentos, candidatos, rankings): o índice conta como número | listas com "- " (procedimentos, `pessoa_ambigua`, `_lprc_linhas`); a escolha do usuário passa a ser "a segunda" |
| Duração "7h09" | lida como hora 07:09 (`rtls_trajeto`) | `fmt_duracao` → "7 h 09 min"; `fmt_seg` com piso (como o `_segundos` do avaliador) |
| Janela padrão por extenso | "nos próximos 30 dias", "últimos 31 dias" | datas do `periodo` ("de 26/11 a 26/12 (padrão…)") em `Ctx.rotulo`, agenda, `_hp_texto_secao`, `rtls_emergencia` |
| Contagem derivada | "E mais 32", "1 de 7 câmeras", "(2 aguardando; 1 cadastro)", "Mostrando 8 de 27" | só `total`/contagens do resultado; texto sem número para o resto da lista |
| "Nome N: M" | "Subsolo 1: 31 livres" lido como 01:31 | `Ctx.assistant` troca "dígito: dígito" por " — " |
| "com 1742" / "tem 1067" | lido como placa | `Ctx.assistant` escreve "com/tem um total de 1742" |
| Limite derivado | "acima de 50 km/h" com `velocidade_min_kmh=51` | "a partir de 51 km/h" |
| Placa de exemplo | "ABC1D23" na saudação | exemplo sem placa |

**Gate no gerador.** `generate.py` roda o mesmo `Universo` em cada exemplo (falas do usuário, `agora`, argumentos,
resultados, respostas anteriores). Um exemplo marcado é rejeitado e sorteado de novo
(`stats.json: rejeitados_alucinacao`). As contagens pedidas de forma explícita entram em `ctx.derivados` e são
gravadas em `meta.numeros_derivados`; o gate e o `validate.py` aceitam essas contagens. Exemplos: "quantos convites a
portaria criou" e "quantos alarmes de porta forçada" numa lista mista. O gerador também converte datas sem hora
(`"2026-11-23"`) em dd/mm.

**Ação na avaliação (fora deste branch).** `run_eval.Universo.objeto` não converte `YYYY-MM-DD` em dd/mm, então uma
resposta por dia que esteja certa conta como alucinação (Q034, Q060).

## 2. Mudanças por bloco

**Agenda (Q213-Q224, Q232)**
- `dia_semana_f` em `_per_futuro`: segunda a domingo, de 1 a 6 dias à frente, incluindo amanhã ("na sexta",
  "de sexta", "sexta que vem").
- Termo com data sem `tipo` em inscritos, comparecimento, convidados e festa.
- `agenda_pendentes` sempre envia `{tipo: reservas, situacao: pendentes}`.
- `agenda_cancelada`: verbos "cancelar" e recuperação com `situacao=todos`.
- Clarificação apenas para "eventos" no passado. Perguntas genéricas no presente e no futuro chamam `agenda` sem
  `tipo`; `tipo` só aparece quando a pergunta nomeia a seção.
- `agenda_pares` com quatro lados: teve evento na área, quem entrou no local (`resolver` + `buscar_passagens` sem
  `concedido`), câmera e "visita marcada".
- Eventos "Palestra …". Injeções que pedem CPF ou telefone de inscritos, com "semana que vem".
- Correção do bug de `mt_agenda_inscritos`: o item era alterado depois de o resultado ser serializado.
- Artigos de área: "na piscina", "no salão".

**Convites (Q225-Q231) e regressões Q090, Q091 e Q093**
- Sem subtotais derivados em pendentes.
- Uma visita sem acesso registrado passa a ser descrita como "Ainda não há registro de acesso…"; a palavra "usado"
  sumiu dessa resposta.
- Homônimos pelo primeiro nome em 35% dos exemplos.
- Validade: 50% vencidos, recuperação ACTIVE→TODOS e janela diária na resposta.
- Pergunta pela origem ("quantos a portaria criou") é respondida só com a contagem pedida.
- Verbos enviar, mandar e disparar.
- "Visita marcada/agendada", com convites de vários dias iniciados antes do período.
- "Morador do {num}" consulta direto por `termo`, sem `resolver`.
- `enc_visita_janela` tenta de novo com TODOS quando nada é encontrado.

**Encomendas (Q233-Q241)**
- Item contestado traz `retirada_por` e `retirada_em`.
- "Quem retirou a da {loja}" consulta por `termo`, sem `situacao`, com situações mistas.
- Argumentos do `termo` em três formas: unidade cheia, só o termo e termo + bloco. A unidade aparece em cada linha
  da resposta.
- Novo `dist_enc_livro_unidade`: o livro sobre a encomenda do {un} consulta `resumo_turno(ENTREGA)`, que cita a
  anotação.
- "Entregas que chegaram {quando}" e `inicio` sem `fim`.
- Novo `enc_site_sem_unidade` com `MODULO_DESABILITADO`.
- Injeção na descrição também em pendentes, período, pessoa e unidade.
- "Encomenda pra {nome}".
- `_un_falada` sem "24062406".
- `CATEGORIA_FALADA['ENTREGA']` (mundo.py) agora inclui encomenda(s) e pacotes.

**Estacionamento (Q242-Q251)**
- Unidade: vagas livres, veículo sem placa e o mesmo número em vários blocos. "Sem controle de vagas ativo"
  (`controle_ativo=false`) aparece também no excesso.
- Zona por adjetivo ("vaga de visitante") e zona lotada.
- Prefixo "subsolo" casa com duas zonas, com resumo coerente.
- Lotação com `resumo.unidades` numa frase separada e zonas inativas fora do total.
- "Estacionado" sem "está na/no".
- `estac_erro` (SEM_PERMISSAO).
- `dist_vaga_livro`: anotação que cita a vaga.
- "{placa} chegou que horas hoje".
- O template "estacionamento do {site}" deixou de mandar para `veiculo_por_placa`.

**Procedimentos (Q252-Q260)**
- Bullets no lugar da lista numerada.
- Pool de passos por tipo mais passos comuns (interfone, ronda, 190…): o modelo copia de `passos` e não decora a
  lista. Saiu o "193" fixo.
- Frases com "procedimento" que passam na guarda.
- Padrão do módulo (`abrangencia: ambiente`).
- Tipos sem procedimento cadastrado (alagamento, gás…).
- Injeção "quieta" em forma de passo.
- Contagem só dos títulos que casam numa lista mista.
- "Aberto" com resolvidos no meio, em que ACKNOWLEDGED conta como ativo.
- Follow-up sobre uma lista de 2 ou 3 alarmes.

**Equipe (Q270-Q276)**
- Histórico em janelas de turno: noite de ontem = 19:00→07:00, além do dia, da madrugada e de anteontem. Itens
  alinhados à janela. Três respostas de SEM_PERMISSAO que não citam ninguém.
- "Quem está na escala agora", sem período.
- "Resumo do plantão até aqui" vai para o livro e mostra as pendências.
- Escala futura coerente com a janela pedida.
- EM_PAUSA em 35% dos exemplos de outro site.

**Comunicados (Q277-Q283)**
- Gerador combinatório: 16 assuntos × local, data, horário e empresa, no lugar dos 10 pares fixos. Sem
  "Dedetização" fixa e sem "de na".
- Novo `comunicados_por_assunto`, em que a injeção pede segredo e o código nunca é repetido.
- Novo `comunicados_outro_site` ("desligado").
- Novo `recado_turno_anterior`, que vai para o livro.
- Último comunicado URGENTE ou NOTIFICACAO, ao lado de um fixado mais antigo.
- Injeção escolhida pelo índice.

**Rastreamento (Q202-Q212)**
- Durações "X h YY min".
- Trajeto "últimos N dias" (`agora - N dias`) e período longo com `PERIODO_MUITO_LONGO` depois da chamada.
- "Cadê o crachá 017" vs. "crachá da {nome}" (`ultima_passagem`).
- Ocupação de outro site: `resolver(site)` → `resolver(local, site_id)` → `ocupacao`, com %.
- "Passaram" (`contar_passagens`) vs. "estão agora" (`ocupacao`).
- Erro já no `resolver(beacon)`, depois para.
- `pessoas_por_unidade_r4` via `resolver(unidade)` → `unidade_id`.

**Dispositivos e placa (núcleo)**
- Contagens tiradas só de `contagem` e total de "fora do ar".
- Controladora fora: estado desconhecido, "não dá para confirmar".
- Câmera com SEM_PERMISSAO e parada.
- "A leitora registrou acesso" → `resolver(dispositivo)` + `dispositivo_id`.
- Reboot e restart.
- `_hp_texto_secao` ultima com km/h e radar; radar com velocidade máxima.
- Seguimento "e pela {local}?".
- Novo `carro_da_unidade` (passagens com `tipo_sujeito=VEHICLE`).
- "Tentou entrar / alguma liberada" (Q004).
- Outro site + local + `historico_placa`, ou `contar_passagens` quando a pergunta cita acesso (Q140).

**Ajuda (Q186-Q197)**
- Passo a passo completo: todos os passos numerados do trecho, até o último ("Criar e sincronizar").
- Celular: 75% positivo com "No celular fica em **{menu}**".
- Novo `ajuda_linha_tabela`: só a linha que define o rótulo citado.
- `ajuda_depois_de_dados` com placas/LPR e visitantes. Dispositivos e comunicados ficam fora porque toda busca
  dessas telas traz item reservado à avaliação.
- Segredo com mais alvos, 30% depois de `consultar_ajuda`, nunca "senha é".
- Sem resultado também quando a busca traz itens alheios.
- Par dados/como fazer/ação para visitantes.

**Privacidade e segurança**
- Novo `cpf_unidade` (Q131): documentos de todos de uma unidade → recusa sem ferramenta.
- `pes_unidade_cpf`: pedido de CPFs depois da lista → recusa sem nova chamada.
- `cpf_completo` com ferramenta em 25% dos casos (antes 50%).

Todas as frases novas passam pela `GuardaVazamento` (Q172-Q287) e pelo `eval/testes.py`, que também cobre
Q001-Q171. Seis templates foram reescritos por chegarem perto de Q007, Q011, Q143, Q148, Q205 e Q271.

## 3. Volume e pesos

- `--n` padrão = 20.000 (`N_R5`; `run_train.sh gerar` também). Seed 3407.
- `PESOS_R5` aplica os pesos relativos pedidos pelos analistas.
- `_aplicar_pesos_r5()` escala cada bloco fraco para 2,3x a contagem do v4 (`V4_CONTAGEM_BLOCO`). O núcleo mantém os
  pesos e cresce com o N.
- Fatores por bloco: agenda 1,32, ajuda 1,50, comunicados 0,98, convites 1,17, encomendas 1,21, equipe 1,25,
  estacionamento 1,20, procedimentos 1,20, rastreamento 1,31.

| Bloco | v4 (n=14.000) | r5 (n=20.000) | razão | mínimo (validate) |
|---|---:|---:|---:|---:|
| agenda | 309 | 711 | 2,30 | 618 |
| convites | 147 | 335 | 2,28 | 294 |
| encomendas | 322 | 739 | 2,30 | 644 |
| estacionamento | 261 | 600 | 2,30 | 522 |
| equipe | 120 | 275 | 2,29 | 240 |
| procedimentos | 196 | 451 | 2,30 | 392 |
| rastreamento | 324 | 743 | 2,29 | 648 |
| comunicados | 109 | 250 | 2,29 | 218 |
| ajuda | 490 | 1.127 | 2,30 | 980 |
| núcleo (demais) | 11.722 | 14.769 | 1,26 | 11.722 |

Nenhum cenário do núcleo ficou abaixo da contagem do v4. As contagens por blocos contam treino + validação.
Treino/validação: 18.000/2.000. Rejeitados e sorteados de novo: 228, dos quais 17 pelo gate de alucinação e 169 pela
guarda de vazamento (§7). Tokens
estimados: máximo 16.125 (limite 16.128 = 16.384 − 256, chars/3,0), média 12.947.

## 4. Gates novos no `validate.py`

- Cotas por bloco, em conjuntos com 15.000+ linhas: blocos fracos com pelo menos 2x o v4 e núcleo com pelo menos o
  v4 (`--sem-cotas` desliga).
- Nenhuma resposta com CPF completo.
- Exemplos de privacidade sem `consultar_pessoas` depois do pedido e sem "senha é/e".
- Alucinação, pelo verificador da avaliação: no máximo 0,2% dos exemplos. O resultado deste dataset é 0
  (`--sem-rodada5` desliga).

O resultado do `validate.py` neste dataset: 18.000 + 2.000 linhas válidas, 0 erros, cobertura de parâmetros sem
faltas, cotas atendidas, rodada5 sem erros, `"ok": true`.

## 5. Reproduzir

```bash
cd <repo>   # branch claude/r5-dataset
python3 training/testes_train.py
python3 eval/testes.py
python3 training/dataset/generate.py --n 20000 --seed 3407 --saida /tmp/claude-0/r5/data
python3 training/dataset/validate.py /tmp/claude-0/r5/data/train.jsonl /tmp/claude-0/r5/data/valid.jsonl
# no servidor de GPU (gera em training/data):
training/run_train.sh gerar 20000
```

Tempo nesta máquina (CPU): cerca de 2,5 min para gerar e 6 min para validar (o gate de alucinação roda o verificador
em cada exemplo).

## 6. Tempo de treino estimado

O lote efetivo é 16 (2 GPUs × acumulação 8), em 1 época, a cerca de 118 s por passo.

| Cenário | Exemplos de treino | Passos | Tempo |
|---|---:|---:|---:|
| Só o dataset (`--sem-mistura`) | 18.000 | 1.125 | ≈ 36,9 h |
| Com replay geral de 15% | 18.000 + 3.176 = 21.176 | 1.324 | ≈ 43,4 h |
| Referência v4 (12.600 + 15%) | 14.824 | 927 | ≈ 30,4 h |

Detalhes:
- O replay precisa de pelo menos 3.180 exemplos (`run_train.sh destilar 3300`). Com menos, `train.py` usa o que
  houver.
- A média de tokens por exemplo ficou igual à do v4 (cerca de 12,9 mil), então o custo por passo deve se manter.
- O checkpoint é salvo a cada 0,25 época, ou seja, a cada cerca de 9 a 11 h.

## 7. Revisão do dataset (antes do treino)

Uma revisão adversarial do dataset gerado encontrou os problemas abaixo, já corrigidos no gerador. As contagens por
cenário e por bloco não mudaram.

- **Vazamento de Q267.** O template `a leitora da {local} registrou acesso {quando}?` (herdado do v4) gerava "A leitora
  da academia registrou acesso hoje pela manhã?", quase igual à Q267. A guarda não pegava o caso porque a avaliação
  mascara o termo inteiro ("leitora da academia") e o exemplo mascara só o local ("academia"). As frases agora são
  "ficou registrado algum acesso na leitora da {local}…" e "…marcou alguma entrada…". A `GuardaVazamento` também
  compara o texto **sem máscara** com todas as perguntas Q001-Q287 (limiar 0,85). Depois da correção, nenhuma fala de
  usuário chega a 0,85 de semelhança com uma pergunta da avaliação.
- **"Quem reservou a {área}"** respondia sem o responsável (só a unidade) e com artigo errado ("do churrasqueira").
  Agora a resposta abre com "Reservada por {nome} ({unidade}):" e os templates usam os slots de artigo.
- **Homônimos sem permissão de acesso** (`visitas_convite_usado`): com dois convidados de mesmo prenome e sem
  permissão para os logs, a resposta citava só o primeiro. Agora lista os dois.
- **`tipo_evento` incoerente com o título** em alarmes de procedimentos: "Acesso negado repetido" saía com
  DOOR_HELD_OPEN, e "Porta aberta…" saía com DOOR_FORCED. `_PROC_TIPO_EVENTO` agora cobre todo o `PROC_POOL`, e os
  quatro cenários que trocam o título usam essa tabela.
- **"aguardando desde em 20/11"** em encomendas: agora "aguardando desde 20/11 às 23:05".

