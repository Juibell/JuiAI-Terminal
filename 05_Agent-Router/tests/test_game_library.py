import asyncio
import os
import struct

import httpx
import pytest
import test_control as shared

from jui import game_library as library
from jui import local_studio, lumine_window
from jui.web import app

center = shared.center
store = shared.store


def executable(path):
    # Only enough header bytes for enrollment; never launch a fixture.
    data = bytearray(192)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 96)
    data[96:100] = b"PE\0\0"
    struct.pack_into("<HHH", data, 116, 64, 2, 0x20B)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_identity_replacement_and_missing(tmp_path):
    path = executable(tmp_path / "GenshinImpact.exe")
    entry = library.inspect(path)
    assert library.status(entry) == "adapted"
    library.verify(entry)
    st = path.stat()
    with path.open("r+b") as fp:
        fp.seek(-1, 2)
        fp.write(b"X")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(ValueError, match="changed"):
        library.verify(entry)
    with path.open("ab") as f:
        f.write(b"updated")
    assert library.status(entry) == "changed"
    path.unlink()
    assert library.status(entry) == "missing"
    (tmp_path / "fake.exe").write_bytes(b"not really an executable")
    with pytest.raises(ValueError):
        library.inspect(tmp_path / "fake.exe")


def test_desktop_library_permissions_and_matching(center, tmp_path, monkeypatch):
    monkeypatch.setattr(app.state, "control", center, raising=False)
    monkeypatch.setattr(app.state, "voice", None, raising=False)
    known = executable(tmp_path / "trusted" / "GenshinImpact.exe")
    other = executable(tmp_path / "other" / known.name)
    unknown = executable(tmp_path / "othergame.exe")
    windows = [{"id": "one", "path": str(known)}, {"id": "two", "path": str(other)}]
    monkeypatch.setattr(lumine_window, "windows", lambda: windows)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            url = "/api/v1/local-studio/game"
            assert (
                await client.post(url + "/library", json={"path": str(known)})
            ).status_code == 401
            client.headers["Authorization"] = "Bearer " + center.store.desktop_token()
            assert not (await client.get(url + "/windows")).json()["items"]

            async def register(path):
                r = await client.post(url + "/library", json={"path": str(path)})
                r.raise_for_status()
                return r.json()["id"]

            key = await register(known)
            assert await register(known) == key
            await register(unknown)
            catalog = (await client.get(url + "/windows")).json()
            assert [w["id"] for w in catalog["items"]] == ["one"]
            assert [w["id"] for w in catalog["candidates"]] == ["two"]
            assert sorted(e["status"] for e in catalog["library"]) == [
                "adapted",
                "unverified",
            ]
            body = {
                "tool": "lumine2",
                "mode": "game-play",
                "game_window": "one",
                "text": "wait",
            }
            grant = (await client.post(url + "/arm", json=body)).json()["consent"]
            with pytest.raises(ValueError):
                center.studio.game_install("two")
            center.studio.active_id = "busy"
            assert (await client.delete(url + "/library/" + key)).status_code == 409
            center.studio.active_id = None
            assert (
                await client.delete(url + "/library/" + key)
            ).is_success and known.is_file()
            assert not (await client.get(url + "/windows")).json()["items"]
            await register(known)
            assert (
                await client.post(
                    "/api/v1/local-studio/jobs", json={**body, "consent": grant}
                )
            ).status_code == 403
            with known.open("ab") as out:
                out.write(b"updated")
            assert not (await client.get(url + "/windows")).json()["items"]
            await register(known)
            assert len((await client.get(url + "/windows")).json()["items"]) == 1
            grant = (await client.post(url + "/arm", json=body)).json()["consent"]
            # Swap bytes but preserve size/mtime after consent. No model or window is opened.
            stamp = known.stat()
            with known.open("r+b") as fp:
                fp.seek(-1, 2)
                fp.write(b"!")
            os.utime(known, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            monkeypatch.setattr(
                local_studio, "inventory", lambda: [{"id": "lumine2", "missing": []}]
            )
            result = await client.post(
                "/api/v1/local-studio/jobs", json={**body, "consent": grant}
            )
            assert result.status_code == 202
            await asyncio.gather(center.studio.task, return_exceptions=True)
            job = center.studio.jobs[result.json()["id"]]
            assert job["status"] == "failed" and "executable changed" in job["error"]

    asyncio.run(scenario())
