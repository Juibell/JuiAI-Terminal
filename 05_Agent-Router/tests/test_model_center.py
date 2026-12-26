"""Exercise the model manager without real weights, credentials or user settings."""

import hashlib
import json
import sqlite3
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from model_center import downloads as dl
from model_center import profiles, server


def wait(queue, state):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if queue.status()["asr"]["state"] == state:
            return
        time.sleep(0.01)
    pytest.fail(str(queue.status()["asr"]))


DATA = b"test" * 131072


@pytest.fixture
def tiny(monkeypatch, tmp_path):
    pack = dl.LOCK["asr"]
    monkeypatch.setitem(
        pack, "files", {"sample.bin": [len(DATA), hashlib.sha256(DATA).hexdigest()]}
    )
    return tmp_path


def test_resume_after_redirect_and_reopen(tiny):
    def upstream(req):
        assert req.headers["Range"] == f"bytes=48-{len(DATA) - 1}"
        if req.url.host == "huggingface.co":
            return httpx.Response(
                302, headers={"location": "https://us.aws.cdn.hf.co/path"}
            )
        assert req.url.host == "us.aws.cdn.hf.co"
        return httpx.Response(
            206,
            headers={"content-range": f"bytes 48-{len(DATA) - 1}/{len(DATA)}"},
            content=DATA[48:],
        )

    q = dl.Downloader(tiny, tiny, httpx.MockTransport(upstream))
    dest, part = q.paths("asr", "sample.bin")
    part.parent.mkdir()
    part.write_bytes(DATA[:48])
    q.act(["asr", "asr"], "start")
    assert q.pending == ["asr"]
    q.worker.start()
    try:
        wait(q, "ready")
        assert dest.read_bytes() == DATA and not part.exists()
        resumed = dl.Downloader(tiny, tiny)
        assert resumed.status()["asr"]["state"] == "ready"
        assert not resumed.pending
    finally:
        q.shutdown()


def test_hash_mismatch_and_conflicts(tiny):
    q = dl.Downloader(
        tiny,
        tiny,
        httpx.MockTransport(lambda req: httpx.Response(200, content=b"x" * len(DATA))),
    )
    dest, _ = q.paths("asr", "sample.bin")
    q.worker.start()
    try:
        q.act(["asr"], "start")
        wait(q, "failed")
        assert q.status()["asr"]["error"] == "hash" and not dest.exists()
        dest.write_bytes(b"keep")
        with pytest.raises(dl.Problem, match="conflict"):
            q.act(["asr"], "start")
        assert dest.read_bytes() == b"keep"
    finally:
        q.shutdown()


def test_pause_while_reading(tiny):
    proceed = threading.Event()
    reading = threading.Event()

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            yield DATA[:262144]
            reading.set()
            proceed.wait(2)
            yield DATA[262144:]

    q = dl.Downloader(
        tiny, tiny, httpx.MockTransport(lambda req: httpx.Response(200, stream=Body()))
    )
    q.act(["asr", "decision"], "start")
    q.act(["decision"], "pause")
    q.worker.start()
    try:
        assert reading.wait(3)
        q.act(["asr"], "pause")
        proceed.set()
        wait(q, "paused")
        assert q.status()["asr"]["done"] == 262144 and not q.pending
        fresh = dl.Downloader(tiny, tiny)
        assert (
            fresh.status()["asr"]["state"]
            == fresh.status()["decision"]["state"]
            == "paused"
        )
    finally:
        proceed.set()
        q.shutdown()


