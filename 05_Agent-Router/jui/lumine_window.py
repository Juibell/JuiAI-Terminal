"""Windows game-window adapter. No desktop capture, global input, or executable launch."""

import asyncio
import base64
import io
import os
from pathlib import Path

from PIL import ImageGrab

if os.name == "nt":
    import pywintypes
    import win32api
    import win32con as C
    import win32file
    import win32gui as W
    import win32process as P

GAMES = {
    "yuanshen.exe": "genshin_impact",
    "genshinimpact.exe": "genshin_impact",
    "cyberpunk2077.exe": "cyberpunk_2077",
    "spider-man2.exe": "spider_man_2",
}
VK = {
    **{k: ord(k.upper()) for k in "abcdefghijklmnopqrstuvwxyz0123456789"},
    "space": 32,
    "enter": 13,
    "esc": 27,
    "tab": 9,
    "shift": 16,
    "left": 37,
    "up": 38,
    "right": 39,
    "down": 40,
}
BUTTON = (
    {
        "lmb": (C.WM_LBUTTONDOWN, C.WM_LBUTTONUP, 1),
        "rmb": (C.WM_RBUTTONDOWN, C.WM_RBUTTONUP, 2),
        "mmb": (C.WM_MBUTTONDOWN, C.WM_MBUTTONUP, 16),
    }
    if os.name == "nt"
    else {}
)


def path_key(path):
    return os.path.normcase(os.path.normpath(str(path)))


def identify(hwnd, visible=True):
    if (visible and not W.IsWindowVisible(hwnd)) or W.GetParent(hwnd):
        return None
    pid = P.GetWindowThreadProcessId(hwnd)[1]
    proc = win32api.OpenProcess(0x1000, False, pid)
    try:
        path = Path(P.GetModuleFileNameEx(proc, 0))
        exe = path.name.lower()
        if (
            exe not in GAMES
            or len(path.drive) != 2
            or win32file.GetDriveType(path.anchor) not in (2, 3)
        ):
            return None
        path = path.resolve(strict=True)
        if path.name.lower() != exe:
            return None
        born = int(P.GetProcessTimes(proc)["CreationTime"].timestamp() * 1000000)
    finally:
        proc.Close()
    return {
        "id": f"{hwnd}:{pid}:{born}",
        "hwnd": hwnd,
        "profile": GAMES[exe],
        "title": W.GetWindowText(hwnd) or exe,
        "exe": exe,
        "path": str(path),
    }


def windows():
    items = []
    if os.name != "nt":
        return items

    def visit(hwnd, _):
        try:
            if item := identify(hwnd):
                items.append(item)
        except (pywintypes.error, OSError, ValueError):
            pass
        return True

    W.EnumWindows(visit, None)
    return items


class GameWindow:
    def __init__(self, identity, expected_path):
        self.info = next(
            (
                w
                for w in windows()
                if w["id"] == identity
                and path_key(w["path"]) == path_key(expected_path)
            ),
            None,
        )
        if not self.info:
            raise ValueError(
                "The selected supported game window is no longer available"
            )
        self.h = self.info["hwnd"]
        self.held = set()
        self.cursor = None

    def alive(self):
        try:
            current = identify(self.h, visible=False)
            return bool(
                current
                and current["id"] == self.info["id"]
                and path_key(current["path"]) == path_key(self.info["path"])
            )
        except (pywintypes.error, OSError, ValueError):
            return False

    def focused(self):
        return (
            W.GetForegroundWindow() == self.h
            and W.IsWindowVisible(self.h)
            and not W.IsIconic(self.h)
            and self.alive()
        )

    def capture(self):
        if not self.focused():
            return None
        im = ImageGrab.grab(window=self.h)
        if not self.focused():
            return None
        if min(im.size) < 32 or not im.getbbox():
            raise ValueError(
                "Game returned an empty frame; try windowed or borderless mode"
            )
        im.thumbnail((1280, 720))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=85)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(
            "ascii"
        )

    def post_key(self, key, down):
        if key in BUTTON:
            x, y = self.cursor or (0, 0)
            msg, up, mask = BUTTON[key]
            W.PostMessage(
                self.h, msg if down else up, mask if down else 0, (y << 16) | x
            )
        else:
            vk = VK[key]
            scan = win32api.MapVirtualKey(vk, 0)
            W.PostMessage(
                self.h,
                C.WM_KEYDOWN if down else C.WM_KEYUP,
                vk,
                1 | (scan << 16) | (0 if down else 0xC0000000),
            )

    def release(self):
        for key in list(self.held):
            try:
                if self.alive():
                    self.post_key(key, False)
            except pywintypes.error:
                pass
            self.held.discard(key)

    async def apply(self, pred, valid):
        groups = [[str(k).lower() for k in g] for g in pred["keys"]]
        if len(groups) != 6 or any(
            k not in VK and k not in BUTTON for g in groups for k in g
        ):
            return False
        if not valid() or not self.focused():
            return False
        _, _, w, h = W.GetClientRect(self.h)
        if not (0 < w < 32768 and 0 < h < 32768):
            return False
        if self.cursor is None:
            x, y = W.ScreenToClient(self.h, win32api.GetCursorPos())
            self.cursor = (x, y) if 0 <= x < w and 0 <= y < h else (w // 2, h // 2)
        x, y = self.cursor
        try:
            for i, g in enumerate(groups, 1):
                if not valid() or not self.focused():
                    return False
                nx = min(w - 1, max(0, x + round(pred["dx"] * i / 6)))
                ny = min(h - 1, max(0, y + round(pred["dy"] * i / 6)))
                self.cursor = (nx, ny)
                pos = (ny << 16) | nx
                if pred["dx"] or pred["dy"]:
                    W.PostMessage(
                        self.h,
                        C.WM_MOUSEMOVE,
                        sum(BUTTON[k][2] for k in self.held if k in BUTTON),
                        pos,
                    )
                if i == 1 and pred["wheel"]:
                    sx, sy = W.ClientToScreen(self.h, (nx, ny))
                    W.PostMessage(
                        self.h,
                        C.WM_MOUSEWHEEL,
                        ((max(-3, min(3, pred["wheel"])) * 120) & 65535) << 16,
                        ((sy & 65535) << 16) | (sx & 65535),
                    )
                want = set(g)
                for k in self.held - want:
                    self.post_key(k, False)
                    self.held.discard(k)
                for k in want - self.held:
                    if not valid() or not self.focused():
                        return False
                    self.post_key(k, True)
                    self.held.add(k)
                await asyncio.sleep(0.033)
            return True
        finally:
            self.release()


def stop_pressed():
    return os.name == "nt" and bool(win32api.GetAsyncKeyState(C.VK_F8) & 0x8000)
