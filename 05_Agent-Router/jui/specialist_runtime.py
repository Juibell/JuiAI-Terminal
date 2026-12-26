"""One pre-imported CPU interpreter, consumed by exactly one GPU job."""

import asyncio
import time
from pathlib import Path

from . import studio_models
from .config import ROOT, load_settings
from .control_voice_processing import run_worker
from .gpu_scheduler import (
    BUDGET,
    GpuScheduler,
    forget_worker,
    host_headroom,
    track_worker,
)
from .local_studio import MEDIA, RUNNER, pack_ready

SCRIPT = RUNNER.with_name("catalog_worker.py")
TOOLS = frozenset({"rank", "decision"})


class _Prepared:
    def __init__(self, script, python):
        self.ready = asyncio.Event()
        self.payload = asyncio.get_running_loop().create_future()
        self.pid = self.on_line = None
        self.created = time.monotonic()
        self.task = asyncio.create_task(run_worker(
            script, ["--prepare-cpu"], self.progress, python=python, cwd=ROOT, deferred_payload=self.receive,
        ))

    async def receive(self, pid):
        self.pid = pid
        self.ready.set()
        return await self.payload

    def progress(self, line):
        if self.on_line:
            self.on_line(line)

    async def close(self):
        if not self.task.done() and not self.task.cancelling():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    async def consume(self, payload, on_line, gate):
        # Wait for the imports before handing the request to the already owned job.
        ready = asyncio.create_task(self.ready.wait())
        try:
            await asyncio.wait((ready, self.task), return_when=asyncio.FIRST_COMPLETED)
            if self.task.done():
                return None  # Failed before receiving any request. A cold launch is safe.
            key = payload["tool"]
            # Admission might predate a slow import or a change to the resource switches.
            await gate.sample()
            if (not gate.holds(key) or key in gate.disabled or not gate.memory
                    or gate.memory[1] < gate.reserve + BUDGET[key]):
                raise ValueError("Local GPU budget changed while preparing the model")
            self.on_line = on_line
            track_worker(self.pid)
            self.payload.set_result(payload)
            return await self.task
        finally:
            ready.cancel()
            forget_worker(self.pid)
            await self.close()


class SpecialistRuntime:
    def __init__(self, gate, *, speech=None):
        self.gate = gate
        self.speech = speech
        self.keys = frozenset({speech}) if speech else TOOLS
        if speech == "firered":
            runtime = Path(load_settings()["voice"]["asr"]["runtime_dir"])
            self.script = RUNNER.with_name("firered_prepared.py")
            self.python = runtime / ".venv/Scripts/python.exe"
        elif speech == "cohere2":
            self.script = RUNNER.with_name("studio_extras.py")
            self.python = studio_models.PYTHON["cohere2"]
        elif speech is None:
            self.script, self.python = SCRIPT, MEDIA
        else:
            raise ValueError("Unknown speech runtime")
        self.enabled = True
        self.spare = None
        self.watcher = None
        self.ttl = 45

    def allowed(self):
        return (self.enabled and isinstance(self.gate, GpuScheduler)
                and not self.gate.game_priority and not self.keys.issubset(self.gate.disabled))

    def status(self):
        if not self.spare or self.spare.task.done():
            return "idle"
        return "ready" if self.spare.ready.is_set() else "preparing"

    async def hint(self, candidates=TOOLS):
        if not self.allowed():
            return "disabled"
        if self.spare:
            return self.status()
        if self.gate.cpu_spare is not None:
            return "busy"
        if self.speech == "firered":
            return self.prepare()
        if self.speech:
            if not all((studio_models.COHERE / f).is_file() for f in ("config.json", "tokenizer.json", "model.safetensors")):
                return "unavailable"
            return self.prepare()
        for key in candidates:
            try:
                if key not in self.gate.disabled and await asyncio.to_thread(pack_ready, key):
                    return self.prepare()
            except (OSError, ValueError):
                continue
        return "unavailable"

    def prepare(self):
        if (not self.allowed() or not self.python.is_file() or not self.script.is_file()
                or (host_headroom() or 0) < (12288 if self.speech == "cohere2" else 8192)):
            return "unavailable"
        if not self.spare:
            # Only one idle interpreter across speech and chat, even if hints race.
            if self.gate.cpu_spare is not None:
                return "busy"
            self.spare = self.gate.cpu_spare = _Prepared(self.script, self.python)
            self.watcher = asyncio.create_task(self._watch(self.spare))
        return self.status()

    async def _watch(self, worker):
        while self.spare is worker:
            if (worker.task.done() or not self.allowed() or time.monotonic() - worker.created >= self.ttl
                    or (host_headroom() or 0) < 6144):
                await self.clear()
                return
            remaining = self.ttl - (time.monotonic() - worker.created)
            await asyncio.wait([worker.task], timeout=min(3, max(0, remaining)))

    def _take(self):
        worker, self.spare = self.spare, None
        if self.gate.cpu_spare is worker:
            self.gate.cpu_spare = None
        if self.watcher and self.watcher is not asyncio.current_task():
            self.watcher.cancel()
        self.watcher = None
        return worker

    async def clear(self):
        if worker := self._take():
            await worker.close()

    async def run(self, payload, on_line):
        key = payload["tool"]
        if key not in self.keys or not self.gate.holds(key) or key in self.gate.disabled:
            raise ValueError("Specialist work needs an active GPU ticket")
        worker = self._take()
        if worker:
            if self.allowed():
                result = await worker.consume(payload, on_line, self.gate)
                if result is not None:
                    return result
            else:
                await worker.close()
        return await run_worker(self.script, [], on_line, python=self.python, cwd=ROOT, payload=payload)
