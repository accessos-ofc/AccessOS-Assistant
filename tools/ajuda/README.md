# tools/ajuda — corpus da ajuda do assistente (`consultar_ajuda`)

Gera `shared/ajuda/{corpus,telas,MANIFESTO}.json` a partir da Wiki pública
(`AccessOS-infra/wikia`) e do menu do PWA. Desenho: `docs/rodada4/design-ajuda.md` §5-§6.

| Arquivo | Papel |
| --- | --- |
| `allowlist.json` | Seções de operador que podem ir ao modelo. **Lista fechada**: página nova da Wiki só entra quando alguém a coloca aqui. Filtros de linha e de frase por página. Revisão da equipe do assistente |
| `telas_wiki.json` | Tela do PWA → seções da Wiki (ordem da `tela_atual`), sinônimos da busca e rotas filhas (apelidos) |
| `sinonimos.json` | Sinônimos de uma palavra (pergunta e documentos) |
| `extrair_telas.mjs` | Lê o menu do PWA (desktop e celular) com o esbuild do próprio PWA e grava `telas_pwa.json` |
| `construir_corpus.py` | Corta a Wiki em H1/H2/H3 (âncoras iguais às do VitePress), limpa, filtra, varre e grava o corpus |

```bash
make ajuda-corpus       # node extrair_telas.mjs + construir_corpus.py (INFRA=../AccessOS-infra PWA=../AccessOS-pwa)
make ajuda-verificar    # sem escrever: menu, corpus byte a byte, âncoras e recall@3 (eval/busca)
```

O build **falha** (nunca descarta em silêncio) quando: uma página ou âncora da allowlist some da
Wiki; a varredura de negação acha senha, token, IP, porta, `docker exec|run|compose`, `config.env`,
`localhost` ou marcador do chat template; aparece `@`, e-mail ou 11+ dígitos seguidos; uma âncora
não existe no HTML compilado (`wikia-site`); uma rota do menu do PWA não tem entrada em
`telas_wiki.json` (ou o contrário); uma tela aponta para seção fora do corpus.

`shared/ajuda/` fica fora do hash do contrato (`agent/accessos_agente/contrato.py`): mudar a Wiki
não muda ferramenta nem prompt, então não pede retreino nem nova cópia no backend. O agente confere
o `MANIFESTO.json` ao carregar e, se o hash não bater, a ferramenta responde `INDISPONIVEL`.

Atualização: manual (`make ajuda-corpus` + PR), sem job agendado. As lacunas da Wiki para
operadores (telas sem artigo) estão no design-ajuda §11.
