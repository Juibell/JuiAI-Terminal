import asyncio
import base64
import io
import json
import wave
from types import SimpleNamespace

import httpx
import pytest
import test_control as shared
from fastapi import HTTPException
from pydantic import ValidationError

from jui import avatar
from jui.control_api import SpeechInput, speak
from jui.web import app

store = shared.store
center = shared.center


def voice(seconds=1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(seconds * 32000))
    return base64.b64encode(buffer.getvalue()).decode()


def test_avatar_input_and_motion_validation():
    assert len(avatar.decode_audio(voice(1))) == 32000
    for raw in (voice(41), "a", "aGVsbG8=", voice(1)[:-100]):
        with pytest.raises(ValueError):
            avatar.decode_audio(raw)
    for fields in ({"seconds": 11}, {"prompt": "a" * 281}, {"input_path": "unsafe"}):
        with pytest.raises(ValidationError):
            avatar.Generation(mode="ardy", **fields)
    for bad in ([], [[0] * 164], [[float("nan")] * 165]):
        with pytest.raises(ValueError):
            avatar.validate_track("gesture", {"poses": bad, "fps": 30})


def test_avatar_rejects_incomplete_weights(monkeypatch, tmp_path):
    paths = {"face": tmp_path}
    monkeypatch.setattr(avatar, "MODELS", paths)
    manifest = tmp_path / "files.json"
    monkeypatch.setattr(avatar, "MANIFEST", manifest)
    manifest.write_text(json.dumps({"face": {"weights": 4}}))
    for name in ["run.py", avatar.PYTHON, "weights"]:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"12")
    assert not avatar.installed()["face"]
    (tmp_path / "weights").write_bytes(b"1234")
    assert avatar.installed()["face"]


def test_avatar_desktop_auth_and_combined_render(center, monkeypatch, tmp_path):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    monkeypatch.setattr(avatar, "STATE", tmp_path)
    monkeypatch.setattr(
        avatar, "installed", lambda: {"face": True, "gesture": True, "ardy": True}
    )
    calls = []

    async def invoke(kind, folder, spec, gpu):
        assert (folder / "input.wav").read_bytes()[:4] == b"RIFF"
        calls.append(kind)
        return {"ok": True}

    monkeypatch.setattr(avatar, "invoke", invoke)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            path = "/api/v1/avatar/generate"
            payload = {"mode": "both", "audio": voice()}
            assert (await client.post(path, json=payload)).status_code == 401
            client.headers["Authorization"] = "Bearer " + center.store.desktop_token()
            assert (
                await client.post(
                    path, json=payload, headers={"Origin": "https://example.org"}
                )
            ).status_code == 403
            assert (
                await client.post(path, json={"mode": "ardy", "prompt": " "})
            ).status_code == 400
            assert not calls
            assert (await client.post(path, json=payload)).status_code == 200
            assert calls == ["face", "gesture"]
            assert not center.avatar_busy and not list(tmp_path.glob("avatar-*"))

    asyncio.run(scenario())


def test_avatar_disconnect_reaps_worker_and_unlocks(center, monkeypatch):
    stopped = []

    async def render(*args):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)

    async def disconnected():
        return True

    monkeypatch.setattr(avatar, "render", render)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(control=center)),
        is_disconnected=disconnected,
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            avatar.generate(avatar.Generation(mode="ardy", prompt="stand"), request)
        )
    assert exc.value.status_code == 499 and stopped and not center.avatar_busy


def test_avatar_never_sends_text_to_external_tts(center, monkeypatch):
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(control=center))
    )
    monkeypatch.setattr(
        center.store, "resolve", lambda *a: {"provider": {"local": False}}
    )
    with pytest.raises(ValueError, match="local voice"):
        asyncio.run(speak(SpeechInput(text="Hi", local_only=True), request))
