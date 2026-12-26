import asyncio
import base64
from unittest.mock import AsyncMock

import httpx
import pytest
import test_control as shared
from fastapi import HTTPException

from jui import local_studio as studio
from jui.gpu_scheduler import GpuScheduler
from jui.web import app

center = shared.center
store = shared.store


def frame(seq, size):
    return studio.TurnFrame(sequence=seq, pcm=base64.b64encode(bytes(size)).decode())


def test_turn_frame_lookahead_order_and_backpressure():
    stream = studio.TurnStream()
    with pytest.raises(HTTPException):
        stream.submit(frame(0, 10240))
    stream.submit(frame(0, 10720))
    with pytest.raises(HTTPException):
        stream.submit(frame(0, 10720))
    with pytest.raises(HTTPException):
        stream.submit(studio.TurnFrame(sequence=1, pcm="not-pcm"))
    for index in range(1, 4):
        stream.submit(frame(index, 10240))
    with pytest.raises(HTTPException):
        stream.submit(frame(4, 10240))
    assert stream.sequence == 4


def test_turn_detection_is_exclusive_and_rejects_non_audio(tmp_path):
    gate = GpuScheduler()
    gate.memory = (16303, 14200)
    assert gate.exclusive("atd")
    assert gate.blocked("atd") == ""
    gate.memory = (16303, 11000)
    assert gate.blocked("atd") == "memory"
    other = tmp_path / "image.png"
    other.touch()
    with pytest.raises(ValueError):
        studio.validate(
            studio.StudioInput(tool="atd", mode="turn-audio", input_path=str(other))
        )
    with pytest.raises(ValueError):
        studio.validate(studio.StudioInput(tool="atd", mode="transcribe"))


def test_turn_stream_authentication_cancellation_and_release(center, monkeypatch):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    monkeypatch.setattr(app.state, "voice", AsyncMock(), raising=False)
    monkeypatch.setattr(studio, "inventory", lambda: [{"id": "atd", "missing": []}])

    async def scenario():
        consumed = asyncio.Event()

        async def worker(script, args, progress, *, read_frame, **kwargs):
            assert script.name == "atd_worker.py"
            assert center.gpu_lock.locked()
            assert await read_frame() == bytes(10720)
            progress('ATD_EVENT [0.32, "user_turn_taken", true]')
            consumed.set()
            await read_frame()

        monkeypatch.setattr(studio, "run_worker", worker)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            url = "/api/v1/local-studio/jobs"
            data = frame(0, 10720).model_dump()
            assert (
                await client.post(url + "/x/turn-frame", json=data)
            ).status_code == 401
            client.headers["Authorization"] = "Bearer " + center.store.desktop_token()
            response = await client.post(url, json={"tool": "atd", "mode": "turn-live"})
            job_id = response.json()["id"]
            path = f"{url}/{job_id}"
            while job_id not in center.studio.turn_streams:
                await asyncio.sleep(0.01)
            assert (
                await client.post(path + "/turn-frame", json=data)
            ).status_code == 200
            await consumed.wait()
            assert (
                await client.post(path + "/turn-frame", json=data)
            ).status_code == 409
            record = (await client.get(path)).json()
            assert record["turns"] == [[0.32, "user_turn_taken", True]]
            assert data["pcm"] not in str(record)
            await client.post(path + "/cancel")
            while center.studio.running:
                await asyncio.sleep(0.01)
            assert not center.gpu_lock.locked()
            assert not center.studio.turn_streams
            assert (
                await client.post(path + "/turn-frame", json=data)
            ).status_code == 409

    asyncio.run(asyncio.wait_for(scenario(), 5))
