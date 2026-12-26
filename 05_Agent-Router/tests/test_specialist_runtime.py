"""Verify deferred delivery without installing models or launching CUDA."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import test_control as shared

from jui import specialist_runtime as runtime
from jui.gpu_scheduler import GpuScheduler

store = shared.store
center = shared.center
client = shared.client


@pytest.fixture
def pool(monkeypatch):
    monkeypatch.setattr(runtime, "MEDIA", Path(sys.executable))
    monkeypatch.setattr(runtime, "host_headroom", lambda: 16000)
    monkeypatch.setattr(runtime, "pack_ready", lambda _: True)
    return runtime.SpecialistRuntime(GpuScheduler(lambda: (16303, 15000)))


@pytest.fixture
def requests_seen(monkeypatch):
    seen = []

    async def worker(script, args, progress, **kwargs):
        if args:
            assert args == ["--prepare-cpu"] and "payload" not in kwargs
            payload = await kwargs["deferred_payload"](123)
        else:
            payload = kwargs["payload"]
        seen.append(payload)
        progress("STUDIO_PROGRESS 60")
        return "done"

    monkeypatch.setattr(runtime, "run_worker", worker)
    return seen


@pytest.mark.parametrize("key", ["rank", "decision"])
def test_no_payload_until_exclusive_admission(pool, requests_seen, key):
    async def run():
        assert pool.prepare() == "preparing"
        worker = pool.spare
        await asyncio.wait_for(worker.ready.wait(), 1)
        assert pool.prepare() == "ready" and pool.spare is worker and not requests_seen
        payload = {"tool": key, "text": "only after admission"}
        with pytest.raises(ValueError, match="ticket"):
            await pool.run(payload, None)
        assert not pool.gate.process_ids() and not requests_seen
        async with pool.gate.claim(key):
            lines = []

            def progress(line):
                assert pool.gate.process_ids() == {key: {123}}
                lines.append(line)

            assert await pool.run(payload, progress) == "done"
            assert not pool.gate.process_ids()
        assert lines == ["STUDIO_PROGRESS 60"]
        assert requests_seen == [payload] and worker.task.done() and pool.status() == "idle"

    asyncio.run(run())


def test_disabled_or_constrained(pool, monkeypatch, requests_seen):
    async def run():
        pool.enabled = False
        assert pool.prepare() == "unavailable"
        pool.enabled = True
        pool.gate.game_priority = True
        assert pool.prepare() == "unavailable"
        pool.gate.game_priority = False
        pool.gate.disabled = {"rank", "decision"}
        assert pool.prepare() == "unavailable"
        pool.gate.disabled.clear()
        monkeypatch.setattr(runtime, "host_headroom", lambda: 4000)
        assert pool.prepare() == "unavailable" and not pool.spare
        async with pool.gate.claim("rank"):
            assert await pool.run({"tool": "rank"}, lambda _: None) == "done"
        assert requests_seen == [{"tool": "rank"}]

    asyncio.run(run())


def test_no_spare_for_missing_or_disabled_packages(pool, requests_seen, monkeypatch):
    monkeypatch.setattr(runtime, "pack_ready", lambda key: key == "decision")
    pool.gate.disabled = {"decision"}
    assert asyncio.run(pool.hint()) == "unavailable"
    assert not pool.spare and not requests_seen


def test_budget_rechecked_before_payload(pool, requests_seen):
    async def run():
        pool.prepare()
        worker = pool.spare
        async with pool.gate.claim("rank"):
            pool.gate.probe = lambda: (16303, 3400)
            with pytest.raises(ValueError, match="budget"):
                await pool.run({"tool": "rank"}, None)
        assert worker.task.done() and not requests_seen

    asyncio.run(run())


def test_spare_expires_and_close_is_idempotent(pool, requests_seen):
    async def run():
        pool.ttl = 0.025
        pool.prepare()
        worker = pool.spare
        await asyncio.wait_for(pool.watcher, 2)
        assert worker.task.cancelled() and not pool.spare
        pool.prepare()
        worker = pool.spare
        await pool.clear()
        await pool.clear()
        assert worker.task.done() and not requests_seen

    asyncio.run(run())


@pytest.mark.parametrize("before_delivery", [False, True])
def test_fallback_only_before_delivery(pool, monkeypatch, before_delivery):
    calls = []

    async def broken(script, args, progress, **kwargs):
        if args:
            if not before_delivery:
                calls.append(await kwargs["deferred_payload"](123))
            raise ValueError("worker not available")
        calls.append(kwargs["payload"])
        return "cold"

    monkeypatch.setattr(runtime, "run_worker", broken)

    async def run():
        pool.prepare()
        payload = {"tool": "decision"}
        async with pool.gate.claim("decision"):
            if before_delivery:
                assert await pool.run(payload, None) == "cold"
            else:
                with pytest.raises(ValueError, match="worker not available"):
                    await pool.run(payload, None)
        assert calls == [payload]

    asyncio.run(run())


def test_cancel_during_import_and_after_admission(pool, monkeypatch):
    async def run(delivered):
        entered = asyncio.Event()

        async def block(script, args, progress, **kwargs):
            if delivered:
                await kwargs["deferred_payload"](321)
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(runtime, "run_worker", block)
        pool.prepare()
        worker = pool.spare
        async with pool.gate.claim("decision"):
            task = asyncio.create_task(pool.run({"tool": "decision"}, None))
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not pool.gate.process_ids()
        assert worker.task.done() and pool.spare is None

    asyncio.run(run(False))
    asyncio.run(run(True))


def test_hint_and_settings_do_not_generate_or_store_chat(client, center, pool, monkeypatch):
    center.specialist_runtime = pool
    center.gpu_lock = pool.gate
    monkeypatch.setattr(pool, "prepare", lambda: "preparing")
    path = "/api/v1/models/prepare-specialists"
    pref = "/api/v1/preferences/preheat"
    assert client.post(path, json={}).json() == {"status": "preparing"}
    assert client.put(pref, json={"values": {"specialists": 1}}).status_code == 400
    assert client.put(pref, json={"values": {"specialists": False}}).json()["typing"] is False
    assert client.post(path, json={}).json()["status"] == "disabled"
    assert not center.store.list("message") and not center.store.list("run")


@pytest.mark.parametrize("key", ["cohere2", "firered"])
def test_speech_standby_is_one_shot_and_cannot_cross_models(key, pool, requests_seen):
    async def run():
        speech = runtime.SpecialistRuntime(pool.gate, speech=key)
        speech.python = Path(sys.executable)
        assert speech.prepare() == "preparing"
        worker = speech.spare
        await asyncio.wait_for(worker.ready.wait(), 1)
        assert not requests_seen and not pool.gate.locked()
        assert pool.prepare() == "busy"
        assert speech.prepare() == "ready" and speech.spare is worker
        payload = {"tool": key, "wav": "fixture"}
        with pytest.raises(ValueError, match="ticket"):
            await speech.run(payload, None)
        async with pool.gate.claim(key):
            with pytest.raises(ValueError, match="ticket"):
                await speech.run({"tool": "rank"}, None)
            assert not requests_seen
            assert await speech.run(payload, lambda _: None) == "done"
        assert requests_seen == [payload] and worker.task.done()
        assert not pool.gate.cpu_spare and not pool.gate.process_ids()
        assert pool.prepare() == "preparing"
        await pool.clear()

    asyncio.run(run())


def test_speech_respects_host_pressure_and_expiry(pool, requests_seen, monkeypatch):
    async def run():
        speech = runtime.SpecialistRuntime(pool.gate, speech="cohere2")
        speech.python = Path(sys.executable)
        monkeypatch.setattr(runtime, "host_headroom", lambda: 11000)
        assert speech.prepare() == "unavailable"
        monkeypatch.setattr(runtime, "host_headroom", lambda: 16000)
        speech.ttl = 0.04
        assert speech.prepare() == "preparing"
        worker = speech.spare
        await asyncio.wait_for(speech.watcher, 2)
        assert worker.task.cancelled() and not requests_seen and not pool.gate.cpu_spare
        pool.gate.game_priority = True
        assert speech.prepare() == "unavailable"
        pool.gate.configure({"cohere2": False})
        assert await speech.hint() == "disabled"

    asyncio.run(run())


@pytest.mark.parametrize(("setting", "key"), [("firered", "firered"), ("cohere", "cohere2")])
def test_speech_preheat_preferences_are_independent(setting, key, client, center, pool, monkeypatch):
    center.gpu_lock = pool.gate
    speech = runtime.SpecialistRuntime(pool.gate, speech=key)
    setattr(center, "firered_runtime" if setting == "firered" else "asr_runtime", speech)
    runtime_mock = AsyncMock(return_value="ready")
    monkeypatch.setattr(speech, "hint", runtime_mock)
    url = f"/api/v1/models/prepare-{setting}"
    assert client.post(url, json={}).json()["status"] == "ready"
    runtime_mock.assert_awaited_once_with()
    previous = center.store.get("roles", "global")
    pref = "/api/v1/preferences/preheat"
    assert client.put(pref, json={"values": {setting: 1}}).status_code == 400
    saved = client.put(pref, json={"values": {setting: False}}).json()
    assert saved["specialists"] and saved["firered" if setting == "cohere" else "cohere"]
    assert client.post(url, json={}).json()["status"] == "disabled"
    assert center.store.get("roles", "global") == previous
    assert not center.store.list("message") and not center.store.list("run")
