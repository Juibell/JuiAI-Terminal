"""Single-controller GPU admission with bounded interactive priority, in MiB."""

import asyncio
import math
import subprocess
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

RESERVE = 1536
GAME_RESERVE = 6144
HOST_RESERVE = 3072
# Conservative peak estimates, including the KV cache and worker overhead.
BUDGET = {
    "asr": 5120, "translate4": 6656, "translate12": 11264,
    "decision": 11264, "rank": 3584, "research": 11264, "web4": 11776,
    "drama": 11776, "flash": 11776,
    "nanbeige": 6144,
    "cohere2": 6144,
    "atd": 10752,
    "dexter": 6656,
    "ace": 12288,
    "vidu": 12288,
    "ideogram": 12288,
    "bonsai": 9216,
    "qwen38": 12288,
    "muse15": 11776,
    "gemma": 11264,
    "freefall": 11264,  # Gemma vision + the Freefall planner
    "seamless": 7168,
    "robin": 7168,
    "ben3": 8192,
    "image": 11264,
    "video": 12288,
    "lumine2": 12288,
    "haru": 9216,
    "streamtalk": 4096,
    "captions": 8192,
    "fish": 9216,
    "zonos": 9216,
    "firered": 11264,
    "voice-processing": 8192,
    "deformer": 10240,
}
# Only runners with a bounded input and known lifetime can opt in to sharing.
SHARED = {"nanbeige", "cohere2", "dexter"}
MAX_BYPASS_SECONDS = 20
_worker_pids = ContextVar("gpu_worker_pids", default=None)
stage_metrics = ContextVar("gpu_stage_metrics", default=None)


def speech_result(payload):
    metrics = stage_metrics.get()
    load_ms = payload.get("load_ms")
    if metrics is not None and isinstance(load_ms, int) and load_ms >= 0:
        metrics["load_ms"] = load_ms
    return payload["text"]


@dataclass
class Ticket:
    key: str
    owner: asyncio.Task
    queued: float
    background: bool
    realtime: bool
    started: float | None = None
    peak: float | None = None


def track_worker(pid):
    """Attach a verified child PID to its current GPU ticket, including child coroutines."""
    pids = _worker_pids.get()
    if pids is not None and isinstance(pid, int) and pid > 0:
        pids.add(pid)


def forget_worker(pid):
    pids = _worker_pids.get()
    if pids is not None:
        pids.discard(pid)


