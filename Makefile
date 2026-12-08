# Tarefas manuais do repositório (sem job agendado: a atualização do corpus vai por PR revisado).
INFRA ?= ../AccessOS-infra
PWA ?= ../AccessOS-pwa
PYTHON ?= python3

.PHONY: ajuda-corpus ajuda-verificar ajuda-busca

# Regenera o menu do PWA e o corpus da ajuda (shared/ajuda/). Revise o diff antes do PR.
ajuda-corpus:
	node tools/ajuda/extrair_telas.mjs --pwa $(PWA)
	$(PYTHON) tools/ajuda/construir_corpus.py --wikia $(INFRA)/wikia --site $(INFRA)/wikia-site

# Confere sem escrever: menu do PWA, corpus byte a byte, âncoras na Wiki compilada e recall@3 da busca.
ajuda-verificar:
	node tools/ajuda/extrair_telas.mjs --pwa $(PWA) --verificar
	$(PYTHON) tools/ajuda/construir_corpus.py --wikia $(INFRA)/wikia --site $(INFRA)/wikia-site --verificar
	$(PYTHON) eval/busca/medir.py

ajuda-busca:
	$(PYTHON) eval/busca/medir.py -v
