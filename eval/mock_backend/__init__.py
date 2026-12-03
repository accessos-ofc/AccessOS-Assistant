"""Backend simulado das ferramentas do AccessOS Assistant (somente biblioteca padrão).

Uso como módulo:

    import sys; sys.path.insert(0, "eval")
    from mock_backend import executar, mundo_padrao
    executar("ultima_passagem", {"placa": "RVK3B17"}, "operador")

Uso como servidor HTTP (127.0.0.1): `python3 -m mock_backend servir` dentro de eval/.
"""

from .ferramentas import (Backend, ErroFerramenta, backend_padrao, carregar_tools, erros_de_argumentos,
                          executar, normalizar, normalizar_placa, validador_saida)
from .mundo import AGORA, FUSO, FUSO_NOME, Mundo, mundo_padrao

__all__ = [
    "AGORA", "FUSO", "FUSO_NOME", "Backend", "ErroFerramenta", "Mundo", "backend_padrao", "carregar_tools",
    "erros_de_argumentos", "executar", "mundo_padrao", "normalizar", "normalizar_placa", "validador_saida",
]
