import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import test_control as shared
from PIL import Image

from jui import local_studio as studio
from jui.studio_worker import frame_batches
from jui.web import app

center = shared.center
store = shared.store


@pytest.mark.parametrize("key", studio.PACK_MODES)
def test_catalog_local_job(center, monkeypatch, tmp_path, key):
    mode = studio.PACK_MODES[key][0]
    assert key in studio.BUDGET and key not in studio.SHARED
    media = tmp_path / ("fixture.png" if key in ("flash", "web4") else "fixture.wav")
    media.write_bytes(b"fixture")
    monkeypatch.setattr(studio, "inventory", lambda: [{"id": key, "missing": []}])

    async def worker(script, args, notify, *, payload, python, cwd):
        assert center.gpu_lock.locked() and python == studio.MEDIA
        assert script.name == "catalog_worker.py"
        assert Path(payload["model"]).name == studio.CATALOG[key].target
        notify("STUDIO_PROGRESS 50")
        if mode in studio.OUTPUT:
            Path(payload["out"]).write_bytes(b"output")
        return '{"text":"result"}'

    async def scenario():
        monkeypatch.setattr(studio, "run_worker", worker)
        voice = SimpleNamespace(wait_for_model_sleep=lambda: asyncio.sleep(0))
        body = studio.StudioInput(tool=key, mode=mode, text="state\nquestion\na\nb",
                                  lyrics="reference", input_path=str(media), output_dir=str(tmp_path))
        s = center.studio
        identity = s.submit(body, voice)["id"]
        await s.task
        assert s.jobs[identity]["result"] == "result"
        assert not center.gpu_lock.locked()
        if mode in studio.OUTPUT:
            assert Path(s.jobs[identity]["file"]).read_bytes() == b"output"

    asyncio.run(scenario())


@pytest.mark.parametrize("key,mode,text", [
    ("decision","decide","state\nquestion\nonly"), ("rank","rerank","q\none"),
    ("web4","preview-window","task"), ("translate12","image-text",""),
    ("translate4","text","same language"), ("drama","clone","missing transcript"),
])
def test_catalog_rejects_invalid_tasks(key, mode, text):
    with pytest.raises(ValueError):
        studio.validate(studio.StudioInput(tool=key, mode=mode, text=text, target="eng"))


def test_reviewed_ocr_uses_text_only():
    body = studio.StudioInput(tool="translate12", mode="ocr-text", text="Good morning")
    studio.validate(body)
    for patch in ({"text": ""}, {"input_path": "unexpected.png"}, {"mode": "image-text"}):
        with pytest.raises(ValueError):
            studio.validate(body.model_copy(update=patch))