def test_sources_and_disk(tiny, monkeypatch):
    q = dl.Downloader(tiny, tiny)
    for s in ("../extra", "/bad", "dir/../../name", "C:/etc", "a\\b", "a:b", "x./y"):
        with pytest.raises(dl.Problem):
            dl.path_in(tiny, s)
    monkeypatch.setattr(dl.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
    with pytest.raises(dl.Problem, match="disk"):
        q.act(["asr"], "start")
    assert not q.pending


def test_untrusted_cdn_and_ignored_range(tiny):
    part = tiny / "x.part"
    part.write_bytes(b"x")
    for response, reason in [
        (
            httpx.Response(302, headers={"location": "https://unrelated.example/"}),
            "redirect",
        ),
        (httpx.Response(200, content=b"ab"), "range"),
    ]:
        with (
            httpx.Client(
                transport=httpx.MockTransport(lambda req, r=response: r)
            ) as client,
            pytest.raises(dl.Problem, match=reason),
        ):
            dl.fetch(
                client,
                "https://huggingface.co/path",
                part,
                2,
                threading.Event(),
                lambda n: None,
            )
    assert part.read_bytes() == b"x"


def test_restricted_web_api(tiny):
    q = dl.Downloader(tiny, tiny)
    with TestClient(server.create(q), base_url=server.URL) as client:
        assert client.get("/api/catalog").status_code == 403
        client.headers["X-Jui-Center"] = "1"
        assert (
            client.get("/api/catalog", headers={"host": "other.example"}).status_code
            == 403
        )
        path = "/api/download/start"
        assert client.post(path, json={"keys": ["asr"]}).status_code == 403
        client.headers["X-Jui-Session"] = client.get("/api/catalog").json()["session"]
        client.headers["Origin"] = "https://other.example"
        assert client.post(path, json={"keys": ["asr"]}).status_code == 403
        client.headers["Origin"] = server.URL
        assert (
            client.post(path, json={"keys": ["asr"], "url": "anything"}).status_code
            == 422
        )
        assert client.post(path, json={"keys": ["../x"]}).status_code == 409
        assert (
            client.post("/api/download/scan", json={"keys": ["asr"]}).status_code == 200
        )
        assert not q.pending


def test_stop_requires_idle_queue(tiny):
    queue = dl.Downloader(tiny, tiny)
    app = server.create(queue)
    stopping = threading.Event()
    app.state.request_stop = stopping.set
    with TestClient(
        app, base_url=server.URL, headers={"X-Jui-Center": "1", "Origin": server.URL}
    ) as client:
        client.headers["X-Jui-Session"] = client.get("/api/catalog").json()["session"]
        queue.current = "asr"
        assert client.post("/api/stop").status_code == 409 and not stopping.is_set()
        queue.current = None
        assert client.post("/api/stop").status_code == 200 and stopping.is_set()
        assert (
            client.post("/api/download/start", json={"keys": ["asr"]}).status_code
            == 409
        )


def test_profile_switch_and_restore(tmp_path):
    db = tmp_path / "control.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE objects(kind TEXT,id TEXT,data TEXT,PRIMARY KEY(kind,id))"
        )

        def save(kind, key, **fields):
            conn.execute(
                "INSERT INTO objects VALUES(?,?,?)",
                (kind, key, json.dumps({"id": key, **fields})),
            )

        save(
            "roles",
            "global",
            bindings={"main": "bonsai", "asr": "firered"},
            agents={"hermes": "custom"},
        )
        save(
            "provider",
            "openai",
            base_url="https://api.openai.com/v1",
            protocol="openai",
            local=False,
            enabled=True,
        )
        for key in ("firered", "cohere2", "muse15"):
            save("provider", key, local=True, enabled=True)
            save(
                "model",
                key,
                provider_id=key,
                name=key,
                enabled=True,
                capabilities=["asr", "text", "vision"],
            )
    assert len(profiles.add_profiles(db)) == 3 and profiles.add_profiles(db) == []
    before = profiles.summary(db)
    profiles.switch("speech", False, db)
    profiles.switch("muse", False, db)
    changed = profiles.summary(db)
    assert (
        changed["bindings"]["asr"] == "cohere2"
        and changed["bindings"]["vision"] == "muse15"
    )
    profiles.switch("speech", True, db)
    profiles.switch("muse", True, db)
    assert profiles.summary(db) == before
    with pytest.raises(dl.Problem, match="changed"):
        profiles.switch("speech", True, db)
