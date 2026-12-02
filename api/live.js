// Vercel Function: GET /api/live
// Fetches one snapshot of aircraft from a free ADS-B API and returns it in a compact form. It keeps no state:
// the browser runs the live detectors (site/js/engine.js) on the snapshots it collects while the visitor is
// connected. Vercel's CDN caches each answer for a few seconds, so many viewers cost one upstream call.
//
//   /api/live                      aircraft within 130 NM of Chennai (the original single-airport view)
//   /api/live?tile=K               tile K of the India sweep (250 NM circles); the answer says how many tiles exist
//   /api/live?lat=..&lon=..&r=..   aircraft around a point (an airport the visitor focused), r up to 250 NM
//
// The free APIs rate-limit bursts (adsb.lol sustains roughly one request every 1.5-2 s), so the browser asks for
// one area every 2 s, backs off when it is refused, and every answer is cached at the CDN (tiles for 20 s): the
// upstream load stays under one request a second however many people are watching.

const AIRPORT = { lat: 12.990005, lon: 80.169296 };
const RADIUS_NM = 130;
// India sweep: circles of 250 NM that together cover every Indian airport (mainland, Andaman and Nicobar, Lakshadweep)
const TILES = [
  [32, 75.5], [27, 71.5], [27, 77.5], [27, 83.5], [27, 89.5], [27, 95], [21.5, 70.5], [21.5, 76.5],
  [21.5, 82.5], [21.5, 88.5], [16, 74], [16, 80], [10.5, 76], [10.5, 81], [10.5, 92.7],
];
const TILE_NM = 250;
const SOURCES = {
  adsblol: (lat, lon, r) => `https://api.adsb.lol/v2/point/${lat}/${lon}/${r}`,
  airplaneslive: (lat, lon, r) => `https://api.airplanes.live/v2/point/${lat}/${lon}/${r}`,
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

/** Which area a request asks for. Coordinates are rounded so nearby requests share one cached answer. */
function area(query) {
  const q = query || {};
  if (q.tile !== undefined) {
    const k = Number.parseInt(q.tile, 10);
    if (!(k >= 0 && k < TILES.length)) return { error: `tile must be 0-${TILES.length - 1}` };
    return { lat: TILES[k][0], lon: TILES[k][1], r: TILE_NM, tile: k, maxAge: 20 };
  }
  if (q.lat !== undefined || q.lon !== undefined) {
    const lat = Number(q.lat), lon = Number(q.lon);
    if (!(Math.abs(lat) <= 85 && Math.abs(lon) <= 180)) return { error: 'lat/lon out of range' };
    const r = Math.max(40, Math.min(TILE_NM, Math.round((Number(q.r) || RADIUS_NM) / 10) * 10));
    return { lat: Math.round(lat * 4) / 4, lon: Math.round(lon * 4) / 4, r, maxAge: 4 };
  }
  return { lat: AIRPORT.lat, lon: AIRPORT.lon, r: RADIUS_NM, maxAge: 4 };
}

async function fetchSource(name, a) {
  const r = await fetch(SOURCES[name](a.lat, a.lon, a.r), {
    headers: { 'User-Agent': 'HoldingPattern/1.0 (India airspace analytics; non-commercial)', Accept: 'application/json' },
    signal: AbortSignal.timeout(6000),
  });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  const data = await r.json();
  const now = num(data.now) ? (data.now > 1e11 ? data.now / 1000 : data.now) : Date.now() / 1000;
  const ac = (data.ac || data.aircraft || []).map(compact).filter(Boolean);
  return { now, source: name, ac };
}

module.exports = async function handler(req, res) {
  const a = area(req && req.query);
  if (a.error) { res.setHeader('Cache-Control', 'no-store'); return res.status(400).json({ error: a.error }); }
  const order = String(process.env.LIVE_SOURCES || 'adsblol,airplaneslive').split(',').map(s => s.trim()).filter(s => SOURCES[s]);
  const errors = [];
  for (const name of order) {
    try {
      const body = await fetchSource(name, a);
      body.center = [a.lat, a.lon]; body.r = a.r;
      if (a.tile !== undefined) { body.tile = a.tile; body.tiles = TILES.length; }
      res.setHeader('Cache-Control', `public, max-age=0, s-maxage=${a.maxAge}, stale-while-revalidate=${a.maxAge}`);
      return res.status(200).json(body);
    } catch (e) {
      errors.push(`${name}: ${e.message || e}`);
    }
  }
  res.setHeader('Cache-Control', 'no-store');
  return res.status(502).json({ error: 'No live ADS-B source answered', details: errors });
};

module.exports.compact = compact;
module.exports.area = area;
module.exports.TILES = TILES;
