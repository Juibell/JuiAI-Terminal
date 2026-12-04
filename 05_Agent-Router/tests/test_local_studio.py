import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import test_control as shared

from jui import local_studio as studio
from jui.studio_worker import frame_batches
from jui.web import app

center = shared.center
store = shared.store


@pytest.mark.parametrize("count", [0, 1, 4, 5, 6, 9, 10, 113])
def test_streaming_video_keeps_all_frames_once(count):
    frames = [bytes([i]) * 2 for i in range(count)]
    emitted = [
        frame
        for batch, skip in frame_batches(io.BytesIO(b"".join(frames)), 2, 4)
        for frame in batch[skip:]
    ]
    assert emitted == frames


@pytest.mark.parametrize(
    "fields",
    [
        {"tool": "gemma", "mode": "scrape", "text": "https://example.com"},
        {"tool": "robin", "mode": "speak", "text": "Hello", "target": "cmn"},
        {"tool": "seamless", "mode": "audio-text", "input_path": "relative.wav"},
        {"tool": "firecrawl", "mode": "scrape", "text": "file:///C:/local.txt"},
    ],
)
def test_invalid_operation(fields):
    with pytest.raises(ValueError):
        studio.validate(studio.StudioInput(**fields))


def test_desktop_job_lifecycle(center, tmp_path, monkeypatch):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    monkeypatch.setattr(studio, "inventory", lambda: [{"id": "robin", "missing": []}])

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        async def sleep():
            assert center.gpu_lock.locked()

        async def worker(*_, payload, **kwargs):
            assert center.gpu_lock.locked()
            Path(payload["out"]).write_bytes(b"fixture")
            started.set()
            await release.wait()
            return json.dumps({"text": "ok"})

        monkeypatch.setattr(studio, "run_worker", worker)
        monkeypatch.setattr(
            app.state,
            "voice",
            SimpleNamespace(wait_for_model_sleep=sleep),
            raising=False,
        )
        body = {
            "tool": "robin",
            "mode": "speak",
            "text": "Hello",
            "target": "eng",
            "output_dir": str(tmp_path),
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            url = "/api/v1/local-studio"
            assert (await client.get(url + "/status")).status_code == 401
            client.headers["Authorization"] = "Bearer " + center.store.desktop_token()
            for cancel in [True, False]:
                r = await client.post(url + "/jobs", json=body)
                assert r.status_code == 202
                job_url = url + "/jobs/" + r.json()["id"]
                await asyncio.wait_for(started.wait(), 2)
                assert (await client.get("/api/v1/shutdown/status")).status_code == 409
                assert (await client.post(url + "/jobs", json=body)).status_code == 409
                if cancel:
                    await client.post(job_url + "/cancel")
                else:
                    release.set()
                for _ in range(20):
                    job = (await client.get(job_url)).json()
                    if job["status"] in ("cancelled", "completed"):
                        break
                    await asyncio.sleep(0.01)
                assert job["status"] == ("cancelled" if cancel else "completed")
                if cancel:
                    assert not list(tmp_path.glob(".jui-studio-*"))
                    assert not list(tmp_path.glob("*.wav"))
                else:
                    assert Path(job["file"]).read_bytes() == b"fixture"
                started.clear()

    asyncio.run(scenario())
