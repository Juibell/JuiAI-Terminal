import asyncio
import socket
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from jui import control_local_models as models


@pytest.mark.skipif(sys.platform != "win32", reason="Windows listener snapshot")
def test_real_listener_tracks_open_and_close():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert port in models._listening_ports()
    assert port not in models._listening_ports()


def test_only_absent_explicit_loopback_ports_may_be_skipped():
    assert models._absent(models.MUSE_BASE, set())
    assert not models._absent(models.MUSE_BASE, {8087})
    assert not models._absent(models.MUSE_BASE, None)
    assert not models._absent("http://localhost:8087/v1", set())
    assert not models._absent("http://[::1]:8087/v1", set())


@pytest.fixture
def runtime(monkeypatch):
    monkeypatch.setattr(models, "load_secrets", lambda: {"model_key": "fake"})
    runtime = models.ManagedModels(SimpleNamespace(key=lambda _: "fake"), SimpleNamespace(close=AsyncMock()))
    runtime.start = AsyncMock()
    return runtime


def test_closed_ports_skip_http_but_still_launch(runtime, monkeypatch):
    monkeypatch.setattr(models, "_listening_ports", set)
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(side_effect=AssertionError("no listener")))
    asyncio.run(runtime.ensure({"model_id": models.MUSE_ALIAS,
        "provider": {"id": "muse15", "base_url": models.MUSE_BASE}}))
    runtime.start.assert_awaited_once_with("muse15")


@pytest.mark.parametrize("ports", [None, {8087}])
def test_occupied_port_never_replaced(runtime, monkeypatch, ports):
    monkeypatch.setattr(models, "_listening_ports", lambda: ports)

    async def get(self, url, **kwargs):
        if url.endswith("/props"):
            raise httpx.ConnectError("not running")
        return httpx.Response(200, request=httpx.Request("GET", url), json={"data": [{"id": "other"}]})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    with pytest.raises(ValueError, match="different model"):
        asyncio.run(runtime.ensure({"model_id": models.MUSE_ALIAS,
            "provider": {"id": "muse15", "base_url": models.MUSE_BASE}}))
    runtime.start.assert_not_awaited()


def test_awake_model_must_really_sleep(runtime, monkeypatch):
    monkeypatch.setattr(models, "_listening_ports", lambda: {8087})
    answers = iter([False, True])

    async def get(self, url, **kwargs):
        assert url == "http://127.0.0.1:8087/props"
        return httpx.Response(200, request=httpx.Request("GET", url), json={"is_sleeping": next(answers)})

    delay = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(asyncio, "sleep", delay)
    asyncio.run(models.wait_for_model_sleep())
    delay.assert_awaited_once_with(1)
