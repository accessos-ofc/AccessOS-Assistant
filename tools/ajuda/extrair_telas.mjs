#!/usr/bin/env node
// Exporta o menu estático do PWA operacional (desktop e celular) para a ajuda do assistente.
//
// Lê, sem alterar nada no PWA:
//   - src/components/ops/ops-sidebar.model.ts  (OPS_NAVIGATION_GROUPS: grupos e itens do menu lateral);
//   - src/layouts/MobilePorteiroShell.tsx      (NAV_ITEMS da barra inferior e MORE_GROUPS do "Mais").
// Mesma técnica de src/router-navigation.test.ts: esbuild empacota o arquivo e as importações
// viram stubs, menos os módulos de constantes de rota (rótulo e caminho de LPR, interfonia).
//
// Uso:
//   node tools/ajuda/extrair_telas.mjs --pwa ../AccessOS-pwa               # escreve tools/ajuda/telas_pwa.json
//   node tools/ajuda/extrair_telas.mjs --pwa ../AccessOS-pwa --verificar   # falha se o arquivo divergir
// O esbuild vem do node_modules do próprio PWA.

import { execFileSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { runInNewContext } from 'node:vm';

const AQUI = path.dirname(fileURLToPath(import.meta.url));
const SAIDA_PADRAO = path.join(AQUI, 'telas_pwa.json');

function argumento(nome, padrao = null) {
  const i = process.argv.indexOf(nome);
  return i >= 0 ? process.argv[i + 1] : padrao;
}

const pwa = path.resolve(argumento('--pwa', path.join(AQUI, '../../../AccessOS-pwa')));
const saida = path.resolve(argumento('--saida', SAIDA_PADRAO));
const verificar = process.argv.includes('--verificar');
const requirePwa = createRequire(path.join(pwa, 'package.json'));
const { build } = requirePwa('esbuild');

// Módulos que entram de verdade no pacote: só constantes de rota e rótulo.
const CONSTANTES = [
  /features\/analytics-lpr\/navigation$/,
  /features\/reader-intercom\/intercom-session$/,
];

function stub() {
  const f = function () { return stubProxy; };
  return f;
}
const stubProxy = new Proxy(stub(), {
  get: (_alvo, chave) => (chave === '__esModule' ? false : chave === Symbol.toPrimitive ? () => '' : stubProxy),
  apply: () => stubProxy,
  construct: () => stubProxy,
});

async function carregar(arquivo, exportsExtras) {
  const absoluto = path.join(pwa, arquivo);
  let fonte = readFileSync(absoluto, 'utf8');
  if (exportsExtras) fonte += `\nexport { ${exportsExtras.join(', ')} };\n`;
  const plugin = {
    name: 'externos',
    setup(build) {
      build.onResolve({ filter: /.*/ }, (args) => {
        if (args.kind === 'entry-point') return undefined;
        const alvo = args.path.startsWith('@/')
          ? path.join(pwa, 'src', args.path.slice(2))
          : args.path.startsWith('.') ? path.resolve(args.resolveDir, args.path) : null;
        if (alvo && CONSTANTES.some((re) => re.test(alvo.replace(/\\/g, '/')))) {
          return { path: alvo + '.ts' };
        }
        return { path: args.path, external: true };
      });
    },
  };
  const js = (await build({
    stdin: { contents: fonte, resolveDir: path.dirname(absoluto), sourcefile: absoluto, loader: absoluto.endsWith('x') ? 'tsx' : 'ts' },
    bundle: true, platform: 'node', format: 'cjs', jsx: 'automatic', write: false, plugins: [plugin],
    logLevel: 'silent',
  })).outputFiles[0].text;
  const modulo = { exports: {} };
  runInNewContext(js, { module: modulo, exports: modulo.exports, require: () => stubProxy, console });
  return modulo.exports;
}

const desktop = await carregar('src/components/ops/ops-sidebar.model.ts');
const celular = await carregar('src/layouts/MobilePorteiroShell.tsx', ['NAV_ITEMS', 'MORE_GROUPS']);

const telas = {
  versao_formato: 1,
  desktop: desktop.OPS_NAVIGATION_GROUPS.map((g) => ({
    grupo: g.label,
    itens: g.items.map((i) => ({ rota: i.path, rotulo: i.label, exato: i.match === 'exact' })),
  })),
  celular: {
    barra: celular.NAV_ITEMS.map((i) => ({ rota: i.to, rotulo: i.label, exato: Boolean(i.end) })),
    mais: celular.MORE_GROUPS.map((g) => ({
      grupo: g.label,
      itens: g.items.map((i) => ({ rota: i.to, rotulo: i.label, exato: Boolean(i.end) })),
    })),
  },
};

for (const lista of [telas.desktop.flatMap((g) => g.itens), telas.celular.barra, telas.celular.mais.flatMap((g) => g.itens)]) {
  for (const item of lista) {
    if (typeof item.rota !== 'string' || !/^\/(porteiro|admin)\/[a-z0-9/_-]{1,80}$/.test(item.rota) || typeof item.rotulo !== 'string' || !item.rotulo) {
      console.error('item de menu inesperado:', item);
      process.exit(2);
    }
  }
}

let pwaRef = null;
try {
  pwaRef = execFileSync('git', ['-C', pwa, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
} catch {
  pwaRef = null;
}
// pwa_ref fica fora do texto comparado: muda a cada commit do PWA, mesmo sem mudar o menu.
const texto = JSON.stringify(telas, null, 1) + '\n';

if (verificar) {
  let atual = '';
  try {
    const salvo = JSON.parse(readFileSync(saida, 'utf8'));
    delete salvo.pwa_ref;
    atual = JSON.stringify(salvo, null, 1) + '\n';
  } catch {
    atual = '';
  }
  if (atual !== texto) {
    console.error(`${path.relative(process.cwd(), saida)} divergiu do menu do PWA; rode sem --verificar.`);
    process.exit(1);
  }
  console.log('menu do PWA igual ao exportado');
} else {
  writeFileSync(saida, JSON.stringify({ ...telas, pwa_ref: pwaRef }, null, 1) + '\n');
  console.log(`escrito ${path.relative(process.cwd(), saida)} (pwa ${pwaRef ? pwaRef.slice(0, 7) : '?'})`);
}