@pytest.mark.parametrize("outcome", ["completed", "cancelled", "failed"])
def test_separation_batch(center, monkeypatch, tmp_path, outcome):
    dest = tmp_path / "export"
    dest.mkdir()
    sources = [tmp_path / name / "song.wav" for name in ("a", "b")]
    for path in sources:
        path.parent.mkdir()
        path.write_bytes(b"fixture")
    fields = {
        "tool": "deformer", "mode": "separate", "audio_files": list(map(str, sources)),
        "output_dir": str(dest), "stems": ["vocals", "instrumental"], "audio_format": "flac",
    }
    for invalid in ({"stems": []}, {"stems": ["../vocals"]}, {"stems": ["bass", "bass"]},
                    {"audio_files": [str(dest)]}, {"audio_format": "exe"}, {"audio_files": []}):
        with pytest.raises(ValueError):
            studio.validate(studio.StudioInput(**(fields | invalid)))
    assert "deformer" in studio.BUDGET and "deformer" not in studio.SHARED
    monkeypatch.setattr(studio, "inventory", lambda: [{"id": "deformer", "missing": []}])

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def worker(script, args, notify, *, payload, python, cwd):
            assert center.gpu_lock.locked() and python == studio.DEFORMER_PYTHON
            assert cwd == studio.DEFORMER and script.name == "deformer_worker.py"
            notify('SEPARATING {"track": 1, "fraction": 0.5, "eta": 3}')
            for track in payload["tracks"]:
                for path in track["output"]:
                    if outcome != "failed" or "instrumental" not in path:
                        Path(path).write_bytes(b"fixture" * 20)
            started.set()
            await release.wait()
            return '{"peak_mib": 6764}'

        monkeypatch.setattr(studio, "run_worker", worker)
        voice = SimpleNamespace(wait_for_model_sleep=lambda: asyncio.sleep(0))
        s = center.studio
        job_id = s.submit(studio.StudioInput(**fields), voice)["id"]
        task = s.task
        await asyncio.wait_for(started.wait(), 3)
        job = s.jobs[job_id]
        assert job["progress"] == 25 and job["eta"] == 3
        assert not list(dest.glob("DeFormer-*"))
        if outcome == "cancelled":
            s.cancel(job_id)
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert job["status"] == outcome and not center.gpu_lock.locked()
        assert not list(dest.glob(".jui-deformer-*"))
        if outcome == "completed":
            files = {Path(f["path"]) for f in job["files"]}
            assert len(files) == 4 and files == set(dest.rglob("*.flac"))
        else:
            assert not list(dest.iterdir())
        assert all(p.read_bytes() == b"fixture" for p in sources)

    asyncio.run(scenario())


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
        {"tool": "ben3", "mode": "remove-background", "input_path": "relative.png"},
        {"tool": "firecrawl", "mode": "scrape", "text": "file:///C:/local.txt"},
        {"tool": "freefall", "mode": "background", "text": "Click"},
        {"tool": "freefall", "mode": "preview-window", "text": "No window"},
        {"tool": "freefall", "mode": "preview-window", "text": "No consent", "preview_window": "b" * 64},
        {"tool": "freefall", "mode": "preview-image", "text": "Empty"},
        {"tool": "freefall", "mode": "preview-window", "text": "No cloud", "preview_window": "c" * 64, "consent": "c" * 64, "guide_model": "https://api.openai.com/v1"},
    ],
)
def test_invalid_operation(fields):
    with pytest.raises(ValueError):
        studio.validate(studio.StudioInput(**fields))


def test_freefall_refuses_stale_window(monkeypatch):
    frame = studio.freefall_frame
    monkeypatch.setattr(frame, "windows", lambda: {77: {"id": "other"}})
    monkeypatch.setattr(frame.ImageGrab, "grab", lambda **kw: pytest.fail("Unexpected desktop capture"))
    with pytest.raises(ValueError):
        frame.capture("stale")


@pytest.mark.parametrize("choice", ["bonsai", "gemma"])
def test_freefall_window_snapshot_before_gpu_wait(center, monkeypatch, choice):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    url = "/api/v1/local-studio"
    monkeypatch.setattr(studio.freefall_frame, "windows", lambda: {77: {"id": "c" * 64}})
    monkeypatch.setattr(studio, "inventory", lambda: [{"id": "freefall", "missing": [], "models": [{"id": choice}]}])
    assert "freefall" in studio.BUDGET and "freefall" not in studio.SHARED
    calls = []

    async def worker(script, args, *rest, payload, python, **kw):
        calls.append(script.name)
        if script.name == "freefall_frame.py":
            assert not center.gpu_lock.locked()
            assert python == studio.FRAME_PYTHON
            assert payload["window"] == "c" * 64
            return "frame"
        assert center.gpu_lock.locked() and python == studio.FREEFALL_PYTHON
        assert set(payload) == {"weights", "projection", "llama", "text", "jpeg"}
        _, server, weights, projection = studio.GUIDE_MODELS[choice]
        assert payload["jpeg"] == "frame" and payload["llama"] == str(server)
        assert payload["weights"] == str(weights) and payload["projection"] == str(projection)
        return json.dumps({"text": "Use Save", "width": 810, "height": 500})

    async def wait():
        assert center.gpu_lock.locked()

    monkeypatch.setattr(studio, "run_worker", worker)
    monkeypatch.setattr(app.state, "voice", SimpleNamespace(wait_for_model_sleep=wait), raising=False)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            assert (await client.get(url + "/freefall/windows")).status_code == 401
            client.headers["Authorization"] = "Bearer " + center.store.desktop_token()
            selected = (await client.get(url + "/freefall/windows")).json()[0]["id"]
            body = {"tool": "freefall", "mode": "preview-window", "text": "How do I save?",
                    "preview_window": selected, "consent": selected, "guide_model": choice}
            response = await client.post(url + "/jobs", json=body)
            assert response.status_code == 202
            if pending := center.studio.task:
                await asyncio.wait_for(pending, 2)
            return (await client.get(url + "/jobs/" + response.json()["id"])).json()

    job = asyncio.run(scenario())
    assert calls == ["freefall_frame.py", "freefall_worker.py"]
    assert job["status"] == "completed" and job["result"] == "Use Save"
    assert job["guide_model"] == choice
    assert "jpeg" not in job and "preview_window" not in job and not job["file"]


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


