"""Agente do AccessOS Assistant: orquestra o modelo (vLLM) e as ferramentas do backend.

Núcleo só com a biblioteca padrão do Python (3.10+), sem GPU:

- `config`        : configuração lida do ambiente (deploy/.env);
- `contrato`      : shared/tools.json e shared/system_prompt.md, iguais aos do treino;
- `cliente_vllm`  : cliente OpenAI-compatível com streaming e timeouts;
- `orquestrador`  : laço pergunta → ferramentas → resposta (máx. de passos, cancelamento, prazo);
- `executor`      : interface `ExecutorDeFerramentas` e o executor do backend simulado (testes).

A camada de transporte com o backend (namespace `/assistant`) fica separada e só
fala com o núcleo por `orquestrador.responder()`.
"""

VERSAO_AGENTE = "0.1.0"
