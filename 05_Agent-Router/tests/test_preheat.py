"""No external endpoints, GPU or user data are used here."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import test_control as shared

from jui import control_local_models as models, gpu_scheduler
from jui.control_models import ModelEngine
from jui.gpu_scheduler import GpuScheduler

store = shared.store
center = shared.center
client = shared.client


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setattr(gpu_scheduler, "host_headroom", lambda: 8192)
    return GpuScheduler(lambda: (16384, 15200), 0.1)


@pytest.mark.parametrize("memory,host", [(None, 8192), ((16384, 6000), 8192),
                                         ((16384, 15000), 2048), ((16384, 15000), None)])
def test_no_speculation_when_tight_or_unknown(gate, monkeypatch, memory, host):
    gate.probe = lambda: memory
    monkeypatch.setattr(gpu_scheduler, "host_headroom", lambda: host)
    gate.release_idle = AsyncMock()

    async def run():
        async with gate.claim("bonsai", opportunistic=True) as admitted:
            assert not admitted
        assert not gate.locked()
        gate.release_idle.assert_not_awaited()

    asyncio.run(run())


def test_background_loses_to_new_foreground_request(gate, monkeypatch):
    original = gate.sample
    probing = asyncio.Event()
    done = asyncio.Event()

    async def delayed():
        probing.set()
        await done.wait()
        await original()

    monkeypatch.setattr(gate, "sample", delayed)

    async def idle():
        async with gate.claim("bonsai", opportunistic=True) as admitted:
            assert admitted is False

    async def foreground():
        async with gate.claim("muse15"):
            await idle()
            assert len(gate.queue) == 0

    async def run():
        pending = asyncio.create_task(idle())
        await probing.wait()
        task = asyncio.create_task(foreground())
        await asyncio.sleep(0)
        done.set()
        await asyncio.gather(task, pending)
        assert not gate.locked()

    asyncio.run(run())


def test_preheat_endpoint_is_local_opt_in_and_busy_aware(client, center, monkeypatch):
    launch = AsyncMock(return_value="ready")
    monkeypatch.setattr(center.local_models, "preheat", launch)
    path = "/api/v1/models/preheat"
    body = {"model_ref": "bonsai", "typing": True}
    assert client.post(path, json=body).json()["status"] == "disabled"
    assert client.post(path, json={"model_ref": "cloud"}).status_code == 422
    pref = "/api/v1/preferences/preheat"
    assert client.put(pref, json={"values": {"typing": "true"}}).status_code >= 400
    assert client.put(pref, json={"values": {"typing": True}}).json()["typing"] is True
    for model in ("muse15", "qwen38"):
        assert client.post(path, json={**body, "model_ref": model}).json()["status"] == "disabled"
    center.maintenance = True
    assert client.post(path, json=body).json()["status"] == "busy"
    center.maintenance = False
    launch.assert_not_awaited()
    assert client.post(path, json=body).json()["status"] == "ready"
    launch.assert_awaited_once()
    assert not center.store.list("run") and not center.store.list("conversation")


def test_external_listener_or_voice_is_never_displaced(gate, store, monkeypatch):
    voice = SimpleNamespace(owned=False, close=AsyncMock())
    runtime = models.ManagedModels(store, voice, gate)
    monkeypatch.setattr(models, "_listeners", lambda: {(8085, 4567)})
    runtime.started["bonsai"] = 1111
    launch = AsyncMock()
    monkeypatch.setattr(runtime, "ensure", launch)
    profile = store.resolve("main")

    async def run():
        assert not await runtime.resident("bonsai")
        assert await runtime.preheat(profile, None) == "busy"
        voice.owned = True
        assert await runtime.preheat(profile, None) == "busy"
        profile["provider"]["local"] = False
        assert await runtime.preheat(profile, None) == "unsupported"
        voice.close.assert_not_awaited()
        launch.assert_not_awaited()

    asyncio.run(run())


def test_keeper_does_not_wake_sleeping_server(gate, store, monkeypatch):
    runtime = models.ManagedModels(store, None, gate)
    runtime.started["bonsai"] = 1111
    resident = AsyncMock(return_value=False)
    monkeypatch.setattr(runtime, "resident", resident)
    monkeypatch.setattr(gate, "watch", AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    touch = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "get", touch)
    asyncio.run(runtime._keep("bonsai", time.monotonic() + 30))
    resident.assert_awaited_once()
    touch.assert_not_awaited()


def test_timed_retention_is_bounded_and_cleanup_cancels(gate, store, monkeypatch):
    runtime = models.ManagedModels(store, None, gate)
    runtime.started["bonsai"] = 1111
    deadlines = []

    async def keep(identity, deadline):
        deadlines.append(round(deadline - time.monotonic()))
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime, "_keep", keep)

    async def run():
        runtime.used("bonsai")
        await asyncio.sleep(0)
        first = runtime.keep_task
        runtime.used("bonsai")
        await asyncio.sleep(0)
        assert first.cancelled() and deadlines == [24, 56]
        runtime.started.clear()
        await runtime.close()
        assert runtime.keep_task is None

    asyncio.run(run())


def test_import_failure_waits_for_launcher(gate, store, monkeypatch):
    engine = ModelEngine(store, gate)
    monkeypatch.setattr(engine, "load_transport", AsyncMock(side_effect=RuntimeError("import failed")))
    finished = []

    async def launch():
        await asyncio.sleep(0.01)
        finished.append(True)

    with pytest.raises(RuntimeError, match="import failed"):
        asyncio.run(engine.prepare_local(launch()))
    assert finished
