import asyncio

import httpx
import test_control as shared

from jui import system_captions as caps
from jui.web import app

center = shared.center
store = shared.store


def test_private_caption_session(center, tmp_path, monkeypatch):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    model = tmp_path / "02_Models/SeamlessM4T-v2-Large/config.json"
    model.parent.mkdir(parents=True)
    model.touch()
    for name in ("PYTHON", "WORKER"):
        monkeypatch.setattr(caps, name, model)
    monkeypatch.setattr(caps, "ROOT", tmp_path)

    async def worker(self):
        self.publish(phase="listening", device="loopback", caption={"text": "volatile"})
        await asyncio.Event().wait()

    monkeypatch.setattr(caps.Session, "run_worker", worker)

    async def scenario():
        path = "/api/v1/system-captions"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            assert (await client.post(path, json={})).status_code == 401
            client.headers.update({"Authorization": "Bearer " + center.store.desktop_token(), "X-Jui-Request": "1"})
            assert (await client.post(path, json={"target": "nope"})).status_code == 422
            async with center.gpu_lock:
                assert (await client.post(path, json={})).status_code == 409
            res = await client.post(path, json={})
            assert res.status_code == 200
            session = path + "/" + res.json()["id"]
            assert (await client.get(session + "?after=0")).json()["caption"]["text"] == "volatile"
            assert (await client.get("/api/v1/shutdown/status")).status_code == 409
            assert (await client.post(path, json={})).status_code == 409
            assert center.caption_session.options.denoise
            assert (await client.patch(session, json={"live": False, "source": None, "denoise": False})).is_success
            assert center.caption_session.options == caps.Options(live=False, source=None, denoise=False)
            assert (await client.delete(session)).is_success
            assert not center.gpu_lock.locked()
            assert (await client.get(session)).json()["caption"] is None
            monkeypatch.setattr(caps, "LEASE_SECONDS", 0.08)
            assert (await client.post(path, json={})).is_success
            assert (await client.delete(session)).status_code == 404
            await asyncio.wait_for(center.caption_session.task, 2)
            assert center.caption_session.state["phase"] == "stopped"
            assert center.caption_session.state["caption"] is None
            assert not center.gpu_lock.locked()

    asyncio.run(scenario())
