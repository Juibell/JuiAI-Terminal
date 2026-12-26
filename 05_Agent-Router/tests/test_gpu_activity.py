"""Queue fairness, measured budgets, and owner-bound stopping without model loads."""

import asyncio
from unittest.mock import AsyncMock

import pytest
import test_control as shared

from jui import control_local_models as models
from jui import control_resources as resources
from jui import gpu_scheduler as gpu

store, center, client = shared.store, shared.center, shared.client


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setattr(gpu, "host_headroom", lambda: 12000)
    return gpu.GpuScheduler(lambda: (16303, 14800), interval=0.015)


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.002)


def test_live_overtakes_fresh_batch_but_not_aged_work_or_peers(gate):
    order = []

    async def work(key, realtime=False):
        async with gpu.slot(gate, key, realtime=realtime):
            order.append(key)

    async def run():
        async with gate.claim("image"):
            aged = asyncio.create_task(work("video"))
            await until(lambda: gate.queue)
            gate.tickets[gate.queue[0]].queued -= gpu.MAX_BYPASS_SECONDS
            tasks = [asyncio.create_task(work("ace")), asyncio.create_task(work("captions", True)),
                     asyncio.create_task(work("haru", True))]
            await until(lambda: len(gate.queue) == 4)
            assert not order
            assert [x["key"] for x in gate.activity()["waiting"]] == ["video", "captions", "haru", "ace"]
        await asyncio.wait_for(asyncio.gather(aged, *tasks), 2)
        assert order == ["video", "captions", "haru", "ace"]
        assert not gate.locked()
        assert gate.recent[-2]["wait_seconds"] >= gpu.MAX_BYPASS_SECONDS

    asyncio.run(run())


def test_reorder_while_sampling_does_not_pop_wrong_ticket(gate):
    order = []
    entered, resume = asyncio.Event(), asyncio.Event()
    sample = gate.sample

    async def delayed():
        if not entered.is_set():
            entered.set()
            await resume.wait()
        return await sample()

    async def run():
        gate.sample = delayed

        async def older():
            async with gate.claim("video"):
                order.append("video")

        waiting = asyncio.create_task(older())
        await entered.wait()
        async with gate.claim("captions", realtime=True):
            order.append("captions")
            resume.set()
            await until(lambda: "exclusive" in gate.reasons.values())
            assert gate.snapshot()["running"] == ["captions"]
            assert gate.activity()["waiting"][0]["key"] == "video"
        await asyncio.wait_for(waiting, 2)
        assert not gate.tickets and order == ["captions", "video"]

    asyncio.run(run())


def test_live_admission_invalidates_stale_residency_result(gate):
    entered, resume = asyncio.Event(), asyncio.Event()
    gate.probe = lambda: (16303, 10000)

    async def resident(key):
        entered.set()
        await resume.wait()
        return True

    async def chat():
        async with gate.claim("muse15"):
            assert list(gate.active.values()) == ["muse15"]

    async def run():
        gate.resident = resident
        pending = asyncio.create_task(chat())
        await entered.wait()
        async with gate.claim("captions", realtime=True):
            resume.set()
            await until(lambda: "exclusive" in gate.reasons.values())
            assert not pending.done() and len(gate.active) == 1
        await asyncio.wait_for(pending, 2)

    asyncio.run(run())


def test_disable_queued_and_failure_releases_only_affected_ticket(gate):
    async def work():
        async with gate.claim("video"):
            pytest.fail("disabled work was started")

    async def run():
        async with gate.claim("bonsai"):
            pending = asyncio.create_task(work())
            await until(lambda: gate.queue)
            gate.configure({"video": False})
            with pytest.raises(ValueError, match="disabled"):
                await asyncio.wait_for(pending, 2)
            assert not gate.queue and gate.holds("bonsai")
        with pytest.raises(RuntimeError):
            async with gate.claim("cohere2"):
                gpu.track_worker(777)
                raise RuntimeError("private data")
        assert not gate.workers and gate.monitor is None and not gate.tickets
        assert gate.recent[0]["outcome"] == "failed" and "private data" not in str(gate.recent)
        for _ in range(7):
            async with gate.claim("fish"):
                pass
        assert len(gate.recent) == 6
        assert all(row["outcome"] == "released" for row in gate.recent)

    asyncio.run(run())


def test_measured_peak_only_raises_concurrent_budget_and_ignores_stale_pids(gate):
    def measure(pids):
        assert pids == {77}
        return {77: 7120.1, 78: 8800}

    async def run():
        gate.measure_workers = measure
        async with gate.claim("cohere2"):
            gpu.track_worker(77)
            assert not gate.blocked("nanbeige")
            await until(lambda: "cohere2" in gate.peaks)
            assert gate.budget("cohere2") == 7424
            assert gate.blocked("nanbeige") == "memory"
            assert gate.activity()["active"][0]["peak_mib"] == 7120.1
            key = next(iter(gate.workers))
            gpu.forget_worker(77)
            gate.record_peaks({key: {77}}, {77: 15800})
            assert gate.peaks["cohere2"] == 7120.1
        assert gate.recent[0]["peak_mib"] == 7120.1
        gate.peaks["cohere2"] = 16000
        assert gate.exclusive("cohere2")
        async with gate.claim("cohere2"):
            assert gate.blocked("dexter") == "exclusive"
        gate.peaks["nanbeige"] = 3
        assert gate.budget("nanbeige") == gpu.BUDGET["nanbeige"]

    asyncio.run(run())


def test_same_model_stop_uses_exact_owner_and_rejects_stale_row(gate, center, monkeypatch):
    center.gpu_lock = center.local_models.gate = gate
    monkeypatch.setattr(models, "_listeners", lambda: set())
    monkeypatch.setattr(resources, "dedicated_mib", lambda pids: {p: p for p in pids})
    calls = []

    async def job(pid):
        async with gate.claim("cohere2"):
            gpu.track_worker(pid)
            await asyncio.Event().wait()

    async def stop(identity):
        calls.append(identity)
        center.workers[identity].cancel()
        await asyncio.gather(center.workers.pop(identity), return_exceptions=True)

    center.cancel = AsyncMock(side_effect=stop)

    async def run():
        first = center.workers["first"] = asyncio.create_task(job(101))
        second = center.workers["second"] = asyncio.create_task(job(102))
        await until(lambda: len(gate.active) == 2)
        rows = (await resources.resource_snapshot(center))["jobs"]["active"]
        assert all(row["cancellable"] for row in rows)
        assert [row["peak_mib"] for row in rows] == [101, 102]
        assert (await resources.cancel_ticket(center, rows[0]["id"]))["status"] == "cancelling"
        assert (await resources.cancel_ticket(center, rows[0]["id"]))["status"] == "inactive"
        assert first.cancelled() and not second.done() and calls == ["first"]
        assert gate.recent[0]["outcome"] == "cancelled"
        await resources.cancel_ticket(center, rows[1]["id"])
        assert calls == ["first", "second"] and not gate.locked()

    asyncio.run(run())


def test_unknown_ticket_is_noop(gate, center, client):
    center.gpu_lock = gate
    assert client.post("/api/v1/resources/tasks/missing/cancel").json() == {"status": "inactive"}
