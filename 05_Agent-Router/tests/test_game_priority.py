"""Admission and workload control tests with synthetic GPU and temporary storage."""

import asyncio
from unittest.mock import AsyncMock

import pytest
import test_control as shared

from jui import gpu_scheduler as gpu
from jui import control_local_models as models
from jui import control_resources as resources
from jui.control import Control

store, center, client = shared.store, shared.center, shared.client
PREF = "/api/v1/preferences/resources"


@pytest.fixture
def gate(center, monkeypatch):
    monkeypatch.setattr(gpu, "host_headroom", lambda: 13000)
    monkeypatch.setattr(models, "_listeners", lambda: set())
    scheduler = gpu.GpuScheduler(lambda: (16303, 14800), 0.02)
    center.gpu_lock = center.local_models.gate = scheduler
    return scheduler


def test_game_mode_is_opt_in_persistent_and_leaves_bindings_alone(gate, center, store, client):
    original = store.get("roles", "global")
    assert not gate.game_priority
    for setting in ({"game_priority": 1}, {"video": "no"}, {"invalid": True}, {"bonsai": False}):
        assert client.put(PREF, json={"values": setting}).status_code >= 400
    center.local_models.retained = "bonsai"
    response = client.put(PREF, json={"values": {"game_priority": True, "video": False}})
    assert response.status_code == 200
    assert gate.game_priority and gate.disabled == {"video"}
    assert center.local_models.retained is None
    assert gate.reserve == 6144
    assert client.post("/api/v1/models/preheat", json={"model_ref": "bonsai"}).json() == {"status": "game_priority"}
    data = client.get("/api/v1/resources").json()
    assert data["gpu"]["game_priority"] and not data["workloads"]["video"]["enabled"]
    assert data["workloads"]["image"]["enabled"]
    restarted = Control(gpu.GpuScheduler(), store)
    assert restarted.gpu_lock.game_priority
    assert restarted.gpu_lock.disabled == {"video"}
    assert client.put(PREF, json={"values": {"game_priority": False}}).status_code == 200
    assert gate.reserve == gpu.RESERVE and gate.disabled == {"video"}
    assert store.get("roles", "global") == original


@pytest.mark.parametrize("key,reading", [
    ("image", (16303, 16000)), ("video", (16303, 14000)),
    ("streamtalk", (16303, 8000)), ("captions", None), ("local", (16303, 15000)),
])
def test_reject_before_launch_and_remove_ticket_when_game_budget_unavailable(gate, key, reading):
    gate.probe = lambda: reading
    gate.configure({"game_priority": True})

    async def run():
        async with asyncio.timeout(0.5):
            with pytest.raises(ValueError, match="Game priority"):
                async with gate.claim(key):
                    pytest.fail("Should not start")
            async with gate.claim("service-stop"):
                pass
        assert not gate.locked() and not gate.tickets

    asyncio.run(run())


def test_priority_serializes_and_normal_mode_resumes_sharing(gate):
    async def second():
        async with gate.claim("cohere2"):
            assert len(gate.active) == 2

    async def run():
        async with gate.claim("nanbeige"):
            gate.configure({"game_priority": True})
            task = asyncio.create_task(second())
            async with asyncio.timeout(2):
                while not gate.reasons:
                    await asyncio.sleep(0.01)
                assert gate.snapshot()["reason"] == "exclusive" and not task.done()
                gate.configure({"game_priority": False})
                await task
        assert not gate.locked()

    asyncio.run(run())


def test_disabled_workload_rejects_new_claim_not_running_one(gate):
    async def run():
        async with gate.claim("image"):
            gate.configure({"image": False})
            assert gate.snapshot()["running"] == ["image"]
            with pytest.raises(ValueError, match="disabled"):
                async with gate.claim("image"):
                    pytest.fail("disabled workload admitted")
            assert not gate.queue
        gate.configure({"image": True})
        async with gate.claim("image"):
            pass

    asyncio.run(run())


def test_game_priority_skips_maintenance_and_preserves_retention(gate, center):
    runtime = center.local_models
    runtime.started["bonsai"] = 42
    runtime.set_retention({"bonsai": "keep"})
    gate.configure({"game_priority": True})

    async def run():
        async with gate.claim("bonsai", opportunistic=True) as allowed:
            assert not allowed
        runtime.used("bonsai")
        assert runtime.retained is None and runtime.retention["bonsai"] == "keep"
        assert not gate.locked()

    asyncio.run(run())


@pytest.mark.parametrize("settings", [{"game_priority": True}, {"zonos": False}])
def test_idle_owned_voice_release_never_interrupts_running_speech(gate, settings):
    gate.release_idle = AsyncMock()

    async def run():
        async with gate.claim("zonos"):
            gate.configure(settings)
            gate.release_idle.assert_not_awaited()
        gate.release_idle.assert_awaited_once()
        assert not gate.locked()

    asyncio.run(run())


def test_same_model_shared_tickets_count_both_workers(gate, center, monkeypatch):
    monkeypatch.setattr(resources, "dedicated_mib", lambda pids: {pid: 400 for pid in pids})

    async def second():
        async with gate.claim("cohere2"):
            gpu.track_worker(1002)
            snapshot = await resources.resource_snapshot(center)
            assert snapshot["workloads"]["cohere2"]["dedicated_mib"] == 800

    async def run():
        async with gate.claim("cohere2"):
            gpu.track_worker(1001)
            await asyncio.wait_for(second(), 2)
            assert gate.process_ids() == {"cohere2": {1001}}
        assert not gate.process_ids()

    asyncio.run(run())


def test_worker_accounting_scoped_to_ticket(gate, center, monkeypatch):
    monkeypatch.setattr(resources, "dedicated_mib", lambda pids: {pid: pid * 0.5 for pid in pids})

    async def child():
        gpu.track_worker(534)

    async def run():
        async with gate.claim("cohere2"):
            await asyncio.create_task(child())
            status = await resources.resource_snapshot(center)
            assert status["workloads"]["cohere2"]["dedicated_mib"] == 267
            assert status["workloads"]["cohere2"]["state"] == "running"
            assert status["workloads"]["fish"]["dedicated_mib"] is None
            gpu.forget_worker(534)
            assert not gate.process_ids()
            gpu.track_worker(123)
        assert not gate.process_ids()
        assert not gate.tickets

    asyncio.run(run())


def test_catalog_covers_every_studio_gpu_workload_without_user_paths(gate, client):
    data = client.get("/api/v1/resources/catalog")
    assert data.status_code == 200
    items = data.json()
    keys = [item["id"] for item in items]
    assert len(keys) == len(set(keys)) == len(resources.WORKLOADS)
    assert set(keys) == set(gpu.BUDGET) - set(models.MANAGED_MODELS)
    assert all(set(item) == {"id", "name", "group", "shared", "installed", "budget_mib", "page"}
               for item in items)
    assert all(item["budget_mib"] > 0 for item in items)
    assert "firecrawl" not in keys