def read_memory():
    try:
        raw = subprocess.check_output(
            [
                "nvidia-smi.exe",
                "-i",
                "0",
                "--query-gpu=memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            timeout=4,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        total, free = map(int, raw.strip().split(","))
        if 0 <= free <= total and total > 0:
            return total, free
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def host_headroom():
    # Windows may run short of commit even with plenty of VRAM available.
    try:
        import win32api
    except ImportError:
        return None
    try:
        state = win32api.GlobalMemoryStatusEx()
        return min(state["AvailPhys"], state["AvailPageFile"]) // (1024 * 1024)
    except (AttributeError, KeyError, OSError, win32api.error):
        return None


def slot(gate, key, *, realtime=False):
    return gate.claim(key, realtime=realtime) if isinstance(gate, GpuScheduler) else gate


class GpuScheduler:
    def __init__(self, probe=read_memory, interval=1.5):
        self.probe, self.interval = probe, interval
        self.active = {}
        self.queue = []
        self.tickets = {}
        self.reasons = {}
        self.changed = asyncio.Event()
        self.reading = asyncio.Lock()
        self.memory = None
        self.sampled_at = None
        self.baseline = 0
        self.monitor = None
        self.release_idle = None
        self.observe_memory = None
        self.resident = None
        self.game_priority = False
        self.disabled = set()
        self.workers = {}
        self.measure_workers = None
        self.peaks = {}
        self.recent = deque(maxlen=6)
        self.idle_lock = asyncio.Lock()
        self.admissions = 0
        self.cpu_spare = None

    @property
    def reserve(self):
        return GAME_RESERVE if self.game_priority else RESERVE

    def configure(self, settings):
        self.game_priority = settings.get("game_priority", False)
        self.disabled = {key for key in BUDGET if settings.get(key) is False}
        self.changed.set()

    def process_ids(self):
        groups = {}
        for ticket, pids in self.workers.items():
            if pids:
                groups.setdefault(self.active[ticket], set()).update(pids)
        return groups

    def locked(self):
        return bool(self.active or self.queue)

    def holds(self, key):
        owners = _worker_pids.get()
        return any(value == key and self.workers[ticket] is owners for ticket, value in self.active.items())

    def describe(self, ticket, now):
        item = self.tickets[ticket]
        return {
            "id": ticket, "key": item.key, "background": item.background, "realtime": item.realtime,
            "reason": self.reasons.get(ticket, ""), "peak_mib": item.peak,
            "seconds": int(now - (item.started if item.started is not None else item.queued)),
            "wait_seconds": int((item.started if item.started is not None else now) - item.queued),
        }

    def activity(self):
        now = time.monotonic()
        return {
            "active": [self.describe(t, now) for t in self.active],
            "waiting": [self.describe(t, now) for t in self.queue],
        }

    def budget(self, key):
        floor = BUDGET.get(key, 0)
        if key not in SHARED or key not in self.peaks:
            return floor
        # Never lower a known safe floor. An outlier can force serial use, but
        # cannot permanently lock a model out of running on its own.
        return max(floor, math.ceil(self.peaks[key] / 256) * 256 + 256)

    def record_peaks(self, workers, readings):
        for ticket, pids in workers.items():
            if not pids or pids != self.workers.get(ticket) or not pids <= readings.keys():
                continue
            measured = sum(readings[pid] for pid in pids)
            if not math.isfinite(measured) or measured <= 0:
                continue
            item = self.tickets[ticket]
            item.peak = max(item.peak or 0, measured)
            self.peaks[item.key] = max(self.peaks.get(item.key, 0), measured)

    def exclusive(self, key):
        total = self.memory[0] if self.memory else 0
        return self.game_priority or key not in SHARED or self.budget(key) * 2 >= total

    def conflicts(self, key):
        return bool(self.active) and (self.exclusive(key) or any(self.exclusive(k) for k in self.active.values()))

    async def sample(self, *, display=False):
        async with self.reading:
            # UI polling may share the monitor's reading. Admission always probes afresh.
            if (display and self.sampled_at is not None
                    and time.monotonic() - self.sampled_at < self.interval):
                return self.snapshot()
            self.memory = await asyncio.to_thread(self.probe)
            self.sampled_at = time.monotonic()
            if (self.active or self.queue) and self.memory and self.observe_memory:
                self.observe_memory(self.memory[0] - self.memory[1])
            return self.snapshot()

    def snapshot(self):
        total, free = self.memory or (0, 0)
        return {
            "total": total,
            "free": free,
            "reserve": self.reserve,
            "game_priority": self.game_priority,
            "running": list(self.active.values()),
            "queued": len(self.queue),
            "exclusive": any(self.exclusive(k) for k in self.active.values()),
            "reason": self.reasons.get(self.queue[0], "") if self.queue else "",
            "pressure": not total or free <= self.reserve,
        }

    def blocked(self, key):
        if key == "service-stop" and not self.active:
            return ""
        if not self.memory:
            return "telemetry" if self.game_priority or self.active or key == "muse15" else ""
        if self.conflicts(key):
            return "exclusive"
        total, free = self.memory
        needed = self.budget(key) if self.active or self.game_priority else BUDGET.get(key, 0)
        if self.game_priority and not needed and key != "service-stop":
            return "unbudgeted"
        if self.active:
            # A newly started process may not have allocated its weights yet.
            free = min(
                free, self.baseline - sum(self.budget(k) for k in self.active.values())
            )
        if needed + RESERVE > total:
            raise ValueError("GPU memory budget exceeds this device's capacity")
        if free < needed + self.reserve and key != "service-stop":
            return "memory"
        if self.active:
            available = host_headroom()
            if available is not None and available < HOST_RESERVE:
                return "system-memory"
        return ""

    async def watch(self):
        while self.active:
            await asyncio.sleep(self.interval)
            if self.active:
                await self.sample()
                workers = {t: set(pids) for t, pids in self.workers.items() if pids}
                if self.measure_workers and workers:
                    try:
                        readings = await asyncio.to_thread(self.measure_workers, set().union(*workers.values()))
                        self.record_peaks(workers, readings)
                    except (OSError, ValueError, RuntimeError):
                        continue  # Process counters are optional, not a reason to lose the card monitor.

    def enqueue(self, ticket):
        item = self.tickets[ticket]
        position = len(self.queue)
        if item.realtime:
            # Keep FIFO among peers and don't indefinitely starve a waiting batch.
            while position:
                ahead = self.tickets[self.queue[position - 1]]
                if ahead.realtime or item.queued - ahead.queued >= MAX_BYPASS_SECONDS:
                    break
                position -= 1
        self.queue.insert(position, ticket)
        self.changed.set()

    @asynccontextmanager
    async def claim(self, key, *, opportunistic=False, realtime=False):
        # Preheating never waits behind a user request or evicts an idle voice service.
        if opportunistic and (self.locked() or self.game_priority):
            yield False
            return
        if key in self.disabled:
            raise ValueError("This GPU workload is disabled in Model resources")
        ticket = uuid.uuid4().hex
        token = None
        item = self.tickets[ticket] = Ticket(key, asyncio.current_task(), time.monotonic(),
                                             opportunistic, realtime and not opportunistic)
        self.enqueue(ticket)
        outcome = "released"
        # A telemetry read may take longer than a UI refresh. The ownership
        # conflict is already known before we probe memory for the first time.
        try:
            while True:
                self.changed.clear()
                if key in self.disabled:
                    raise ValueError("This GPU workload is disabled in Model resources")
                if opportunistic and (self.queue[0] != ticket or len(self.queue) > 1):
                    yield False
                    return
                if self.memory and self.conflicts(key):
                    # The active monitor already samples the card. No extra
                    # nvidia-smi invocation can resolve an ownership conflict.
                    self.reasons[ticket] = "exclusive"
                elif self.queue[0] == ticket:
                    generation = self.admissions
                    if not opportunistic and not self.active and self.release_idle:
                        async with self.idle_lock:
                            if self.queue[0] != ticket or self.active:
                                continue
                            if key != "zonos":
                                await self.release_idle()
                    if self.queue[0] != ticket:
                        continue
                    await self.sample()
                    if generation != self.admissions or self.queue[0] != ticket or key in self.disabled:
                        continue
                    if opportunistic and (
                        self.game_priority or not self.memory or (host_headroom() or 0) < HOST_RESERVE
                        or self.memory[1] < RESERVE + 512
                        or self.memory[0] < BUDGET[key] + RESERVE
                    ):
                        yield False
                        return
                    reason = self.blocked(key)
                    # A warm chat runtime already accounts for the model allocation.
                    if (
                        reason == "memory"
                        and not self.active
                        and key in {"bonsai", "qwen38", "muse15", "zonos"}
                        and self.resident
                        and self.memory[1] >= self.reserve
                    ):
                        warm = await self.resident(key)
                        # A live request may have overtaken us and already left
                        # the queue before the sleeping-model probe returned.
                        if generation != self.admissions or self.queue[0] != ticket or key in self.disabled:
                            continue
                        if warm and self.memory and self.memory[1] >= self.reserve:
                            break
                    if not reason:
                        break
                    if opportunistic:
                        yield False
                        return
                    if self.game_priority and reason != "exclusive":
                        raise ValueError("Game priority requires a known GPU budget and 6 GiB free after loading. Turn it off in Model resources or free GPU memory.")
                    self.reasons[ticket] = reason
                try:
                    await asyncio.wait_for(self.changed.wait(), self.interval)
                except TimeoutError:
                    pass
            if opportunistic and (len(self.queue) > 1 or self.game_priority):
                yield False
                return
            self.queue.pop(0)
            self.admissions += 1
            self.reasons.pop(ticket, None)
            if not self.active:
                self.baseline = self.memory[1] if self.memory else 0
            self.active[ticket] = key
            self.workers[ticket] = set()
            token = _worker_pids.set(self.workers[ticket])
            item.started = time.monotonic()
            if not self.monitor or self.monitor.done():
                self.monitor = asyncio.create_task(self.watch())
            self.changed.set()
            try:
                yield True
            finally:
                if key == "zonos" and (self.game_priority or key in self.disabled) and self.release_idle:
                    await self.release_idle()
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            metrics = stage_metrics.get()
            if metrics is not None and not opportunistic:
                end_wait = item.started if item.started is not None else time.monotonic()
                metrics["wait_ms"] = round((end_wait - item.queued) * 1000)
                metrics["peak_mib"] = item.peak
            if not opportunistic and key != "service-stop":
                self.recent.appendleft({**self.describe(ticket, time.monotonic()), "outcome": outcome,
                                        "admitted": item.started is not None})
            if token is not None:
                _worker_pids.reset(token)
            self.workers.pop(ticket, None)
            if ticket in self.queue:
                self.queue.remove(ticket)
            self.reasons.pop(ticket, None)
            if self.active.pop(ticket, None) is not None:
                # Invalidate the pre-launch reading before the UI shows the new process.
                self.sampled_at = None
            self.tickets.pop(ticket, None)
            if not self.active and self.monitor:
                self.monitor.cancel()
                self.monitor = None
            self.changed.set()
