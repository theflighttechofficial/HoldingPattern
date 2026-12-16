"""Export the website as static files (GitHub Pages, any static host, or a claude.ai artifact).

The static build has everything the API serves, precomputed: insights, model, the curated
replays, a replay file per recorded day, and one recorded day cut into hourly chunks that
the browser plays in step with the viewer's clock ("simulated live").
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import shutil
import time
from pathlib import Path

from ..config import Config
from .data import HistoryData, jsonable

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
STATIC = HERE / "static"
BASEMAP = HERE.parent / "report" / "basemap.json"


def missing_featured_days(cfg: Config, data: HistoryData) -> dict[str, list[str]]:
    """Featured replays whose raw trace days (UTC) are not in the backfill folder: id -> missing days."""
    from .replays import available_days, local_window

    have = set(available_days(data.raw_dir))
    out = {}
    for f in cfg.get("web", {}).get("featured", []):
        a, b = local_window(cfg, f["start"], f["end"])
        need = sorted({f"{dt.datetime.fromtimestamp(t, dt.timezone.utc):%Y-%m-%d}" for t in (a, b)})
        if [d for d in need if d not in have]:
            out[f["id"]] = [d for d in need if d not in have]
    return out


def _write(path: Path, doc) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(jsonable(doc), separators=(",", ":"))
    path.write_text(text, encoding="utf-8")
    return len(text)


def export_site(cfg: Config, out_dir: str | Path, data: HistoryData, demo_day: str | None = None,
                days: list[str] | None = None, live_step: float = 10.0, day_step: float | None = None,
                live_url: str | None = None, progress=log.info) -> dict:
    if live_url and not live_url.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise ValueError("live_url must be https:// (browsers block an http feed on an https site)")
    out = Path(out_dir)
    missing = missing_featured_days(cfg, data)
    if missing:
        # the build replaces the whole folder, so a featured replay without its traces would lose its aircraft
        raise ValueError("raw traces missing for featured replays: "
                         + "; ".join(f"{fid} needs {', '.join(ds)}" for fid, ds in missing.items())
                         + f". Run hp backfill --date <day> for each first (raw folder: {data.raw_dir}).")
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(STATIC, out)
    web = cfg.get("web", {})
    demo_day = demo_day or web.get("demo_day")
    all_days = data.data_days()
    days = [d for d in (days or all_days) if d in all_days]
    if demo_day not in all_days:
        demo_day = all_days[-1] if all_days else None
    sizes: dict[str, int] = {}
    t0 = time.time()

    (out / "data").mkdir(exist_ok=True)
    shutil.copy(BASEMAP, out / "data" / "basemap.json")

    meta = data.meta()
    meta["days"] = [d for d in meta["days"] if d["date"] in days]
    sizes["meta"] = _write(out / "data" / "meta.json", meta)
    sizes["summary"] = _write(out / "data" / "summary.json", data.summary())
    sizes["model"] = _write(out / "data" / "model.json", data.model())
    # the trees themselves, so "Connect live" can forecast in the browser (loaded only when connecting)
    if (data.model_dir / "asma_model.joblib").exists():
        from ..ml.export import export_model

        sizes["model-trees"] = export_model(data.model_dir, out / "data" / "model-trees.json", None, cfg)["model_bytes"]
    progress(f"meta, summary and model written ({time.time() - t0:.0f}s)")

    for f in meta["featured"]:
        sizes[f"replays/{f['id']}"] = _write(out / "data" / "replays" / f"{f['id']}.json", data.featured(f["id"]))
        progress(f"replay {f['id']} ({time.time() - t0:.0f}s)")

    step = float(day_step or web.get("day_step_s", 30))
    # the demo day first: its hourly chunks share the cached day of positions
    order = ([demo_day] if demo_day in days else []) + [d for d in days if d != demo_day]
    hours = []
    for d in order:
        if d == demo_day:
            for h in range(24):
                doc = data.live_chunk(d, h, live_step)
                if doc and doc.get("tracks"):
                    hours.append(h)
                sizes[f"live/{d}/{h:02d}"] = _write(out / "data" / "live" / d / f"{h:02d}.json", doc)
            progress(f"simulated live day {d}: {len(hours)} hours ({time.time() - t0:.0f}s)")
        doc = data.day(d, step)
        sizes[f"days/{d}"] = _write(out / "data" / "days" / f"{d}.json", doc)
        progress(f"day {d} ({time.time() - t0:.0f}s)")

    site = {"mode": "static", "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "live": demo_day is not None, "demo_day": demo_day, "live_step": live_step, "live_hours": hours,
            "day_step": step}
    if live_url:
        site["live_url"] = live_url.rstrip("/") + "/"
    _write(out / "data" / "site.json", site)
    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    progress(f"static site in {out}: {total / 1e6:.1f} MB, {sum(1 for p in out.rglob('*') if p.is_file())} files")
    return {"out": str(out), "bytes": total, "sizes": sizes, "site": site}
