"""Ephemeral local playback captions for the authenticated desktop client."""

import asyncio
import json
import subprocess
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .command_worker import own_windows_job
from .config import ROOT, child_environment
from .control_api import control
from .control_voice_processing import BOOTSTRAP
from .gpu_scheduler import GpuScheduler, slot, track_worker

router = APIRouter(prefix="/api/v1/system-captions")
WORKER = ROOT / "04_ASR/System-Captions/caption_worker.py"
PYTHON = ROOT / "04_ASR/FireRed-Runtime/.venv/Scripts/python.exe"
LEASE_SECONDS = 25


class Options(BaseModel):
    source: Literal["eng", "cmn", "jpn", "kor", "fra", "deu", "spa"] | None = "eng"
    live: bool = True
    denoise: bool = True


class Start(Options):
    target: Literal["eng", "cmn"] = "cmn"


class Session:
    def __init__(self, center, config):
        self.center = center
        self.id = uuid.uuid4().hex
        self.options = Options(source=config.source, live=config.live, denoise=config.denoise)
        self.target = config.target
        self.state = {"phase": "loading", "device": "", "caption": None, "error": ""}
        self.revision = 0
        self.changed = asyncio.Event()
        self.process = self.lease = None
        self.task = asyncio.create_task(self.run())
        self.touch()

    def touch(self):
        if self.lease:
            self.lease.cancel()
        if not self.task.done() and not self.task.cancelling():
            self.lease = asyncio.get_running_loop().call_later(LEASE_SECONDS, self.task.cancel)

    def publish(self, **values):
        self.state.update(values)
        self.revision += 1
        self.changed.set()
        self.changed = asyncio.Event()

    def snapshot(self):
        return {"id": self.id, "revision": self.revision, **self.state}

    def configure(self, options):
        self.options = options
        if self.process and not self.process.stdin.is_closing():
            self.process.stdin.write((options.model_dump_json() + "\n").encode())

    async def run(self):
        try:
            async with slot(self.center.gpu_lock, "captions", realtime=True):
                await self.run_worker()
            raise ValueError("The caption worker ended unexpectedly.")
        except asyncio.CancelledError:
            self.publish(phase="stopped", caption=None, device="")
        except (RuntimeError, ValueError, OSError, TimeoutError) as error:
            self.publish(phase="error", caption=None, device="", error=str(error)[:400])
        except Exception:  # noqa: BLE001 - terminate the session on platform or protocol failures.
            self.publish(phase="error", caption=None, device="", error="The local caption worker failed.")
        finally:
            if self.lease:
                self.lease.cancel()

    async def run_worker(self):
        launch = asyncio.create_task(asyncio.create_subprocess_exec(
            str(PYTHON), "-I", "-X", "utf8", "-u", "-c", BOOTSTRAP, str(WORKER), self.target,
            cwd=WORKER.parent, env=child_environment(), creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        ))
        process = job = None
        try:
            process = await asyncio.shield(launch)
            pid = await asyncio.wait_for(process.stdout.readline(), 15)
            if not pid.strip().isdigit():
                raise ValueError("Could not start the local caption worker.")
            job = own_windows_job(int(pid))
            track_worker(int(pid))
            self.process = process
            process.stdin.write(b"1")
            self.configure(self.options)
            await process.stdin.drain()
            while raw := await process.stdout.readline():
                event = json.loads(raw)
                match event.get("kind"):
                    case "ready":
                        self.publish(phase="listening", device=event["device"])
                    case "caption":
                        self.publish(phase="listening", caption=event)
                    case "overload":
                        self.publish(phase="overload")
                    case "error":
                        raise ValueError(event["message"])
        finally:
            self.process = None
            if process is None:
                process = (await asyncio.gather(launch, return_exceptions=True))[0]
            if isinstance(process, asyncio.subprocess.Process):
                process.stdin.close()
                if job:
                    job.Close()
                elif process.returncode is None:
                    process.kill()
                await process.communicate()

    async def stop(self):
        if not self.task.done():
            if self.lease:
                self.lease.cancel()
            # Allow the newly scheduled worker to enter its cleanup handler.
            await asyncio.sleep(0)
            if not self.task.cancelling():
                self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


def current(request, identity):
    session = getattr(control(request), "caption_session", None)
    if session is None or session.id != identity:
        raise HTTPException(404, "Caption session not found.")
    return session


@router.post("")
async def start(body: Start, request: Request):
    c = control(request)
    session = getattr(c, "caption_session", None)
    if session and not session.task.done():
        raise HTTPException(409, "System captions are already active.")
    if c.maintenance or c.shutdown_handle or (
        not isinstance(c.gpu_lock, GpuScheduler) and c.gpu_lock.locked()
    ):
        raise HTTPException(409, "GPU or maintenance is busy. Try again after the current task.")
    if not (PYTHON.is_file() and WORKER.is_file() and (ROOT / "02_Models/SeamlessM4T-v2-Large/config.json").is_file()):
        raise HTTPException(409, "The local caption model or runtime is missing.")
    c.caption_session = Session(c, body)
    return c.caption_session.snapshot()


@router.get("/{identity}")
async def poll(identity: str, request: Request, after: int = -1):
    session = current(request, identity)
    session.touch()
    if not session.task.done() and after == session.revision:
        try:
            await asyncio.wait_for(session.changed.wait(), 4)
        except TimeoutError:
            pass
    return session.snapshot()


@router.patch("/{identity}")
async def configure(identity: str, body: Options, request: Request):
    session = current(request, identity)
    if not session.task.done():
        session.configure(body)
    return {"ok": True}


@router.delete("/{identity}")
async def stop(identity: str, request: Request):
    await current(request, identity).stop()
    return {"stopped": True}
