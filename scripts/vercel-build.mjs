// Vercel build: publish the prebuilt site (./site) to ./dist and switch on the "Connect live" button,
// which talks to this deployment's own /api/live function. Run locally with:  node scripts/vercel-build.mjs
import { cpSync, existsSync, readFileSync, rmSync, writeFileSync, statSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

const SRC = 'site';
const OUT = 'dist';
const required = ['index.html', 'app.css', 'js/app.js', 'js/map.js', 'js/timeline.js', 'js/engine.js',
  'data/site.json', 'data/meta.json', 'data/summary.json', 'data/model.json', 'data/basemap.json'];

const missing = required.filter(f => !existsSync(join(SRC, f)));
if (missing.length) {
  console.error(`Build failed: ${SRC}/ is missing ${missing.join(', ')}. Rebuild it with: hp export-site`);
  process.exit(1);
}
rmSync(OUT, { recursive: true, force: true });
cpSync(SRC, OUT, { recursive: true });
rmSync(join(OUT, 'vercel.json'), { force: true }); // the repository's vercel.json configures the project

const sitePath = join(OUT, 'data', 'site.json');
const site = JSON.parse(readFileSync(sitePath, 'utf8'));
site.live_api = 'api/live';
site.build = { commit: (process.env.VERCEL_GIT_COMMIT_SHA || 'local').slice(0, 7), time: new Date().toISOString() };
writeFileSync(sitePath, JSON.stringify(site));

let files = 0, bytes = 0;
const walk = d => { for (const f of readdirSync(d)) { const p = join(d, f); const s = statSync(p); if (s.isDirectory()) walk(p); else { files++; bytes += s.size; } } };
walk(OUT);
console.log(`Site ready in ${OUT}/: ${files} files, ${(bytes / 1e6).toFixed(1)} MB; live mode via /api/live`);
