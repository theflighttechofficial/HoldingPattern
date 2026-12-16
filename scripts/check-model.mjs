// Prove the browser forecast equals the Python one: score every test arrival in models/model-check.json with
// site/js/predict.js and the exported trees, and compare with the numbers Python wrote.
//
//   node scripts/check-model.mjs                                   # site/data/model-trees.json + models/model-check.json
//   node scripts/check-model.mjs <model-trees.json> <model-check.json>
//
// Fails (exit 1) when any forecast differs by more than 0.01 min (0.0001 for the hold chance), when a SHAP
// contribution differs by more than 1e-6 min, when a reason sentence differs, when the METAR decoder disagrees,
// or when the turnaround forecast (minutes on the ground, next take-off time) differs by more than 0.01 min.
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const [modelPath, checkPath] = [process.argv[2] || join(ROOT, 'site/data/model-trees.json'), process.argv[3] || join(ROOT, 'models/model-check.json')];
const P = await import(pathToFileURL(join(ROOT, 'src/holdingpattern/web/static/js/predict.js')));

const model = JSON.parse(readFileSync(modelPath, 'utf8'));
const check = JSON.parse(readFileSync(checkPath, 'utf8'));
if (check.version !== model.version) {
  console.error(`model ${model.version} and check file ${check.version} come from different trainings; run hp export-model`);
  process.exit(1);
}
const fc = new P.Forecaster(model);
const nan = v => (v == null ? NaN : v);
const LIMITS = { p10: 0.01, p50: 0.01, p90: 0.01, exp_hold_min: 0.01, hold_prob: 1e-4, exp_fuel_kg: 0.01, exp_co2_kg: 0.03 };
const worst = Object.fromEntries(Object.keys(LIMITS).map(k => [k, 0]));
let mismatchNaN = 0;
const p50s = [];
check.rows.forEach((row, i) => {
  const out = fc.predictVector(row.map(nan), check.typecodes[i]);
  p50s.push(out.p50);
  for (const k of Object.keys(LIMITS)) {
    const a = out[k], b = nan(check.expected[k][i]);
    if (Number.isNaN(a) !== Number.isNaN(b)) { mismatchNaN++; continue; }
    if (!Number.isNaN(a)) worst[k] = Math.max(worst[k], Math.abs(a - b));
  }
});

let contribWorst = 0, reasonBad = 0, firstBad = null;
(check.contrib || []).forEach((expect, i) => {
  const x = check.rows[i].map(nan);
  const got = P.lgbContrib(model.models.explain, x, check.features.length);
  got.forEach((v, k) => { contribWorst = Math.max(contribWorst, Math.abs(v - expect[k])); });
  const named = Object.fromEntries(check.features.map((f, k) => [f, x[k]]));
  const texts = fc.reasons(x, named).map(r => r.text);
  if (JSON.stringify(texts) !== JSON.stringify(check.reasons[i])) { reasonBad++; firstBad ||= { row: i, js: texts, py: check.reasons[i] }; }
});

let metarBad = 0;
for (const m of check.metar || []) {
  const got = P.weatherFeatures(P.decodeMetar(m.raw), 71.0);
  for (const [k, v] of Object.entries(m.decoded)) {
    const a = got[k], b = v == null ? NaN : Number(v);
    if (!(Number.isNaN(a) && Number.isNaN(b)) && a !== b) { metarBad++; console.error(`METAR ${m.raw}: ${k} js=${a} py=${b}`); }
  }
}

// turnaround: inputs built in JS from the JS delay forecast, then both models
const TURN_LIMITS = { turn_min: 0.01, next_takeoff_min: 0.01, depart_prob: 1e-4, inputs: 1e-9 };
const turnWorst = Object.fromEntries(Object.keys(TURN_LIMITS).map(k => [k, 0]));
let turnNaN = 0, turnMissing = 0;
const T = check.turn;
if (model.turnaround && !T) turnMissing = 1;
if (T) {
  const wakeAt = check.features.indexOf('wake_heavy');
  check.rows.forEach((row, i) => {
    const wake = wakeAt >= 0 ? nan(row[wakeAt]) : 0;
    const out = fc.turnaround(p50s[i], T.entry_ts[i], T.unimpeded_s[i], T.callsigns[i], check.typecodes[i], wake);
    if (!out) { turnNaN++; return; }
    const x = P.turnFeatures(model.turnaround, p50s[i], out.eta_ts, T.callsigns[i], check.typecodes[i], wake, model.timezone, model.hour_table);
    x.forEach((v, k) => {
      const b = nan(T.inputs[i][k]);
      if (Number.isNaN(v) !== Number.isNaN(b)) turnNaN++;
      else if (!Number.isNaN(v)) turnWorst.inputs = Math.max(turnWorst.inputs, Math.abs(v - b));
    });
    const pairs = [['turn_min', out.turn_min, T.expected.turn_min[i]], ['depart_prob', out.depart_prob, T.expected.depart_prob[i]],
                   ['next_takeoff_min', out.next_takeoff_ts / 60, nan(T.expected.next_takeoff_ts[i]) / 60]];
    for (const [k, a, b0] of pairs) {
      const b = nan(b0);
      if (Number.isNaN(a) !== Number.isNaN(b)) turnNaN++;
      else if (!Number.isNaN(a)) turnWorst[k] = Math.max(turnWorst[k], Math.abs(a - b));
    }
  });
}

const failed = Object.entries(LIMITS).filter(([k, lim]) => worst[k] > lim).map(([k]) => k);
console.log(`${check.rows.length} test arrivals, model ${model.version}`);
for (const k of Object.keys(LIMITS)) console.log(`  ${k.padEnd(13)} largest difference ${worst[k].toExponential(2)} (limit ${LIMITS[k]})`);
console.log(`  missing values that differ: ${mismatchNaN}`);
if (check.contrib) console.log(`  SHAP contributions (${check.contrib.length} arrivals): largest difference ${contribWorst.toExponential(2)}; reason sentences that differ: ${reasonBad}`);
console.log(`  METAR decoder: ${(check.metar || []).length} reports, ${metarBad} differences`);
if (T) {
  console.log(`  turnaround (${check.rows.length} arrivals):`);
  for (const k of Object.keys(TURN_LIMITS)) console.log(`    ${k.padEnd(17)} largest difference ${turnWorst[k].toExponential(2)} (limit ${TURN_LIMITS[k]})`);
  console.log(`    missing values that differ: ${turnNaN}`);
}
if (turnMissing) console.error('the model has a turnaround forecast but the check file has none; run hp export-model');
const turnFailed = Object.entries(TURN_LIMITS).filter(([k, lim]) => turnWorst[k] > lim).map(([k]) => `turnaround ${k}`);
failed.push(...turnFailed);
if (firstBad) console.error('first reason mismatch', JSON.stringify(firstBad));
if (failed.length || mismatchNaN || contribWorst > 1e-6 || reasonBad || metarBad || turnNaN || turnMissing) {
  console.error(`FAILED${failed.length ? `: ${failed.join(', ')}` : ''}`);
  process.exit(1);
}
console.log('OK: the browser forecast matches Python');
