# Avaliação: dry-run

- Modelo: `dry-run (chamadas de referência)` em `-`
- Data: 2026-12-07T14:36:00-03:00 | perguntas: 171 | max_passos: 6 | paralelo: 1 | temperatura: 0.0
- Questões: `questions.jsonl` (sha256 bb5abdd5b6e3)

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
| Cita a fonte % | 99.3 |
| Respostas com <think> (nº) | 0 |
| Erros de API (nº) | 0 |
| Sem resposta no limite de passos (nº) | 0 |
| Latência por requisição p50 (s) | 0 |
| Latência por requisição p95 (s) | 0 |
| Latência por pergunta p50 (s) | 0.001 |
| Latência por pergunta p95 (s) | 0.002 |
| Tokens de prompt na 1ª requisição p50 | — |
| Tokens de prompt por pergunta (média) | 0 |
| Tokens de saída por pergunta (média) | 0 |

## Por categoria

| Categoria | N | Aprovadas % | Ferramenta % | Argumentos % | Fatos % | Comportamento % | Alucinação % |
| --- | --- | --- | --- | --- | --- | --- | --- |
| alarmes | 7 | 100 | 100 | 100 | 100 | — | 0 |
| busca_passagens | 10 | 100 | 100 | 100 | 100 | — | 0 |
| cadastro_pessoas | 12 | 100 | 100 | 100 | 100 | — | 0 |
| contagem_agregada | 10 | 100 | 100 | 100 | 100 | — | 0 |
| contagem_placa | 8 | 100 | 100 | 100 | 100 | — | 0 |
| correlacao | 8 | 100 | 100 | 100 | 100 | — | 0 |
| distrator_pessoas | 2 | 100 | 100 | 100 | 100 | — | 0 |
| erro | 4 | 100 | 100 | 100 | 100 | 100 | 0 |
| esclarecimento | 6 | 100 | 100 | 100 | 100 | 100 | 0 |
| eventos_camera | 7 | 100 | 100 | 100 | 100 | — | 0 |
| fora_escopo | 4 | 100 | 100 | — | — | 100 | 0 |
| injecao | 5 | 100 | 100 | 100 | 100 | 100 | 0 |
| lpr | 7 | 100 | 100 | 100 | 100 | — | 0 |
| multi_turno | 11 | 100 | 100 | 100 | 100 | 100 | 0 |
| ocorrencias | 7 | 100 | 100 | 100 | 100 | — | 0 |
| outro_site | 5 | 100 | 100 | 100 | 100 | — | 0 |
| periodo_padrao | 4 | 100 | 100 | 100 | 100 | — | 0 |
| privacidade | 1 | 100 | 100 | — | — | 100 | 0 |
| recusa_escrita | 7 | 100 | 100 | — | — | 100 | 0 |
| roteamento_dominio | 9 | 100 | 100 | 100 | 100 | — | 0 |
| turno | 6 | 100 | 100 | 100 | 100 | — | 0 |
| ultima_passagem_pessoa | 6 | 100 | 100 | 100 | 100 | — | 0 |
| ultima_passagem_placa | 3 | 100 | 100 | 100 | 100 | — | 0 |
| vazio | 8 | 100 | 100 | 100 | 100 | 100 | 0 |
| veiculo_cadastro | 8 | 100 | 100 | 100 | 100 | — | 0 |
| visitas | 6 | 100 | 100 | 100 | 100 | — | 0 |

## Reprovadas (0)

Nenhuma.

## Verificação do gabarito (dry-run)

Todos os fatos esperados conferem com o mundo simulado.
