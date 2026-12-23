// T-079: builds the frontend and reports, per HTML page, the JS and CSS bytes it loads before first paint
// (raw and gzip), plus every chunk in dist/assets. Usage: node scripts/perf/bundle_report.mjs [--out file.json] [--no-build]
import { execSync } from 'node:child_process';
import { readFileSync, writeFileSync, readdirSync, existsSync } from 'node:fs';
import { gzipSync } from 'node:zlib';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const front = join(root, 'frontend');
const dist = join(front, 'dist');
const args = process.argv.slice(2);
const outAt = args.indexOf('--out');
const out = outAt >= 0 ? args[outAt + 1] : join(root, 'scripts', 'perf', 'bundle_report.json');

if (!args.includes('--no-build')) execSync('npx vite build', { cwd: front, stdio: 'inherit' });

const size = file => {
  const buf = readFileSync(file);
  return { raw: buf.length, gzip: gzipSync(buf, { level: 9 }).length };
};
const add = (a, b) => ({ raw: a.raw + b.raw, gzip: a.gzip + b.gzip });
const zero = () => ({ raw: 0, gzip: 0 });

const pages = {};
for (const html of readdirSync(dist).filter(f => f.endsWith('.html'))) {
  const text = readFileSync(join(dist, html), 'utf-8');
  // Everything the page asks for up front: module entry, modulepreloads, stylesheets, classic scripts
  const urls = [...text.matchAll(/<(?:script[^>]*\ssrc|link[^>]*rel="(?:stylesheet|modulepreload)"[^>]*\shref)="(\/[^"]+\.(?:js|css))"/g)]
    .map(m => m[1]);
  const page = { js: zero(), css: zero(), files: {} };
  for (const url of new Set(urls)) {
    const file = join(dist, url);
    if (!existsSync(file)) continue;
    const s = size(file);
    page.files[url] = s;
    page[url.endsWith('.css') ? 'css' : 'js'] = add(page[url.endsWith('.css') ? 'css' : 'js'], s);
  }
  page.total = add(page.js, page.css);
  pages[html] = page;
}

const chunks = {};
let all = zero();
for (const f of readdirSync(join(dist, 'assets')).filter(f => /\.(js|css)$/.test(f)).sort()) {
  chunks[f] = size(join(dist, 'assets', f));
  all = add(all, chunks[f]);
}

const report = { built: new Date().toISOString(), pages, chunks, allChunks: all };
writeFileSync(out, JSON.stringify(report, null, 2) + '\n');

const kb = n => (n / 1024).toFixed(1).padStart(7);
console.log('\npage                        JS raw  JS gz   CSS raw CSS gz  (KB, loaded before first paint)');
for (const [name, p] of Object.entries(pages))
  console.log(name.padEnd(26), kb(p.js.raw), kb(p.js.gzip), kb(p.css.raw), kb(p.css.gzip));
console.log(`all chunks: ${kb(all.raw)} KB raw, ${kb(all.gzip)} KB gzip. Report: ${out}`);
