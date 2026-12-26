"""Resource telemetry and idle leases, without starting any native servers."""

import asyncio
from unittest.mock import AsyncMock

import pytest
import test_control as shared

from jui import control_local_models as local
from jui import control_resources as resources
from jui.control_store import ControlStore
from jui.gpu_scheduler import GpuScheduler

store, center, client = shared.store, shared.center, shared.client


@pytest.fixture
def managed(center, monkeypatch):
    gate = GpuScheduler(lambda: (16384, 12000), interval=1)
    center.gpu_lock = center.local_models.gate = gate
    monkeypatch.setattr(resources, "host_headroom", lambda: 12288)
    monkeypatch.setattr(local, "_listeners", lambda: {(8085, 100), (8087, 200)})
    monkeypatch.setattr(resources, "dedicated_mib", lambda pids: {100: 8123.4} if pids == {100} else {})
    center.local_models.started = {"bonsai": 100, "muse15": 999}
    center.local_models.load_ms["bonsai"] = 1234
    monkeypatch.setattr(center.local_models, "sleeping", AsyncMock(return_value=False))
    monkeypatch.setattr(center.local_models, "launch", AsyncMock(side_effect=AssertionError("never launch/stop")))
    return center.local_models


def test_resource_api_only_observes_owned_processes(client, managed):
    result = client.get("/api/v1/resources")
    assert result.status_code == 200
    data = result.json()
    assert data["gpu"]["free"] == 12000 and data["host_mib"] == 12288
    bonsai, muse, qwen = data["models"]
    assert bonsai["pid"] == 100 and bonsai["state"] == "loaded"
    assert bonsai["load_ms"] == 1234 and bonsai["dedicated_mib"] == 8123.4
    assert bonsai["budget_mib"] != bonsai["dedicated_mib"]
    assert muse["state"] == "external" and muse["pid"] is None and muse["dedicated_mib"] is None
    assert qwen["state"] == "stopped"
    managed.sleeping.assert_awaited_once_with("bonsai")
    assert "secret_ref" not in result.text and "provider" not in result.text
    managed.launch.assert_not_awaited()


@pytest.mark.parametrize("sleeping,expected", [(True, "sleeping"), (None, "unknown")])
def test_missing_counter_is_not_zero(client, managed, monkeypatch, sleeping, expected):
    managed.sleeping.return_value = sleeping
    monkeypatch.setattr(resources, "dedicated_mib", lambda _: {})
    row = client.get("/api/v1/resources").json()["models"][0]
    assert row["state"] == expected and row["dedicated_mib"] is None


def test_resource_api_retention_validation_and_persistence(client, managed, store):
    path = "/api/v1/preferences/retention"
    for value in ({"other": "quick"}, {"bonsai": "always"}, {"bonsai": []}):
        assert client.put(path, json={"values": value}).status_code >= 400
    for key, policy in (("bonsai", "keep"), ("muse15", "quick")):
        result = client.put(path, json={"values": {key: policy}})
        assert result.status_code == 200 and managed.retention[key] == policy
    reopened = ControlStore(store.directory, store.library, store.vault)
    prefs = reopened.get("preferences", "retention")
    assert prefs["bonsai"] == "keep" and prefs["muse15"] == "quick"
    assert reopened.resolve("main")["id"] == "bonsai"


def test_release_cancels_only_selected_lease(client, managed):
    managed.retained = "bonsai"
    assert client.post("/api/v1/resources/other/release").status_code == 404
    assert client.post("/api/v1/resources/muse15/release").json()["status"] == "idle"
    assert managed.retained == "bonsai"
    managed.loading.add("bonsai")
    path = "/api/v1/resources/bonsai/release"
    assert client.post(path).json()["status"] == "busy" and managed.retained == "bonsai"
    managed.loading.clear()
    assert client.post(path).json()["status"] == "releasing"
    assert managed.retained is None
    assert client.get("/api/v1/resources").json()["models"][0]["state"] == "releasing"
    assert client.post(path).json()["status"] == "idle"
    managed.launch.assert_not_awaited()


def test_queue_fifo_and_cancel_cleanup(managed):
    gate = managed.gate

    async def work(key):
        async with gate.claim(key):
            pass

    async def run():
        async with gate.claim("bonsai"):
            a = asyncio.create_task(work("muse15"))
            b = asyncio.create_task(work("fish"))
            async with asyncio.timeout(3):
                while not gate.reasons:
                    await asyncio.sleep(0.005)
            jobs = gate.activity()
            assert jobs["active"][0]["key"] == "bonsai"
            assert [item["key"] for item in jobs["waiting"]] == ["muse15", "fish"]
            assert jobs["waiting"][0]["reason"] == "exclusive"
            a.cancel()
            await asyncio.gather(a, return_exceptions=True)
            assert gate.activity()["waiting"][0]["key"] == "fish"
        await b
        assert not gate.tickets and not gate.locked() and gate.sampled_at is None

    asyncio.run(run())


def test_keep_policy_yields_and_fast_release_does_not_renew(managed, monkeypatch):
    deadlines = []

    async def keep(identity, deadline):
        deadlines.append(deadline)
        await asyncio.Event().wait()

    monkeypatch.setattr(managed, "_keep", keep)

    async def run():
        managed.set_retention({"bonsai": "keep"})
        managed.used("bonsai")
        await asyncio.sleep(0)
        assert deadlines == [float("inf")]
        previous = managed.keep_task
        managed.set_retention({"bonsai": "quick"})
        await asyncio.sleep(0)
        assert previous.cancelled() and managed.retained is None
        managed.used("bonsai")
        assert managed.retained is None

    asyncio.run(run())
