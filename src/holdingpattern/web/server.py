"""FastAPI app: REST API, Server-Sent Events for the live view, and the static website."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ..config import Config
from .data import HistoryData, jsonable

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


def _sse(event: str, data) -> bytes:
    payload = json.dumps(jsonable(data), separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n".encode()


def cors_origins_from(cfg: Config, override: list[str] | None = None) -> list[str]:
    """Origins allowed to call the API from a browser (a site on Vercel or GitHub Pages reading the live feed).
    ``web.cors_origins`` is a list or a comma-separated string (``HP_WEB__CORS_ORIGINS=https://a.vercel.app``)."""
    value = override if override else cfg.get("web", {}).get("cors_origins", ["*"])
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",") if v.strip()]
    return list(value) or ["*"]


def create_app(cfg: Config, data: HistoryData, hub=None, cors_origins: list[str] | None = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_app):
        if hub is not None:
            hub.start()
        yield
        if hub is not None:
            hub.stop()

    app = FastAPI(title="HoldingPattern", version="1.0", docs_url="/api/docs", redoc_url=None,
                  openapi_url="/api/openapi.json", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    # read-only public API: any listed origin may GET it, no cookies or credentials involved
    app.add_middleware(CORSMiddleware, allow_origins=cors_origins_from(cfg, cors_origins), allow_methods=["GET"],
                       allow_headers=["*"], allow_credentials=False, max_age=3600)
    app.state.hub = hub
    app.state.data = data

    # ------------------------------------------------------------------ site mode (read by the frontend)
    @app.get("/data/site.json")
    def site() -> dict:
        return {"mode": "api", "live": hub is not None,
                "live_source": None if hub is None else hub.source.describe()}

    @app.get("/data/basemap.json")
    def basemap():
        return FileResponse(STATIC.parent.parent / "report" / "basemap.json",
                            headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "time": time.time(), "live": None if hub is None else hub.status()}

    @app.get("/api/meta")
    def meta() -> dict:
        return data.meta()

    @app.get("/api/summary")
    def summary() -> dict:
        return data.summary()

    @app.get("/api/model")
    def model() -> dict:
        return data.model()

    @app.get("/api/replays/{replay_id}")
    def replay(replay_id: str):
        doc = data.featured(replay_id)
        if doc is None:
            raise HTTPException(404, "unknown replay")
        return JSONResponse(jsonable(doc))

    @app.get("/api/days/{date}")
    def day(date: str, step: int = Query(30, ge=5, le=120)):
        doc = data.day(date, step)
        if doc is None:
            raise HTTPException(404, "no data for that day")
        return JSONResponse(jsonable(doc))

    @app.get("/api/window")
    def window(start: float, end: float, step: int = Query(10, ge=5, le=120)):
        if not 0 < end - start <= 6 * 3600:
            raise HTTPException(400, "window must be between 0 and 6 hours")
        return JSONResponse(data.window(start, end, step))

    @app.get("/api/flights/{flight_id}")
    def flight(flight_id: str):
        doc = data.flight(flight_id)
        if doc is None:
            raise HTTPException(404, "unknown flight")
        return doc

    # ------------------------------------------------------------------ live
    @app.get("/api/live/snapshot")
    def live_snapshot():
        if hub is None:
            raise HTTPException(503, "live view is not running")
        return JSONResponse(jsonable(hub.hello()))

    @app.get("/api/live/poll")
    def live_poll(seq: int = -1, feed: int = 0):
        """Polling fallback for networks that buffer Server-Sent Events (some proxies, Cloudflare quick tunnels):
        the newest tick if it differs from ``seq``, and feed items after ``feed``."""
        if hub is None:
            raise HTTPException(503, "live view is not running")
        tick = hub.tick_msg
        items = hub.feed_since(feed) if feed <= hub.feed_n else []
        return JSONResponse(jsonable({"epoch": hub.epoch, "tick": tick if tick is not None and tick["seq"] != seq else None,
                                      "feed": items, "feed_n": hub.feed_n}),
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/live/stream")
    async def live_stream(request: Request):
        if hub is None:
            raise HTTPException(503, "live view is not running")

        async def gen():
            hello = await asyncio.to_thread(hub.hello)
            yield b"retry: 3000\n\n"
            yield _sse("hello", hello)
            seq = hello["tick"]["seq"]
            feed_n = hello["feed_n"]
            epoch = hello["tick"].get("epoch")
            last_beat = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                if hub.epoch != epoch:  # the hub restarted (a replayed day wrapped): send a fresh picture
                    hello = await asyncio.to_thread(hub.hello)
                    seq, feed_n, epoch = hello["tick"]["seq"], hello["feed_n"], hello["tick"].get("epoch")
                    yield _sse("hello", hello)
                    last_beat = time.monotonic()
                    continue
                tick = hub.tick_msg
                if tick is not None and tick["seq"] != seq:
                    seq = tick["seq"]
                    yield _sse("tick", tick)
                    last_beat = time.monotonic()
                items = hub.feed_since(feed_n)
                if items:
                    feed_n = items[-1]["n"]
                    yield _sse("feed", items)
                    last_beat = time.monotonic()
                if time.monotonic() - last_beat > 15:
                    yield b": keep-alive\n\n"
                    last_beat = time.monotonic()
                await asyncio.sleep(0.5)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ website
    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    app.mount("/", StaticFiles(directory=STATIC), name="static")
    return app
