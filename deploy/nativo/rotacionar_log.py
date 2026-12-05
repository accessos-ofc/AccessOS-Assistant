#!/usr/bin/env python3
"""Grava a entrada padrão num arquivo de log com rotação simples por tamanho.

Uso (só biblioteca padrão, roda com o python3 do host):
    comando 2>&1 | python3 -I rotacionar_log.py [--rotacionar-ao-iniciar] ARQUIVO MAX_BYTES N_ARQUIVOS

- Quando ARQUIVO passa de MAX_BYTES, vira ARQUIVO.1 (o .1 vira .2, ...); mantém
  N_ARQUIVOS antigos e apaga o mais velho. Pior caso em disco: (N+1) x MAX_BYTES.
- --rotacionar-ao-iniciar: a subida começa num arquivo novo, e a primeira linha é
  um marcador "=== accessos-assistant: início ... ===" (teste_carga_lora.sh lê o
  log da subida atual a partir do último marcador).
- Ignora SIGINT/SIGTERM: quem encerra é o fim da entrada (o processo monitorado
  terminou), para não perder as últimas linhas do log.
"""
import os
import signal
import sys
import time


def rotacionar(arquivo: str, n: int) -> None:
    if n <= 0:
        try:
            os.remove(arquivo)
        except FileNotFoundError:
            pass
        return
    for i in range(n - 1, 0, -1):
        origem = "%s.%d" % (arquivo, i)
        if os.path.exists(origem):
            os.replace(origem, "%s.%d" % (arquivo, i + 1))
    if os.path.exists(arquivo):
        os.replace(arquivo, arquivo + ".1")


def main(argv) -> int:
    rot_inicio = False
    if argv and argv[0] == "--rotacionar-ao-iniciar":
        rot_inicio = True
        argv = argv[1:]
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    arquivo, max_bytes, n = argv[0], int(argv[1]), int(argv[2])
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    if rot_inicio and os.path.exists(arquivo) and os.path.getsize(arquivo) > 0:
        rotacionar(arquivo, n)
    saida = open(arquivo, "ab", buffering=0)
    if rot_inicio:
        saida.write(("=== accessos-assistant: início %s pid_pai=%d ===\n"
                     % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), os.getppid())).encode())
    tamanho = saida.tell()
    entrada = sys.stdin.buffer
    while True:
        linha = entrada.readline()
        if not linha:
            break
        if tamanho + len(linha) > max_bytes and tamanho > 0:
            saida.close()
            rotacionar(arquivo, n)
            saida = open(arquivo, "ab", buffering=0)
            tamanho = 0
        saida.write(linha)
        tamanho += len(linha)
    saida.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
