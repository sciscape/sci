// Build the optional CLI renderer from a Sciscape checkout with npm ci run in web/.
import { execFileSync } from 'node:child_process';
import { readFile, readdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { basename, join, resolve } from 'node:path';
import { gzipSync } from 'node:zlib';

if (!process.argv[2]) throw new Error('Usage: node tools/build-paper-renderer.mjs /path/to/sciscape');
const root = resolve(process.argv[2]);
const web = join(root, 'web');
const { build } = createRequire(join(web, 'package.json'))('esbuild');
const built = await build({
  stdin: { contents: 'export { renderPaper } from "@sciscape/paper";', resolveDir: web },
  bundle: true,
  platform: 'browser',
  format: 'iife',
  globalName: 'SciscapePaper',
  target: 'es2022',
  loader: { '.woff': 'binary' },
  define: { 'import.meta.url': '"file:///sci-renderer/renderer.js"' },
  minify: true,
  metafile: true,
  absWorkingDir: web,
  legalComments: 'eof',
  write: false,
});
const notices = [await readFile(join(root, 'paper', 'LICENSE'), 'utf8')];
const packages = new Set();
for (const input of Object.keys(built.metafile.inputs)) {
  const match = /^(.*node_modules\/(?:@[^/]+\/)?[^/]+)\//.exec(input);
  if (match) packages.add(match[1]);
}
for (const pkg of [...packages].sort()) {
  for (const file of (await readdir(resolve(web, pkg))).sort()) {
    if (/^(license|licence|notice|copying|ofl)([.-].*)?$/i.test(file)) {
      notices.push(`--- ${pkg.replace(/^.*node_modules\//, '')}/${basename(file)} ---\n${await readFile(resolve(web, pkg, file), 'utf8')}`);
    }
  }
}
const revision = execFileSync('git', ['-C', root, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
const output = 'python/pysci/data';
await writeFile(join(output, 'paper-renderer.js.gz'), gzipSync(built.outputFiles[0].contents));
await writeFile(join(output, 'paper-renderer.NOTICES.txt'), `Sciscape renderer source: https://github.com/sciscape/sciscape/tree/${revision}/paper\n\n${notices.join('\n\n').trimEnd()}\n`);
