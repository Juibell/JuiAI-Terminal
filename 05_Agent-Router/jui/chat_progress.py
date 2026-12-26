"""Small, content-free timing snapshots for chat and SSE recovery."""

import time

from .gpu_scheduler import GpuScheduler

_FINAL = {"completed", "failed", "cancelled", "Cache hit", "deferred"}


class ChatProgress:
    def __init__(self):
        self.start = self.changed = time.monotonic()
        self.steps = []
        self.running = False
        self.peak = 0

    def _ms(self, since):
        return max(0, round((time.monotonic() - since) * 1000))

    def _finish(self, status):
        if self.steps and self.steps[-1]["status"] not in _FINAL:
            self.steps[-1].update(status=status, ms=self._ms(self.changed))

    def stage(self, event):
        status = event.get("status", "running")
        if status == "Web search unavailable":
            self._finish("failed")
            return
        agent = event.get("agent", "jui").lower()
        if not event.get("stage") and status == "completed":
            self._finish(status)
            return
        if not event.get("stage"):
            return
        stage = event["stage"]
        last = self.steps[-1] if self.steps else None
        if (last and last["stage"] == stage and last["agent"] == agent
                and last["status"] not in _FINAL and event.get("model", last["model"]) == last["model"]):
            last.update(status=status, ms=self._ms(self.changed))
            return
        self._finish("completed")
        self.changed = time.monotonic()
        self.steps.append({"stage": stage, "agent": agent, "model": event.get("model", ""),
                           "workload": event.get("workload", ""),
                           "status": status, "ms": event.get("lookup_ms", 0)})

    def snapshot(self, center, end=None):
        if end:
            self._finish(end)
        steps = [step.copy() for step in self.steps]
        status = end or ("running" if self.running else "queued")
        gate = center.gpu_lock
        data = {"elapsed_ms": self._ms(self.start), "steps": steps, "status": status}
        if steps and steps[-1]["status"] not in _FINAL:
            steps[-1]["ms"] = self._ms(self.changed)
        if isinstance(gate, GpuScheduler) and self.running:
            if gate.memory and gate.sampled_at and time.monotonic() - gate.sampled_at <= gate.interval * 3:
                total, free = gate.memory
                self.peak = max(self.peak, total - free)
                data.update(used_mib=total - free, total_mib=total)
            if not end and steps and steps[-1]["status"] not in _FINAL:
                last = steps[-1]
                if last["status"] == "queued":
                    ticket = next((item for item in gate.activity()["waiting"]
                                   if item["key"] == last["workload"]), None)
                    last["wait"] = {
                        "memory": "Waiting for free VRAM", "system-memory": "Waiting for free system memory",
                        "exclusive": "Waiting for exclusive GPU access", "telemetry": "VRAM reading unavailable",
                    }.get(ticket["reason"], "GPU queue") if ticket else "Waiting for model release"
                if center.local_models.loading and last["status"] == "running":
                    last["status"] = "Loading model"
        if self.peak:
            data["peak_mib"] = self.peak
        return data