@pytest.mark.parametrize("outcome", ["completed", "invalid", "failed", "cancelled"])
def test_ben3_native_job(center, tmp_path, monkeypatch, outcome):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    monkeypatch.setattr(studio, "inventory", lambda: [{"id": "ben3", "missing": []}])
    source = tmp_path / "portrait with spaces.jpg"
    Image.new("RGB", (3, 2)).save(source)
    destination = tmp_path / "output"
    destination.mkdir()

    async def scenario():
        started = asyncio.Event()

        async def wait_for_model_sleep():
            assert center.gpu_lock.locked()

        async def worker(script, args, *, python, cwd):
            assert center.gpu_lock.locked()
            assert (script, python, cwd) == (
                studio.BEN3_RUNNER,
                studio.BEN3_PYTHON,
                studio.BEN3,
            )
            assert args[:4] == ("image", "--input", str(source), "--output")
            assert args[5:] == ("--device", "cuda")
            out = args[4]
            assert out.parent.parent == destination
            Image.new("RGB" if outcome == "invalid" else "RGBA", (3, 2)).save(out)
            started.set()
            if outcome == "cancelled":
                await asyncio.Event().wait()
            if outcome == "failed":
                raise ValueError("CUDA ran out of memory")
            return json.dumps(
                {"mode": "image", "device": "cuda", "width": 3, "height": 2}
            )

        monkeypatch.setattr(studio, "run_worker", worker)
        monkeypatch.setattr(
            app.state,
            "voice",
            SimpleNamespace(wait_for_model_sleep=wait_for_model_sleep),
            raising=False,
        )
        body = {
            "tool": "ben3",
            "mode": "remove-background",
            "input_path": str(source),
            "output_dir": str(destination),
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            url = "/api/v1/local-studio"
            assert (await client.post(url + "/jobs", json=body)).status_code == 401
            client.headers["Authorization"] = "Bearer " + center.store.desktop_token()
            response = await client.post(url + "/jobs", json=body)
            assert response.status_code == 202
            job_url = url + "/jobs/" + response.json()["id"]
            await asyncio.wait_for(started.wait(), 2)
            if outcome == "cancelled":
                assert (await client.get("/api/v1/shutdown/status")).status_code == 409
                assert (await client.post(job_url + "/cancel")).status_code == 200
            for _ in range(50):
                job = (await client.get(job_url)).json()
                if job["status"] in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.01)
            if outcome == "completed":
                assert job["status"] == outcome
                assert (job["width"], job["height"], job["device"]) == (3, 2, "cuda")
                png = Path(job["file"])
                with Image.open(png) as result:
                    assert (result.format, result.mode, result.size) == (
                        "PNG",
                        "RGBA",
                        (3, 2),
                    )
                assert list(destination.iterdir()) == [png]
            else:
                assert job["status"] == ("failed" if outcome == "invalid" else outcome)
                assert not job["file"]
                assert not list(destination.iterdir())
                if outcome == "invalid":
                    assert "RGBA PNG" in job["error"]
                if outcome == "failed":
                    assert "CUDA ran out of memory" in job["error"]

    asyncio.run(scenario())
