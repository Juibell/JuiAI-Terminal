import asyncio

import pytest
import test_control as shared

from jui import local_studio, studio_models
from jui.gpu_scheduler import BUDGET, RESERVE, GpuScheduler

center = shared.center
store = shared.store


async def until(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.005)


@pytest.mark.parametrize(
    "large", ["bonsai", "qwen38", "muse15", "ace", "vidu", "ideogram", "video", "custom"]
)
def test_exclusive_fifo(large):
    async def scenario():
        gate = GpuScheduler(lambda: (16303, 14700), 0.01)
        order = []
        hold = asyncio.Event()

        async def work(key):
            async with gate.claim(key):
                order.append(key)
                if key == large:
                    await hold.wait()

        async with gate.claim("nanbeige"):
            first = asyncio.create_task(work(large))
            await until(lambda: gate.snapshot()["reason"] == "exclusive")
            second = asyncio.create_task(work("dexter"))
            await until(lambda: gate.snapshot()["queued"] == 2)
            assert not order
        await until(lambda: bool(order))
        assert order == [large]
        assert gate.snapshot()["exclusive"]
        hold.set()
        await asyncio.gather(first, second)
        assert order == [large, "dexter"]
        assert not gate.locked()

    asyncio.run(scenario())


def test_muse_requires_telemetry_and_reuses_its_own_allocation():
    async def scenario():
        state = [None]
        gate = GpuScheduler(lambda: state[0], 0.01)

        async def resident(key):
            return key == "muse15"

        async def use():
            async with gate.claim("muse15"):
                return gate.snapshot()["exclusive"]

        task = asyncio.create_task(use())
        await until(lambda: gate.snapshot()["reason"] == "telemetry")
        state[0] = (16303, RESERVE + 100)
        await until(lambda: gate.snapshot()["reason"] == "memory")
        gate.resident = resident
        assert await asyncio.wait_for(task, 2)
        assert not gate.locked()

    asyncio.run(scenario())


def test_host_pressure_queues_only_additional_shared_jobs(monkeypatch):
    from jui import gpu_scheduler

    async def scenario():
        gate = GpuScheduler(lambda: (16303, 14900), 0.01)
        free = [gpu_scheduler.HOST_RESERVE - 1]
        monkeypatch.setattr(gpu_scheduler, "host_headroom", lambda: free[0])

        async def second():
            async with gate.claim("cohere2"):
                return gate.snapshot()["running"]

        async with gate.claim("nanbeige"):
            worker = asyncio.create_task(second())
            await until(lambda: gate.snapshot()["reason"] == "system-memory")
            assert gate.snapshot()["running"] == ["nanbeige"]
            free[0] += 1
            assert await asyncio.wait_for(worker, 1) == ["nanbeige", "cohere2"]
        assert not gate.locked()

    asyncio.run(scenario())


def test_live_pressure_releases_and_reservations_cover_lazy_load(monkeypatch):
    monkeypatch.setattr("jui.gpu_scheduler.host_headroom", lambda: 8192)
    async def scenario():
        state = [(16303, 14700)]
        gate = GpuScheduler(lambda: state[0], 0.01)
        hold = asyncio.Event()

        async def work(key):
            async with gate.claim(key):
                await hold.wait()

        async with gate.claim("nanbeige"):
            state[0] = (16303, RESERVE + BUDGET["cohere2"] - 1)
            audio = asyncio.create_task(work("cohere2"))
            await until(lambda: gate.snapshot()["reason"] == "memory")
            state[0] = (16303, 14700)
            await until(lambda: len(gate.active) == 2)
            # Simulate the driver still reporting all memory as free during cold load.
            third = asyncio.create_task(work("dexter"))
            await until(lambda: gate.snapshot()["reason"] == "memory")
            assert len(gate.active) == 2
            third.cancel()
            with pytest.raises(asyncio.CancelledError):
                await third
            hold.set()
            await audio
        assert not gate.locked()

    asyncio.run(scenario())


