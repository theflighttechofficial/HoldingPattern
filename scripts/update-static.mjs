// Refresh the static snapshot the site shows when nobody is connected live (data/india/snapshot.json).
//
// It runs the same code as a visitor's live session: the Vercel function (api/live.js) for each tile of the
// India sweep, the browser engine (engine.js) for flight phases, holds, landings and routes, and the store's
// merge (store.js), so newer data is added to what the snapshot already holds rather than replacing it.
//
//   node scripts/update-static.mjs                 # 15 minutes, one request every 2 s
//   node scripts/update-static.mjs --minutes 30 --step 2.5
//
// Run it on a schedule (cron, or a CI job that commits the file) and redeploy to refresh the published snapshot.
// Poll politely: the free ADS-B APIs refuse bursts.
import { createRequire } from 'node:module';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const STATIC = join(ROOT, 'src/holdingpattern/web/static');
const TARGETS = [join(STATIC, 'data/india/snapshot.json'), join(ROOT, 'site/data/india/snapshot.json')];
const require = createRequire(import.meta.url);
const handler = require(join(ROOT, 'api/live.js'));
const { LiveEngine, runwayHeadings } = await import(pathToFileURL(join(STATIC, 'js/engine.js')));
const { mergeSnapshot, emptySnapshot } = await import(pathToFileURL(join(STATIC, 'js/store.js')));

const arg = (name, dflt) => { const k = process.argv.indexOf(`--${name}`); return k > 0 ? Number(process.argv[k + 1]) : dflt; };
const MINUTES = arg('minutes', 15), STEP_S = Math.max(1.5, arg('step', 2));
const ROUTES_KEPT = 10;   // per airport, in the published file

function call(query) {
  return new Promise(resolve => {
    const res = { headers: {}, setHeader(k, v) { this.headers[k] = v; }, status(c) { this.code = c; return this; }, json(b) { resolve({ code: this.code, body: b }); return this; } };
    handler({ query }, res).catch(e => resolve({ code: 500, body: { error: String(e) } }));
  });
}

const airports = JSON.parse(readFileSync(join(STATIC, 'data/india/airports.json'), 'utf8')).airports;
const meta = existsSync(join(ROOT, 'site/data/meta.json')) ? JSON.parse(readFileSync(join(ROOT, 'site/data/meta.json'), 'utf8')) : null;
const home = meta ? { ...meta.airport } : { ...airports.find(a => a.icao === 'VOMM') };
const engine = new LiveEngine(home, runwayHeadings(meta ? meta.runways : home.runways), { airports, maxGap: 60 });

const end = Date.now() + MINUTES * 60_000;
let tile = 0, tiles = handler.TILES.length, ok = 0, refused = 0, wait = STEP_S * 1000;
console.log(`Sweeping ${tiles} tiles over India for ${MINUTES} min, one request every ${STEP_S} s`);
while (Date.now() < end) {
  const t0 = Date.now();
  const r = await call({ tile: String(tile) });
  if (r.code === 200 && Array.isArray(r.body.ac)) { engine.ingest(r.body); ok += 1; wait = Math.max(STEP_S * 1000, wait * 0.8); }
  else { refused += 1; wait = Math.min(15000, wait * 1.6); }
  tile = (tile + 1) % tiles;
  if ((ok + refused) % 30 === 0) {
    const t = engine.tick(Date.now() / 1000);
    console.log(`  ${ok} answers, ${refused} refused · ${t.ac.length} aircraft · ${t.holds.filter(h => h.active).length} holding · ${engine.closedHolds.length} holds closed · ${engine.routes.length} arrivals`);
  }
  await new Promise(res => setTimeout(res, Math.max(0, wait - (Date.now() - t0))));
}

const fresh = engine.snapshot(Date.now() / 1000);
const read = p => { try { return JSON.parse(readFileSync(p, 'utf8')); } catch { return null; } };
const merged = mergeSnapshot(read(TARGETS[0]) || emptySnapshot(), fresh);
for (const a of Object.values(merged.airports)) {
  a.routes = (a.routes || []).slice(0, ROUTES_KEPT);
  for (const r of [...(a.inbound || []), ...(a.departing || [])]) delete r.i;   // the published file names flights, not transponders
}
const text = JSON.stringify(merged);
for (const p of TARGETS) {
  if (p.startsWith(join(ROOT, 'site')) && !existsSync(join(ROOT, 'site'))) continue;
  mkdirSync(dirname(p), { recursive: true });
  writeFileSync(p, text);
}
const n = Object.keys(merged.airports).length;
console.log(`Snapshot: ${n} airports, ${Object.values(merged.airports).reduce((s, a) => s + (a.holds?.length || 0), 0)} holds, ` +
  `${Object.values(merged.airports).reduce((s, a) => s + (a.routes?.length || 0), 0)} routes, ${(text.length / 1024).toFixed(0)} KB (${ok} answers, ${refused} refused)`);
