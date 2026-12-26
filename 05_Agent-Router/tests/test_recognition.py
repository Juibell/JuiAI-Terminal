import asyncio
from unittest.mock import AsyncMock

import pytest
import test_control as shared

from jui import control_api, recognition
from jui.gpu_scheduler import GpuScheduler, speech_result
from jui.studio_models import COHERE_ID

store, center, client = shared.store, shared.center, shared.client


@pytest.fixture
def dual(center, monkeypatch):
    store = center.store
    store.put("provider", {**store.get("provider", "firered"), "id": "cohere2"})
    store.put("model", {**store.get("model", "firered"), "id": "cohere2", "provider_id": "cohere2",
                        "model_id": COHERE_ID})
    center.gpu_lock = GpuScheduler(lambda: (16303, 15100))
    monkeypatch.setattr(recognition, "installed", lambda _: True)
    monkeypatch.setattr(recognition, "host_headroom", lambda: 16000)
    return center


def select(center, mode, seconds):
    prefs = center.store.get("preferences", "voice")
    center.store.put("preferences", {**prefs, "recognition": mode})
    result, rule = asyncio.run(recognition.route(center, "default", seconds))
    return result["id"], rule


def test_short_long_pressure_and_independent_explicit_modes(dual):
    assert select(dual, "bound", 2) == ("firered", "bound")
    assert select(dual, "auto", 12) == ("cohere2", "short")
    assert select(dual, "auto", 13) == ("firered", "long")
    dual.gpu_lock = GpuScheduler(lambda: (16303, 10500))
    assert select(dual, "auto", 35) == ("cohere2", "pressure")
    assert select(dual, "quality", 2) == ("firered", "quality")
    assert select(dual, "speed", 35) == ("cohere2", "speed")
    assert dual.store.roles_for("default")["bindings"]["asr"] == "firered"


def test_disabled_missing_or_misconfigured_profiles(dual):
    dual.gpu_lock.configure({"cohere2": False})
    assert select(dual, "auto", 1) == ("firered", "fallback")
    with pytest.raises(ValueError, match="unavailable"):
        select(dual, "speed", 1)
    dual.gpu_lock.configure({})
    dual.store.put("provider", {**dual.store.get("provider", "cohere2"), "protocol": "openai", "local": False})
    assert select(dual, "auto", 2) == ("firered", "fallback")
    dual.gpu_lock.configure({"firered": False})
    with pytest.raises(ValueError, match="unavailable"):
        select(dual, "auto", 2)


def test_workspace_and_external_binding_win(dual):
    dual.store.put("workspace_roles", {"id": "default", "bindings": {"asr": "firered"}})
    assert select(dual, "speed", 2) == ("firered", "workspace")
    dual.store.put("provider", {**dual.store.get("provider", "firered"), "protocol": "openai", "local": False})
    assert select(dual, "speed", 2) == ("firered", "bound")


def test_request_metrics_no_content_or_retry(dual, client, monkeypatch):
    assert client.put("/api/v1/preferences/voice", json={"values": {"recognition": []}}).status_code == 400
    assert client.put("/api/v1/preferences/voice", json={"values": {"recognition": "auto"}}).status_code == 200
    monkeypatch.setattr(shared.app.state, "voice", type("Voice", (), {"validate_audio": lambda self, data: bytes(32000)})(),
                        raising=False)
    async def recognize(c, voice, profile, audio):
        async with c.gpu_lock.claim(profile["id"]):
            return speech_result({"text": "private words", "load_ms": 345})
    call = AsyncMock(side_effect=recognize)
    monkeypatch.setattr(control_api, "voice_transcribe", call)
    result = client.post("/api/v1/voice/transcribe", content=b"fixture").json()
    assert result["text"] == "private words"
    entry = result["recognition"]
    assert entry["model"] == "cohere2" and entry["duration_ms"] == 2000
    assert entry["load_ms"] == 345 and entry["wait_ms"] >= 0
    assert "private words" not in str(dual.voice_history)
    dual.voice_history.appendleft(("other", {"model": "unrelated"}))
    assert client.get("/api/v1/voice/history").json() == [entry]
    call.side_effect = ValueError("no retry")
    assert client.post("/api/v1/voice/transcribe", content=b"fixture").status_code >= 400
    assert call.await_count == 2 and dual.voice_history[0][1]["status"] == "failed"
    assert not dual.voice_workers
