// Vercel Function: GET /api/metar
// The latest Chennai (VOMM) METARs from aviationweather.gov, for the forecasts the browser makes while a visitor is
// connected live (site/js/predict.js decodes them, exactly as the Python pipeline does). It keeps no state; Vercel's
// CDN caches each answer for 10 minutes, so however many people watch, aviationweather.gov sees about six requests
// an hour. Answer: {station, obs: [{ts, raw}], source}.

const STATION = 'VOMM';
const URL = `https://aviationweather.gov/api/data/metar?ids=${STATION}&format=json&hours=4`;

module.exports = async function handler(req, res) {
  try {
    const r = await fetch(URL, {
      headers: { 'User-Agent': 'HoldingPattern/1.0 (airport delay forecasts; non-commercial)', Accept: 'application/json' },
      signal: AbortSignal.timeout(8000),
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const text = await r.text();
    const data = text ? JSON.parse(text) : [];
    const obs = (Array.isArray(data) ? data : [])
      .filter(m => typeof m.rawOb === 'string' && Number.isFinite(Number(m.obsTime)))
      .map(m => ({ ts: Number(m.obsTime), raw: m.rawOb }))
      .sort((a, b) => a.ts - b.ts);
    res.setHeader('Cache-Control', 'public, max-age=0, s-maxage=600, stale-while-revalidate=1200');
    return res.status(200).json({ station: STATION, obs, source: 'aviationweather.gov' });
  } catch (e) {
    res.setHeader('Cache-Control', 'no-store');
    return res.status(502).json({ error: 'METAR source did not answer', details: String(e.message || e) });
  }
};
