import asyncio
import base64
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_control as shared
from fastapi import HTTPException

from jui import (
    local_studio as studio,
)
from jui import (
    lumine_bridge,
    lumine_window,
)
from jui import (
    lumine_play as play,
)

center = shared.center
store = shared.store


@pytest.mark.parametrize(
    ("s", "expected"),
    [
        ("随便去探索地图", None),
        ("游戏指令，探索地图", ("goal", "探索地图")),
        ("游戏指令，停止。", ("stop", "停止。")),
        ("Game command, find the map.", ("goal", "find the map.")),
        ("My game command, stop", None),
        ("Game commander, go", None),
        ("游戏指令，", None),
    ],
)
def test_spoken_commands(s, expected):
    assert play.voice_command(s) == expected


def test_approval_bound_to_target_goal_and_mic(center, monkeypatch):
    def install(w):
        if w not in ("one", "two"):
            raise ValueError("Unregistered")
        return {"id": w, "sha256": "test"}

    monkeypatch.setattr(center.studio, "game_install", install)
    b = studio.StudioInput(
        tool="lumine2", mode="game-play", game_window="one", text="Find map"
    )
    for changed in ({"game_window": "two"}, {"text": "Wait"}, {"forwarded": True}):
        token = center.studio.arm(b)["consent"]
        with pytest.raises(HTTPException) as error:
            center.studio.submit(
                b.model_copy(update=dict(changed, consent=token)), None
            )
        assert error.value.status_code == 403
        with pytest.raises(HTTPException):
            center.studio.submit(b.model_copy(update={"consent": token}), None)
    token = center.studio.arm(b)["consent"]
    center.studio.approval = (token, center.studio.signature(b, install("one")), 0)
    with pytest.raises(HTTPException):
        center.studio.submit(b.model_copy(update={"consent": token}), None)
    with pytest.raises(ValueError):
        center.studio.arm(b.model_copy(update={"game_window": "browser"}))


def test_two_screenshots_checked(tmp_path):
    a = tmp_path / "a.jpg"
    a.write_bytes(b"image")
    b = tmp_path / "b.webp"
    b.write_bytes(b"image")
    body = studio.StudioInput(
        tool="lumine2",
        mode="frame-compare",
        text="Settings",
        input_path=str(a),
        second_image=str(b),
    )
    studio.validate(body)
    for changes in (
        {"second_image": str(a)},
        {"second_image": ""},
        {"mode": "frame-keys"},
        {"input_path": "game.exe"},
    ):
        with pytest.raises(ValueError):
            studio.validate(body.model_copy(update=changes))


@pytest.mark.skipif(os.name != "nt", reason="Win32 enumeration")
def test_windows_catalog_read_only():
    assert all(w["exe"] in lumine_window.GAMES for w in lumine_window.windows())


def test_headroom_check(monkeypatch):
    monkeypatch.setattr(play.shutil, "which", lambda _: "nvidia-smi")

    def free(mib):
        monkeypatch.setattr(
            play.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=mib)
        )

    free("5000")
    with pytest.raises(ValueError, match="SSH tunnel"):
        play.check_local_headroom()
    free("15500")
    play.check_local_headroom()


@pytest.mark.skipif(os.name != "nt", reason="Win32 window message adapter")
def test_window_bound_input_and_release_on_focus_loss(monkeypatch):
    w = object.__new__(lumine_window.GameWindow)
    w.h = 177
    w.held = set()
    w.cursor = (10, 10)
    monkeypatch.setattr(w, "alive", lambda: True)
    monkeypatch.setattr(w, "focused", lambda: True)
    messages = []
    monkeypatch.setattr(
        lumine_window.W, "PostMessage", lambda *args: messages.append(args)
    )
    monkeypatch.setattr(lumine_window.W, "GetClientRect", lambda h: (0, 0, 1024, 768))
    pred = {"keys": [["w"]] * 6, "dx": 0, "dy": 0, "wheel": 0}
    assert not asyncio.run(w.apply(dict(pred, keys=[["alt"]] * 6), lambda: True))
    assert not messages
    assert not asyncio.run(w.apply(pred, lambda: not messages))
    assert [m[:3] for m in messages] == [
        (177, lumine_window.C.WM_KEYDOWN, 87),
        (177, lumine_window.C.WM_KEYUP, 87),
    ]
    assert not w.held


def test_loop_rejects_old_goal_focus_loss_and_stops(monkeypatch):
    async def test():
        inbox = asyncio.Queue()
        requests = []
        delivered = []
        stop = False
        focus = True
        clean = False
        session = play.Session("first", lambda **k: None)

        class Window:
            def __init__(self, _, expected):
                assert expected == "fixture"
                self.info = {"profile": "genshin_impact"}

            def alive(self):
                return True

            def focused(self):
                return focus

            def capture(self):
                return "synthetic"

            def release(self):
                pass

            async def apply(self, pred, valid):
                nonlocal stop
                assert valid() and self.focused()
                delivered.append(pred)
                stop = True
                return True

        @asynccontextmanager
        async def host(_):
            nonlocal clean
            await inbox.put({"stage": "predicting"})
            try:
                yield None
            finally:
                clean = True

        async def write(_, msg):
            nonlocal focus
            requests.append(msg)
            if len(requests) == 1:
                session.redirect("second")
            if len(requests) == 2:
                focus = False
                await asyncio.sleep(0.13)
                focus = True
            await inbox.put({"prediction": {"request": len(requests)}})

        async def receive(_):
            return await inbox.get()

        monkeypatch.setattr(play, "GameWindow", Window)
        monkeypatch.setattr(play, "stop_pressed", lambda: stop)
        monkeypatch.setattr(lumine_bridge, "worker", host)
        monkeypatch.setattr(lumine_bridge, "write", write)
        monkeypatch.setattr(lumine_bridge, "message", receive)
        reason = await asyncio.wait_for(
            session.run(
                SimpleNamespace(game_window="mock", game_voice=False, forwarded=False),
                "fixture",
            ),
            4,
        )
        assert reason == "F8" and clean
        assert delivered == [{"request": 3}]
        assert [x["goal"] for x in requests[:3]] == ["first", "second", "second"]

    asyncio.run(test())


@pytest.mark.skipif(
    not os.getenv("JUI_TEST_LUMINE_IMAGE"),
    reason="opt-in: real local SASH, no game or mic",
)
def test_real_game_transport_on_recorded_frame():
    async def test():
        data = (
            "data:image/jpeg;base64,"
            + base64.b64encode(
                Path(os.environ["JUI_TEST_LUMINE_IMAGE"]).read_bytes()
            ).decode()
        )
        async with (
            lumine_bridge.worker(
                {"mode": "game-play", "profile": "genshin_impact", "forwarded": False}
            ) as p,
            asyncio.timeout(900),
        ):
            while (await lumine_bridge.message(p)).get("stage") != "predicting":
                pass
            for rev, goal in enumerate(
                ("Move toward Settings without clicking.", "Stay idle."), 1
            ):
                await lumine_bridge.write(
                    p, {"image": data, "goal": goal, "revision": rev}
                )
                pred = (await lumine_bridge.message(p))["prediction"]
                assert len(pred["keys"]) == 6
                print("Static-frame game protocol", rev, pred, flush=True)

    asyncio.run(test())
