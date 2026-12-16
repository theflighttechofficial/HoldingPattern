"""Website: replay encoding, the live hub, the API and the static export, on a synthetic arrival."""

import datetime as dt
import json
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from test_pipeline import arrival_with_hold

from holdingpattern.processing.analyze import analyze_aircraft, results_to_frames
from holdingpattern.storage.duck import DuckDBStore
from holdingpattern.web import hub as hub_mod
from holdingpattern.web import replays
from holdingpattern.web.data import HistoryData
from holdingpattern.web.export import export_site
from holdingpattern.web.hub import LiveHub, ReplaySource
from holdingpattern.web.server import create_app

T0 = 1_794_200_000.0          # 2026-11-09 10:23 IST
DAY = "2026-11-09"


def decode(track: dict, base: float) -> list[list[float]]:
    """Python twin of the browser's decoder (static/js/timeline.js)."""
    out, acc = [], [0, 0, 0]
    d = track["d"]
    for k in range(0, len(d), 7):
        acc = [acc[0] + d[k], acc[1] + d[k + 1], acc[2] + d[k + 2]]
        out.append([base + acc[0], acc[1] / 1e4, acc[2] / 1e4, d[k + 3], d[k + 4], d[k + 5], d[k + 6]])
    return out


@pytest.fixture(scope="module")
def synthetic(cfg, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("web")
    pos = arrival_with_hold(cfg, t0=T0)
    flights, events = results_to_frames(analyze_aircraft(pos, cfg))
    db = tmp / "hp.duckdb"
    store = DuckDBStore(db)
    store.write("flights", flights)
    store.write("events", events)
    store.con.close()
    raw = tmp / "raw"
    # a local day spans two UTC days; the other days are those of the featured replays (config/maa.yaml)
    for day in ("2026-11-08", DAY, "2026-11-10", "2026-11-14", "2026-11-24", "2026-11-30"):
        (raw / day).mkdir(parents=True)
        (raw / day / "_stats.json").write_text("{}")
    return {"pos": pos, "flights": flights, "events": events, "db": db, "raw": raw, "tmp": tmp}


@pytest.fixture()
def fake_positions(monkeypatch, synthetic):
    def fake(day_dir, lat0, lon0, max_nm):
        return synthetic["pos"] if day_dir.endswith(DAY) else synthetic["pos"].iloc[0:0]

    monkeypatch.setattr(replays, "_day_positions", fake)
    monkeypatch.setattr(hub_mod, "_day_positions", fake)
    return fake


def test_replay_roundtrip_and_phases(cfg, synthetic, fake_positions):
    pos, flights, events = synthetic["pos"], synthetic["flights"], synthetic["events"]
    a, b = float(pos["ts"].min()) - 60, float(pos["ts"].max()) + 60
    doc = replays.build_replay(synthetic["raw"], a, b, cfg, flights, events, step_s=10)
    assert doc["v"] == 2 and len(doc["tracks"]) == 1
    pts = decode(doc["tracks"][0], doc["start"])
    # positions survive the delta encoding to 1e-4 degrees
    for q in (pts[0], pts[len(pts) // 2], pts[-1]):
        row = pos.iloc[(pos["ts"] - q[0]).abs().argmin()]
        assert abs(row["ts"] - q[0]) <= 0.5
        assert abs(q[1] - row["lat"]) < 1e-4 and abs(q[2] - row["lon"]) < 1e-4
    assert all(q[0] > p[0] for p, q in zip(pts, pts[1:]))
    phases = {p[6] for p in pts}
    assert replays.PHASES["holding"] in phases and replays.PHASES["arriving"] in phases
    assert replays.PHASES["ground"] in phases
    hold = next(e for e in doc["events"] if e["type"] == "hold")
    assert hold["path"] and hold["min"] > 5
    assert len(doc["landings"]) == 1 and doc["landings"][0][1] == "07"
    json.dumps(doc)  # plain JSON


def test_hub_replays_through_live_path(cfg, synthetic, fake_positions):
    tz = ZoneInfo(cfg["airport"]["timezone"])
    pos = synthetic["pos"]
    end = float(pos["ts"].max()) + 400
    local = dt.datetime.fromtimestamp(end, tz)
    # a wall clock whose time of day matches the end of the synthetic flight
    clock = [dt.datetime.combine(dt.date(2026, 12, 1), local.time(), tz).timestamp()]
    src = ReplaySource(cfg, synthetic["raw"], [dt.date.fromisoformat(DAY)], warmup_s=4 * 3600, clock=lambda: clock[0])
    hub = LiveHub(cfg, src, model_dir=synthetic["tmp"] / "no-model")
    assert hub.step()
    kinds = {i["kind"] for i in hub.feed}
    assert {"hold_start", "landing"} <= kinds
    landing = next(i for i in hub.feed if i["kind"] == "landing")
    assert landing["c"] == "IGO123" and landing["rw"] == "07"
    clock[0] += 900
    hub.next_tick_wall = 0
    hub.step()
    assert any(i["kind"] == "hold" for i in hub.feed)            # final event once the flight closed
    tick = hub.tick_msg
    assert set(tick) >= {"now", "seq", "ac", "holds", "state"}
    hello = hub.hello()
    json.dumps(hello)
    assert hello["source"]["kind"] == "replay" and hello["tick"]["epoch"] == hub.epoch

    # the polling fallback and CORS, as a site on another origin (Vercel) would use them
    data = HistoryData(cfg, db_path=synthetic["db"], raw_dir=synthetic["raw"], model_dir=synthetic["tmp"] / "no-model",
                       cache_dir=synthetic["tmp"] / "cache-poll")
    client = TestClient(create_app(cfg, data, hub=hub))     # no lifespan: the hub thread is not started
    first = client.get("/api/live/poll", params={"seq": -1, "feed": 0}, headers={"Origin": "https://hp.vercel.app"})
    assert first.headers["access-control-allow-origin"] == "*"
    body = first.json()
    assert body["epoch"] == hub.epoch and body["tick"]["seq"] == hub.seq and body["feed_n"] == hub.feed_n
    assert {i["kind"] for i in body["feed"]} >= {"hold_start", "landing"}
    again = client.get("/api/live/poll", params={"seq": hub.seq, "feed": hub.feed_n}).json()
    assert again["tick"] is None and again["feed"] == []
    assert client.get("/api/live/snapshot").json()["feed_n"] == hub.feed_n
    assert client.get("/data/site.json").json()["live"] is True


def test_api_and_static_export(cfg, synthetic, fake_positions, tmp_path):
    data = HistoryData(cfg, db_path=synthetic["db"], raw_dir=synthetic["raw"], model_dir=tmp_path / "no-model",
                       cache_dir=tmp_path / "cache")
    client = TestClient(create_app(cfg, data, hub=None))
    assert client.get("/data/site.json").json() == {"mode": "api", "live": False, "live_source": None}
    meta = client.get("/api/meta").json()
    assert meta["airport"]["iata"] == "MAA" and [d["date"] for d in meta["days"]] == [DAY]
    assert {r["name"] for r in meta["runways"]} == {"07/25", "12/30"}
    summary = client.get("/api/summary").json()
    assert summary["k"]["arrivals"] == 1 and summary["k"]["holds"] == 1 and summary["chart_hour"].startswith("<svg")
    day = client.get(f"/api/days/{DAY}").json()
    assert day["v"] == 2 and len(day["tracks"]) == 1 and any(e["type"] == "hold" for e in day["events"])
    assert client.get("/api/days/1999-01-01").status_code == 404
    assert client.get("/api/replays/nope").status_code == 404
    assert client.get("/api/live/snapshot").status_code == 503
    assert client.get("/api/model").json() == {"available": False}
    page = client.get("/")
    assert page.status_code == 200 and "HoldingPattern" in page.text
    assert client.get("/js/app.js").status_code == 200

    with pytest.raises(ValueError):
        export_site(cfg, tmp_path / "bad", data, live_url="http://hp.example.com", progress=lambda *_: None)
    res = export_site(cfg, tmp_path / "site", data, live_url="https://hp.example.com", progress=lambda *_: None)
    site = tmp_path / "site"
    conf = json.loads((site / "data" / "site.json").read_text())
    assert conf["live_url"] == "https://hp.example.com/"
    assert not (site / "vercel.json").exists()      # the repository's vercel.json configures Vercel
    assert conf["mode"] == "static" and conf["demo_day"] == DAY and 10 in conf["live_hours"]
    for rel in ("index.html", "app.css", "js/app.js", "js/map.js", "js/timeline.js", "data/meta.json",
                "data/summary.json", "data/basemap.json", f"data/days/{DAY}.json", f"data/live/{DAY}/10.json"):
        assert (site / rel).exists(), rel
    chunk = json.loads((site / "data" / "live" / DAY / "10.json").read_text())
    assert chunk["end"] - chunk["start"] == 3600
    assert res["bytes"] > 0
    assert isinstance(pd.Timestamp(conf["generated"]), pd.Timestamp)
    meta = json.loads((site / "data" / "meta.json").read_text())
    assert meta["judge"]["replay"] == "diwali-diversion" and meta["judge"]["focus"] == "IGO2002"
    assert meta["judge"]["jump_at"] - meta["judge"]["start"] == 480 and meta["judge"]["speed"] == 30


def test_export_refuses_to_drop_featured_replays(cfg, synthetic, tmp_path):
    """The build replaces the site folder: without a featured replay's traces it would lose its aircraft."""
    raw = tmp_path / "raw"
    (raw / DAY).mkdir(parents=True)
    (raw / DAY / "_stats.json").write_text("{}")
    data = HistoryData(cfg, db_path=synthetic["db"], raw_dir=raw, model_dir=tmp_path / "no-model",
                       cache_dir=tmp_path / "cache")
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "keep.txt").write_text("x")
    with pytest.raises(ValueError, match="diwali-diversion needs 2026-11-08"):
        export_site(cfg, tmp_path / "site", data, progress=lambda *_: None)
    assert (tmp_path / "site" / "keep.txt").exists()
