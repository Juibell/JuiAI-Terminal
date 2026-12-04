import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import test_control as shared

from jui import local_studio as studio
from jui import lumine_bridge
from jui.web import app

center = shared.center
store = shared.store


def test_static_preview_contract(tmp_path):
    img = tmp_path / "menu.JPEG"
    img.write_bytes(b"fixture")
    body = studio.StudioInput(
        tool="lumine2", mode="frame-preview", text="Find settings", input_path=str(img)
    )
    studio.validate(body)
    for diff in [
        {"text": " "},
        {"mode": "launch"},
        {"mode": "text"},
        {"input_path": "https://example.com/f.jpg"},
    ]:
        with pytest.raises(ValueError):
            studio.validate(body.model_copy(update=diff))
    img.write_bytes(b"")
    with pytest.raises(ValueError, match="20 MiB"):
        studio.validate(body)
    assert lumine_bridge.mounted(r"D:\My Screens\日.jpg") == "/mnt/d/My Screens/日.jpg"
    for path in (r"\\server\share\f.jpg", "relative.jpg"):
        with pytest.raises(ValueError):
            lumine_bridge.mounted(path)


@pytest.mark.skipif(
    not os.getenv("JUI_TEST_LUMINE_IMAGE"),
    reason="opt-in: requires real WSL GPU and a local image",
)
def test_real_static_job_and_cancel(center, monkeypatch):
    monkeypatch.setattr(app.state, "control", center, raising=False)

    async def idle():
        assert center.gpu_lock.locked()

    monkeypatch.setattr(
        app.state, "voice", SimpleNamespace(wait_for_model_sleep=idle), raising=False
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Authorization": "Bearer " + center.store.desktop_token()},
        ) as c:
            url = "/api/v1/local-studio"
            item = next(
                i
                for i in (await c.get(url + "/status")).json()["items"]
                if i["id"] == "lumine2"
            )
            assert item["ready"], item
            body = {
                "tool": "lumine2",
                "mode": "frame-preview",
                "text": "Move the cursor toward Settings. Do not click.",
                "input_path": str(Path(os.environ["JUI_TEST_LUMINE_IMAGE"]).resolve()),
            }
            for cancel in (True, False):
                accepted = await c.post(url + "/jobs", json=body)
                assert accepted.status_code == 202, accepted.text
                endpoint = url + "/jobs/" + accepted.json()["id"]
                seen = set()
                async with asyncio.timeout(1200):
                    while True:
                        job = (await c.get(endpoint)).json()
                        stage = job.get("stage")
                        if stage not in seen:
                            print("SASH:", stage, flush=True)
                            seen.add(stage)
                        if stage == "loading" and cancel and job["status"] == "running":
                            assert (
                                await c.get("/api/v1/shutdown/status")
                            ).status_code == 409
                            assert (await c.post(endpoint + "/cancel")).is_success
                        if job["status"] in ("completed", "failed", "cancelled"):
                            break
                        await asyncio.sleep(0.25)
                assert job["status"] == ("cancelled" if cancel else "completed"), job
                if not cancel:
                    pred = job["prediction"]
                    assert (
                        len(pred["keys"]) == 6
                        and pred["ms"] > 0
                        and isinstance(pred["dx"], int)
                    )
                    assert job["file"] == "" and job["result"] == ""
                    print("Prediction:", json.dumps(pred))

    asyncio.run(run())
