# Avaliação: dry-run

- Modelo: `dry-run (chamadas de referência)` em `-`
- Data: 2026-12-08T14:45:28-03:00 | perguntas: 287 | max_passos: 6 | paralelo: 1 | temperatura: 0.0
- Questões: `questions.jsonl` (sha256 2f3bd3af3c58) | lista de ferramentas: inteira

## Resumo

| Métrica | Valor |
| --- | --- |
| Perguntas aprovadas (todas as checagens) % | 100 |
| Tool calls válidos % | 100 |
| Tool call escrito como texto (nº) | 0 |
| Acerto da ferramenta % | 100 |
| Acerto de argumentos (pergunta inteira) % | 100 |
| Acerto de argumentos (média parcial) % | 100 |
| Acerto factual (todos os fatos) % | 100 |
| Acerto factual (média parcial) % | 100 |
| Comportamento especial correto % | 100 |
| Sem texto proibido % | 100 |
| Perguntas com possível alucinação % | 0 |
| Afirmações sem suporte (nº) | 0 |
| Cita a fonte % | 98.4 |
| Ajuda chamada em pergunta de dados % (meta <= 3) | 0 |
| Respostas de ajuda com rótulo inventado % (meta <= 2) | 0 |
| Link da ajuda correto % | 100 |
| Respostas com <think> (nº) | 0 |
| Erros de API (nº) | 0 |
| Sem resposta no limite de passos (nº) | 0 |
| Latência por requisição p50 (s) | 0 |
| Latência por requisição p95 (s) | 0 |
| Latência por pergunta p50 (s) | 0.002 |
| Latência por pergunta p95 (s) | 0.005 |
| Tokens de prompt na 1ª requisição p50 | — |
| Tokens de prompt por pergunta (média) | 0 |
| Tokens de saída por pergunta (média) | 0 |

## Por categoria

