import asyncio
import hmac
import socket
from types import SimpleNamespace

import httpx
import pytest
import test_control as shared
from fastapi import HTTPException

from jui import haru_control as haru
from jui.web import app

center = shared.center
store = shared.store


@pytest.mark.parametrize("valid", [True, False])
def test_ready_probe_requires_the_owned_worker(valid):
    key = "private test key"

    def response(request):
        assert request.url.path == "/__jui_haru_ready"
        assert key not in str(request.headers)
        challenge = request.headers["X-Jui-Haru-Probe"]
        proof = hmac.digest(key.encode(), f"{challenge}.ready".encode(), "sha256")
        return httpx.Response(
            200, json={"phase": "ready", "proof": proof.hex() if valid else "00"}
        )

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            assert await haru.probe_worker(client, key) == ("ready" if valid else None)

    asyncio.run(scenario())


def test_port_check_does_not_touch_foreign_listener(monkeypatch):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        monkeypatch.setattr(haru, "PORT", listener.getsockname()[1])
        with pytest.raises(HTTPException) as rejected:
            haru.check_port()
        assert rejected.value.status_code == 409
        assert listener.getsockname()[1] == haru.PORT


def test_haru_unavailable_does_not_start(center, monkeypatch):
    monkeypatch.setattr(haru, "missing_files", lambda: ["weights/model.safetensors"])
    assert center.haru.snapshot()["missing"] == ["weights/model.safetensors"]
    with pytest.raises(HTTPException) as rejected:
        center.haru.start(None)
    assert rejected.value.status_code == 503
    assert not center.haru.active


def test_start_timeout_reaps_the_worker(center, monkeypatch):
    monkeypatch.setattr(haru, "START_TIMEOUT", 0.02)

    async def scenario():
        worker_exited = asyncio.Event()

        async def worker(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                worker_exited.set()

        async def probe(*args):
            return None

        monkeypatch.setattr(haru, "run_worker", worker)
        monkeypatch.setattr(haru, "probe_worker", probe)
        with pytest.raises(ValueError, match="did not become ready"):
            await asyncio.wait_for(center.haru.serve(), 2)
        assert worker_exited.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["stop", "load_failure", "close"])
def test_haru_native_api_lifecycle(center, monkeypatch, outcome):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    monkeypatch.setattr(haru, "missing_files", list)
    monkeypatch.setattr(haru, "check_port", lambda: None)

    async def scenario():
        started = asyncio.Event()
        ready = asyncio.Event()
        worker_exited = asyncio.Event()
        starts = []

        async def wait_for_model_sleep():
            assert center.gpu_lock.locked()

        async def worker(script, args, on_line, *, python, cwd, payload):
            assert center.gpu_lock.locked()
            assert (script, args, python, cwd) == (
                haru.WORKER,
                ("--managed",),
                haru.PYTHON,
                haru.RUNTIME,
            )
            starts.append(payload["probe_key"])
            started.set()
            try:
                if outcome == "load_failure":
                    on_line("JUI_HARU_ERROR CUDA failed to load Haru")
                    return "worker emitted failure"
                await asyncio.Event().wait()
            finally:
                worker_exited.set()

        async def probe(_client, key):
            await started.wait()
            assert [key] == starts
            if outcome == "load_failure":
                return "failed"
            return "ready" if ready.is_set() else "loading"

        monkeypatch.setattr(
            app.state,
            "voice",
            SimpleNamespace(wait_for_model_sleep=wait_for_model_sleep),
            raising=False,
        )
        monkeypatch.setattr(haru, "run_worker", worker)
        monkeypatch.setattr(haru, "probe_worker", probe)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            url = "/api/v1/haru/"
            assert (await client.get(url + "status")).status_code == 401
            assert (await client.post(url + "start", json={})).status_code == 401
            client.headers["Authorization"] = "Bearer " + center.store.desktop_token()
            assert (
                await client.post(
                    url + "start", json={}, headers={"Origin": "https://example.com"}
                )
            ).status_code == 403
            assert (await client.get(url + "status")).json() == {
                "available": True,
                "status": "stopped",
                "url": None,
                "error": None,
                "missing": [],
            }
            assert not starts
            async with center.gpu_lock:
                assert (await client.post(url + "start", json={})).status_code == 409
                assert not starts
            created = (await client.post(url + "start", json={})).json()
            assert created["status"] == "starting" and created["url"] is None
            await asyncio.wait_for(started.wait(), 2)
            if outcome != "load_failure":
                assert (await client.post(url + "start", json={})).json()[
                    "status"
                ] == "starting"
                assert len(starts) == 1
                assert (await client.get("/api/v1/shutdown/status")).status_code == 409
                if outcome == "close":
                    await center.haru.close()
                else:
                    ready.set()
                    for _ in range(100):
                        state = (await client.get(url + "status")).json()
                        if state["status"] == "running":
                            break
                        await asyncio.sleep(0.01)
                    assert state["status"] == "running" and state["url"] == haru.URL
                    assert center.gpu_lock.locked()
                    assert (await client.post(url + "stop", json={})).json()[
                        "status"
                    ] == "stopping"
            await asyncio.wait_for(worker_exited.wait(), 2)
            for _ in range(100):
                state = (await client.get(url + "status")).json()
                if state["status"] in ("failed", "stopped"):
                    break
                await asyncio.sleep(0.01)
            assert state["url"] is None
            assert not center.gpu_lock.locked()
            if outcome == "load_failure":
                assert (
                    state["status"] == "failed"
                    and "failed to load Haru" in state["error"]
                )
            else:
                assert state["status"] == "stopped" and state["error"] is None
                assert (await client.post(url + "stop", json={})).json() == state

    asyncio.run(scenario())
