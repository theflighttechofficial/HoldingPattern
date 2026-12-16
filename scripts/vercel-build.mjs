// Vercel build: publish the prebuilt site (./site) to ./dist and switch on the "Connect live" button,
// which talks to this deployment's own /api/live function (the focused airport and the India sweep). Run locally with:  node scripts/vercel-build.mjs
import { cpSync, existsSync, readFileSync, rmSync, writeFileSync, statSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

const SRC = 'site';
const OUT = 'dist';
const required = ['index.html', 'app.css', 'js/app.js', 'js/map.js', 'js/timeline.js', 'js/engine.js',
  'js/store.js', 'js/explore.js', 'js/ref.js', 'js/predict.js',
  'data/site.json', 'data/meta.json', 'data/summary.json', 'data/model.json', 'data/basemap.json',
  'data/world.json', 'data/india/airports.json', 'data/india/navaids.json'];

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
site.metar_api = 'api/metar';   // the latest Chennai METARs, for the forecasts made in the browser
site.build = { commit: (process.env.VERCEL_GIT_COMMIT_SHA || 'local').slice(0, 7), time: new Date().toISOString() };
writeFileSync(sitePath, JSON.stringify(site));
// the static store's starting point; an empty one is fine (live sessions fill it in)
const snapPath = join(OUT, 'data', 'india', 'snapshot.json');
if (!existsSync(snapPath)) writeFileSync(snapPath, JSON.stringify({ version: 1, generated: 0, source: null, airports: {} }));

let files = 0, bytes = 0;
const walk = d => { for (const f of readdirSync(d)) { const p = join(d, f); const s = statSync(p); if (s.isDirectory()) walk(p); else { files++; bytes += s.size; } } };
walk(OUT);
if (!existsSync(join(OUT, 'data', 'model-trees.json'))) console.warn('No data/model-trees.json: Connect live works, but without forecasts (run hp export-model).');
console.log(`Site ready in ${OUT}/: ${files} files, ${(bytes / 1e6).toFixed(1)} MB; live mode via /api/live`);