def test_unavailable_probe_serializes_and_cancel_wakes_next():
    async def scenario():
        state = [None]
        gate = GpuScheduler(lambda: state[0], 0.01)

        async def work(key):
            async with gate.claim(key):
                return True

        async with gate.claim("nanbeige"):
            big = asyncio.create_task(work("ace"))
            await until(lambda: gate.snapshot()["reason"] == "telemetry")
            small = asyncio.create_task(work("dexter"))
            big.cancel()
            await asyncio.gather(big, return_exceptions=True)
            assert not small.done()
            state[0] = (16303, 14900)
            # An unknown initial budget stays exclusive until released.
            await until(lambda: gate.snapshot()["reason"] == "memory")
        assert await small
        with pytest.raises(RuntimeError):
            async with gate.claim("ace"):
                raise RuntimeError("worker stopped")
        assert not gate.locked()

    asyncio.run(scenario())


def test_display_polls_share_reading_but_admission_rechecks():
    async def scenario():
        readings = iter([(16303, 14500), (16303, 2000)])
        gate = GpuScheduler(lambda: next(readings), 5)
        first, second = await asyncio.gather(gate.sample(display=True), gate.sample(display=True))
        assert first["free"] == second["free"] == 14500

        async def attempt():
            async with gate.claim("muse15"):
                pytest.fail("Stale display readings must never grant GPU access")

        task = asyncio.create_task(attempt())
        await until(lambda: gate.snapshot()["reason"] == "memory")
        current = await gate.sample(display=True)
        assert current["free"] == 2000 and current["queued"] == 1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not gate.locked()

    asyncio.run(scenario())


def test_warm_model_reuse_preserves_headroom_and_exclusion():
    async def scenario():
        state = [(16303, RESERVE - 1)]
        gate = GpuScheduler(lambda: state[0], 0.01)

        async def warm(key):
            return key == "bonsai"

        gate.resident = warm
        entered = asyncio.Event()
        hold = asyncio.Event()

        async def work(key):
            async with gate.claim(key):
                entered.set()
                await hold.wait()

        first = asyncio.create_task(work("bonsai"))
        await until(lambda: gate.snapshot()["reason"] == "memory")
        assert not entered.is_set()
        state[0] = (16303, 4096)
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(work("qwen38"))
        await until(lambda: gate.snapshot()["reason"] == "exclusive")
        hold.set()
        await first
        await until(lambda: gate.snapshot()["reason"] == "memory")
        state[0] = (16303, 15000)
        await asyncio.wait_for(second, 1)
        assert not gate.locked()

    asyncio.run(scenario())


def test_ready_profiles_do_not_replace_default_bindings(tmp_path, store, monkeypatch):
    roles = store.get("roles", "global")
    monkeypatch.setattr(
        studio_models,
        "TOOLS",
        {name: (name, tmp_path, [], ["ready"]) for name in ("cohere2", "nanbeige")},
    )
    studio_models.seed_profiles(store)
    with pytest.raises(KeyError):
        store.get("model", "nanbeige")
    (tmp_path / "ready").touch()
    studio_models.seed_profiles(store)
    studio_models.seed_profiles(store)
    assert store.resolve("main", override="nanbeige")["model_id"] == studio_models.ALIAS
    assert store.resolve("asr", override="cohere2")["provider"]["local"]
    assert store.get("roles", "global") == roles


def test_studio_cancels_only_waiting_job(center, monkeypatch, tmp_path):
    async def scenario():
        gate = center.gpu_lock = GpuScheduler(lambda: (16303, 14700), 0.01)
        run = center.studio
        hold = asyncio.Event()

        async def execute(job, body, *_):
            async with gate.claim(body.tool):
                run.update(job, status="running")
                await hold.wait()
                run.update(job, status="completed")

        monkeypatch.setattr(run, "execute", execute)
        monkeypatch.setattr(
            local_studio,
            "inventory",
            lambda: [{"id": i, "missing": []} for i in ("ace", "nanbeige")],
        )
        a = run.submit(
            local_studio.StudioInput(
                tool="ace", mode="compose", text="music", output_dir=str(tmp_path)
            ),
            None,
        )
        await until(lambda: run.jobs[a["id"]]["status"] == "running")
        b = run.submit(
            local_studio.StudioInput(tool="nanbeige", mode="generate", text="hi"), None
        )
        await until(lambda: gate.snapshot()["queued"] == 1)
        run.cancel(b["id"])
        await until(lambda: run.running == [a["id"]])
        assert run.jobs[b["id"]]["status"] == "cancelled"
        assert run.jobs[a["id"]]["status"] == "running"
        hold.set()
        await until(lambda: not run.running)
        assert not gate.locked()

    asyncio.run(scenario())
