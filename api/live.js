// Vercel Function: GET /api/live
// Fetches one snapshot of aircraft around Chennai airport from a free ADS-B API and returns it in a compact form.
// It keeps no state: the browser runs the live detectors (static/js/engine.js) on the snapshots it collects while
// the visitor is connected. Vercel's CDN caches each answer for a few seconds, so many viewers cost one upstream call.

const AIRPORT = { lat: 12.990005, lon: 80.169296 };
const RADIUS_NM = 130;
const SOURCES = {
  adsblol: `https://api.adsb.lol/v2/point/${AIRPORT.lat}/${AIRPORT.lon}/${RADIUS_NM}`,
  airplaneslive: `https://api.airplanes.live/v2/point/${AIRPORT.lat}/${AIRPORT.lon}/${RADIUS_NM}`,
};
// same traffic filter as the Python pipeline (config/maa.yaml): airline-style callsigns, no VIP flights, no military
const CALLSIGN = /^[A-Z]{3}[0-9][0-9A-Z]{0,3}$/;
const EXCLUDE_PREFIXES = ['VIP'];

const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);

function compact(ac) {
  const cs = typeof ac.flight === 'string' ? ac.flight.trim() : '';
  if (!ac.hex || num(ac.lat) == null || num(ac.lon) == null) return null;
  if (!CALLSIGN.test(cs) || EXCLUDE_PREFIXES.some(p => cs.startsWith(p))) return null;
  if ((Number(ac.dbFlags) || 0) & 1) return null; // military
  const seen = num(ac.seen_pos) ?? num(ac.seen) ?? 0;
  if (seen > 60) return null;
  const ground = ac.alt_baro === 'ground';
  return [
    String(ac.hex).toLowerCase(), cs, typeof ac.t === 'string' ? ac.t : null,
    Math.round(ac.lat * 1e5) / 1e5, Math.round(ac.lon * 1e5) / 1e5,
    ground ? null : num(ac.alt_baro), ground ? 1 : 0,
    num(ac.gs), num(ac.track) ?? num(ac.true_heading), num(ac.baro_rate) ?? num(ac.geom_rate),
    typeof ac.squawk === 'string' ? ac.squawk : null, Math.round(seen * 10) / 10,
  ];
}

async function fetchSource(name) {
  const r = await fetch(SOURCES[name], {
    headers: { 'User-Agent': 'HoldingPattern/1.0 (Chennai airspace analytics; non-commercial)', Accept: 'application/json' },
    signal: AbortSignal.timeout(6000),
  });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  const data = await r.json();
  const now = num(data.now) ? (data.now > 1e11 ? data.now / 1000 : data.now) : Date.now() / 1000;
  const ac = (data.ac || data.aircraft || []).map(compact).filter(Boolean);
  return { now, source: name, ac };
}

module.exports = async function handler(req, res) {
  const order = String(process.env.LIVE_SOURCES || 'adsblol,airplaneslive').split(',').map(s => s.trim()).filter(s => SOURCES[s]);
  const errors = [];
  for (const name of order) {
    try {
      const body = await fetchSource(name);
      res.setHeader('Cache-Control', 'public, max-age=0, s-maxage=4, stale-while-revalidate=4');
      return res.status(200).json(body);
    } catch (e) {
      errors.push(`${name}: ${e.message || e}`);
    }
  }
  res.setHeader('Cache-Control', 'no-store');
  return res.status(502).json({ error: 'No live ADS-B source answered', details: errors });
};

module.exports.compact = compact;
