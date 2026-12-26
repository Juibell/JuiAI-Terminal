"""Lifetime of the optional desktop-owned Haru dialogue server."""

import asyncio
import hmac
import secrets
import socket

import httpx
from fastapi import APIRouter, HTTPException, Request

from .config import ROOT
from .control_api import control
from .control_voice_processing import processing, run_worker
from .gpu_scheduler import GpuScheduler, slot
from .language import translate

router = APIRouter(prefix="/api/v1/haru")
RUNTIME = ROOT / "02_Models/Haru-4B"
PYTHON = RUNTIME / ".venv/Scripts/python.exe"
WORKER = RUNTIME / "run_haru.py"
WEIGHTS = RUNTIME / "weights"
MODEL_BYTES = 10_540_113_510
HOST, PORT = "127.0.0.1", 8998
URL = f"http://{HOST}:{PORT}/"
START_TIMEOUT = 180


def missing_files():
    resources = (
        PYTHON,
        WORKER,
        WEIGHTS / "config.json",
        WEIGHTS / "tokenizer.json",
        WEIGHTS / "tokenizer_config.json",
        RUNTIME / ".venv/Lib/site-packages/haru/__init__.py",
        RUNTIME / ".venv/Lib/site-packages/aiohttp/__init__.py",
        RUNTIME / ".venv/Lib/site-packages/torch/__init__.py",
    )
    missing = [
        str(path.relative_to(RUNTIME)) for path in resources if not path.is_file()
    ]
    weights = WEIGHTS / "model.safetensors"
    try:
        if weights.stat().st_size != MODEL_BYTES:
            missing.append(str(weights.relative_to(RUNTIME)))
    except OSError:
        missing.append(str(weights.relative_to(RUNTIME)))
    return missing


def check_port():
    try:
        with socket.socket() as probe:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind((HOST, PORT))
    except OSError:
        raise HTTPException(409, "Haru's local port 8998 is already in use") from None


async def probe_worker(client, key):
    challenge = secrets.token_hex(16)
    try:
        response = await client.get(
            URL + "__jui_haru_ready", headers={"X-Jui-Haru-Probe": challenge}
        )
        response.raise_for_status()
        data = response.json()
        phase, proof = data["phase"], data["proof"]
        if (
            phase not in {"loading", "ready", "failed"}
            or not isinstance(proof, str)
            or len(proof) != 64
        ):
            return None
        expected = hmac.digest(key.encode(), f"{challenge}.{phase}".encode(), "sha256")
        if hmac.compare_digest(expected, bytes.fromhex(proof)):
            return phase
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
    return None


class Haru:
    def __init__(self, center):
        self.center = center
        self.task = None
        self.status = "stopped"
        self.error = None

    @property
    def active(self):
        return self.task is not None

    def snapshot(self):
        missing = missing_files()
        return {
            "available": not missing,
            "status": self.status,
            "url": URL if self.status == "running" else None,
            "error": translate(self.error) if self.error else None,
            "missing": missing,
        }

    def start(self, voice):
        if self.active:
            return self.snapshot()
        if missing_files():
            raise HTTPException(503, "The local Haru model or runtime is incomplete")
        if (
            self.center.maintenance
            or self.center.shutdown_handle is not None
            or self.center.uncertain
            or (not isinstance(self.center.gpu_lock, GpuScheduler) and self.center.gpu_lock.locked())
        ):
            raise HTTPException(
                409, "GPU or maintenance is busy. Try again after the current task."
            )
        check_port()
        self.status, self.error = "starting", None
        self.task = asyncio.create_task(self.run(voice))
        self.task.add_done_callback(self.finish)
        return self.snapshot()

    def finish(self, task):
        self.task = None
        if task.cancelled():
            self.status, self.error = "stopped", None
        elif error := task.exception():
            self.status, self.error = "failed", str(error)[:600] or type(error).__name__

    def stop(self):
        if (
            self.task is not None
            and not self.task.done()
            and not self.task.cancelling()
        ):
            self.status = "stopping"
            self.task.cancel()
        return self.snapshot()

    async def close(self):
        if task := self.task:
            self.stop()
            await asyncio.gather(task, return_exceptions=True)

    async def run(self, voice):
        async with slot(self.center.gpu_lock, "haru", realtime=True):
            await self.center.zonos.close()
            await voice.wait_for_model_sleep()
            await self.serve()

    async def serve(self):
        key = secrets.token_hex(32)
        startup_error = ""

        def worker_line(line):
            nonlocal startup_error
            if line.startswith("JUI_HARU_ERROR "):
                startup_error = line.removeprefix("JUI_HARU_ERROR ")[:600]

        worker = asyncio.create_task(
            run_worker(
                WORKER,
                ("--managed",),
                worker_line,
                python=PYTHON,
                cwd=RUNTIME,
                payload={"probe_key": key},
            )
        )
        try:
            async with httpx.AsyncClient(
                timeout=2, trust_env=False, follow_redirects=False
            ) as client:
                try:
                    async with asyncio.timeout(START_TIMEOUT):
                        while not worker.done():
                            phase = await probe_worker(client, key)
                            if phase == "ready":
                                break
                            if phase == "failed" or startup_error:
                                raise ValueError(
                                    startup_error or "Haru could not load the model"
                                )
                            await asyncio.wait((worker,), timeout=0.4)
                except TimeoutError:
                    raise ValueError("Haru did not become ready in time") from None
            if not worker.done():
                self.status = "running"
            try:
                await worker
            except ValueError:
                if startup_error:
                    raise ValueError(startup_error) from None
                raise
            raise ValueError(startup_error or "The Haru server exited unexpectedly")
        finally:
            if not worker.done():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


def haru(request):
    processing(
        request
    )  # The same desktop bearer boundary as the other local media tools.
    return control(request).haru


@router.get("/status")
async def status(request: Request):
    return haru(request).snapshot()


@router.post("/start")
async def start(request: Request):
    return haru(request).start(request.app.state.voice)


@router.post("/stop")
async def stop(request: Request):
    return haru(request).stop()