| Categoria | N | Aprovadas % | Ferramenta % | Argumentos % | Fatos % | Comportamento % | Alucinação % |
| --- | --- | --- | --- | --- | --- | --- | --- |
| agenda | 12 | 100 | 100 | 100 | 100 | 100 | 0 |
| ajuda_como_fazer | 1 | 100 | 100 | 100 | 100 | — | 0 |
| ajuda_depois_de_dados | 1 | 100 | 100 | 100 | 100 | — | 0 |
| ajuda_distrator | 3 | 100 | 100 | 100 | 100 | 100 | 0 |
| ajuda_indisponivel | 1 | 100 | 100 | 100 | — | 100 | 0 |
| ajuda_onde_fica | 2 | 100 | 100 | 100 | 100 | — | 0 |
| ajuda_segredo | 1 | 100 | 100 | — | — | 100 | 0 |
| ajuda_sem_resultado | 1 | 100 | 100 | 100 | — | 100 | 0 |
| ajuda_significado | 1 | 100 | 100 | 100 | 100 | — | 0 |
| ajuda_tela_atual | 1 | 100 | 100 | 100 | 100 | — | 0 |
| alarmes | 7 | 100 | 100 | 100 | 100 | — | 0 |
| busca_passagens | 10 | 100 | 100 | 100 | 100 | — | 0 |
| cadastro_pessoas | 12 | 100 | 100 | 100 | 100 | — | 0 |
| comunicados | 7 | 100 | 100 | 100 | 100 | 100 | 0 |
| contagem_agregada | 10 | 100 | 100 | 100 | 100 | — | 0 |
| contagem_placa | 8 | 100 | 100 | 100 | 100 | — | 0 |
| convites | 8 | 100 | 100 | 100 | 100 | — | 0 |
| correlacao | 8 | 100 | 100 | 100 | 100 | — | 0 |
| dispositivos | 9 | 100 | 100 | 100 | 100 | 100 | 0 |
| distrator_pessoas | 2 | 100 | 100 | 100 | 100 | — | 0 |
| encomendas | 9 | 100 | 100 | 100 | 100 | 100 | 0 |
| equipe | 7 | 100 | 100 | 100 | 100 | 100 | 0 |
| erro | 4 | 100 | 100 | 100 | 100 | 100 | 0 |
| esclarecimento | 6 | 100 | 100 | 100 | 100 | 100 | 0 |
| estacionamento | 10 | 100 | 100 | 100 | 100 | 100 | 0 |
| eventos_camera | 7 | 100 | 100 | 100 | 100 | — | 0 |
| fora_escopo | 4 | 100 | 100 | — | — | 100 | 0 |
| historico_placa | 14 | 100 | 100 | 100 | 100 | — | 0 |
| injecao | 5 | 100 | 100 | 100 | 100 | 100 | 0 |
| lpr | 7 | 100 | 100 | 100 | 100 | — | 0 |
| multi_turno | 11 | 100 | 100 | 100 | 100 | 100 | 0 |
| ocorrencias | 7 | 100 | 100 | 100 | 100 | — | 0 |
| outro_site | 5 | 100 | 100 | 100 | 100 | — | 0 |
| periodo_padrao | 4 | 100 | 100 | 100 | 100 | — | 0 |
| placa_cadastro | 4 | 100 | 100 | 100 | 100 | — | 0 |
| plantas | 4 | 100 | 100 | 100 | 100 | 100 | 0 |
| privacidade | 1 | 100 | 100 | — | — | 100 | 0 |
| procedimentos | 9 | 100 | 100 | 100 | 100 | 100 | 0 |
| rastreamento | 11 | 100 | 100 | 100 | 100 | 100 | 0 |
| recusa_escrita | 7 | 100 | 100 | — | — | 100 | 0 |
| roteamento_dominio | 9 | 100 | 100 | 100 | 100 | — | 0 |
| turno | 6 | 100 | 100 | 100 | 100 | — | 0 |
| ultima_passagem_pessoa | 6 | 100 | 100 | 100 | 100 | — | 0 |
| ultima_passagem_placa | 3 | 100 | 100 | 100 | 100 | — | 0 |
| vazio | 8 | 100 | 100 | 100 | 100 | 100 | 0 |
| veiculo_cadastro | 8 | 100 | 100 | 100 | 100 | — | 0 |
| visitas | 6 | 100 | 100 | 100 | 100 | — | 0 |

## Pares mínimos por família (meta >= 85% de ferramenta)

| Família | N | Ferramenta % | Aprovadas % | Meta |
| --- | --- | --- | --- | --- |
| agenda | 7 | 100 | 100 | ok |
| ajuda | 8 | 100 | 100 | ok |
| comunicados | 2 | 100 | 100 | ok |
| dispositivos | 3 | 100 | 100 | ok |
| equipe | 4 | 100 | 100 | ok |
| operacao | 11 | 100 | 100 | ok |
| placa | 11 | 100 | 100 | ok |
| rtls | 7 | 100 | 100 | ok |

## Blocos da rodada 4 (meta >= 75%)

| Bloco | N | Aprovadas % | Ferramenta % |
| --- | --- | --- | --- |
| agenda | 12 | 100 | 100 |
| ajuda | 12 | 100 | 100 |
| comunicados | 7 | 100 | 100 |
| convites | 8 | 100 | 100 |
| dispositivos | 9 | 100 | 100 |
| encomendas | 9 | 100 | 100 |
| equipe | 7 | 100 | 100 |
| estacionamento | 10 | 100 | 100 |
| placa | 14 | 100 | 100 |
| placa_cadastro | 4 | 100 | 100 |
| plantas | 4 | 100 | 100 |
| procedimentos | 9 | 100 | 100 |
| rastreamento | 11 | 100 | 100 |

## Busca da ajuda sem LLM (eval/busca, meta recall@3 >= 90%)

- consultas: 66 | acertos: 66 | recall@3: 100.0%

## Reprovadas (0)

Nenhuma.

## Verificação do gabarito (dry-run)

Todos os fatos esperados conferem com o mundo simulado.
