"""Dedicated local-only model manager. Never starts the controller or an inference process."""

import asyncio
import secrets
import shutil
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from . import inventory, profiles
from .catalog import APP, PORT, ROOT
from .downloads import RESERVE, Downloader, Problem

PUBLIC = Path(__file__).with_name("public")
ADDRESS = f"127.0.0.1:{PORT}"
URL = "http://" + ADDRESS
IDENTITY = "JuiAI Model Center"


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    keys: list[str] = Field(min_length=1, max_length=32)


def create(manager=None):
    queue = manager or Downloader()
    token = secrets.token_urlsafe(32)
    inventory_lock = asyncio.Lock()
    cached = {}
    gpu_lock = asyncio.Lock()
    reading = {"time": 0, "memory": None}

    @asynccontextmanager
    async def lifespan(app):
        queue.worker.start()
        try:
            yield
        finally:
            await asyncio.to_thread(queue.shutdown)

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def secure(request: Request, call_next):
        headers = request.headers
        if (
            headers.get("host") != ADDRESS
            or headers.get("origin", URL) != URL
            or headers.get("sec-fetch-site", "none") not in ("none", "same-origin")
            and request.url.path.startswith("/api/")
        ):
            return JSONResponse({"error": "local"}, 403)
        if request.url.path.startswith("/api/"):
            if headers.get("x-jui-center") != "1":
                return JSONResponse({"error": "local"}, 403)
            if request.method != "GET" and (
                headers.get("origin") != URL
                or not secrets.compare_digest(token, headers.get("x-jui-session", ""))
            ):
                return JSONResponse({"error": "session"}, 403)
        response = await call_next(request)
        response.headers.update(
            {
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
                "object-src 'none'; base-uri 'none'; form-action 'none'; style-src 'self' 'unsafe-inline'",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            }
        )
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"error": str(exc)}, 409)

    @app.exception_handler(sqlite3.Error)
    async def db_error(request, exc):
        return JSONResponse({"error": "store"}, 409)

    @app.get("/")
    def home():
        return FileResponse(PUBLIC / "index.html")

    @app.get("/health")
    def health():
        return {"name": IDENTITY}

    @app.get("/api/catalog")
    def catalog():
        return {**inventory.catalog(), "session": token}

    @app.get("/api/local")
    async def local(refresh: bool = False):
        async with inventory_lock:
            if refresh or "items" not in cached:
                cached["items"] = await asyncio.to_thread(inventory.local)
            return dict(
                items=cached["items"], **await asyncio.to_thread(profiles.summary)
            )

    @app.get("/api/status")
    def status():
        usage = shutil.disk_usage(queue.root)
        return {
            "jobs": queue.status(),
            "free": usage.free,
            "capacity": usage.total,
            "reserve": RESERVE,
        }

    @app.get("/api/gpu")
    async def memory():
        from jui.gpu_scheduler import read_memory

        async with gpu_lock:
            if time.monotonic() - reading["time"] > 10:
                reading.update(
                    time=time.monotonic(), memory=await asyncio.to_thread(read_memory)
                )
            return reading["memory"]

    @app.post("/api/download/{operation}")
    def downloads(operation: str, body: Action):
        queue.act(body.keys, operation)
        return status()

    @app.post("/api/preset/{key}/{action}")
    async def preset(key: str, action: str):
        if action not in ("set", "undo") or key not in profiles.PRESETS:
            raise Problem("unknown")
        if action == "set":
            info = await local(True)
            need = "muse15" if key == "muse" else "cohere2"
            if not any(x["key"] == need and x["detected"] for x in info["items"]):
                raise Problem("profile")
        await asyncio.to_thread(profiles.switch, key, action == "undo")
        return await local()

    @app.post("/api/stop")
    def stop():
        with queue.cv:
            if queue.current or queue.pending:
                raise Problem("busy")
            queue.exiting = True
            queue.cv.notify_all()
            app.state.request_stop()
        return {"stopping": True}

    @app.get("/lucide.js")
    def icons():
        return FileResponse(
            APP / "static/lucide.min.js", media_type="application/javascript"
        )

    @app.get("/logo.png")
    def logo():
        return FileResponse(ROOT / "15_Control-Center/Assets/JuiAI-Terminal.png")

    app.mount("/static", StaticFiles(directory=PUBLIC), name="assets")
    return app
