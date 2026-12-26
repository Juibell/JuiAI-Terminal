"""Prepare one user-selected frame before the job enters the GPU queue."""

import base64
import hashlib
import io
import json
import os
import sys
from pathlib import Path

from PIL import Image, ImageGrab, ImageOps

FRAME_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError)
if os.name == "nt":
    import pywintypes
    import win32api
    import win32gui
    import win32process

    FRAME_ERRORS += (pywintypes.error,)


def _identity(hwnd):
    if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
        return None
    title = win32gui.GetWindowText(hwnd).strip()
    if not title or win32gui.GetParent(hwnd):
        return None
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    proc = win32api.OpenProcess(0x1000, False, pid)
    try:
        born = win32process.GetProcessTimes(proc)["CreationTime"].timestamp()
        name = Path(win32process.GetModuleFileNameEx(proc, 0)).name
    finally:
        proc.Close()
    if name.lower() in {"juiai.controlcenter.exe", "shellexperiencehost.exe"}:
        return None
    # A reused handle, changed title or restarted app needs a new choice.
    key = hashlib.sha256(f"{hwnd}:{pid}:{born}:{title}".encode()).hexdigest()
    return {"id": key, "name": name, "title": title[:160]}


def windows():
    found = {}
    if os.name != "nt":
        return found

    def visit(hwnd, _):
        try:
            if item := _identity(hwnd):
                found[hwnd] = item
        except (pywintypes.error, OSError, ValueError):
            pass

    win32gui.EnumWindows(visit, None)
    return found


def capture(key):
    hwnd = next((h for h, item in windows().items() if item["id"] == key), None)
    if not hwnd:
        raise ValueError("Select the window again")
    # Never fall back to a desktop crop: other windows may obscure the target.
    image = ImageGrab.grab(window=hwnd)
    if (_identity(hwnd) or {}).get("id") != key or image.getbbox() is None:
        raise ValueError("Select the window again")
    return image


def prepare(request):
    if request["mode"] == "preview-window":
        image = capture(request["window"])
    elif request["mode"] == "preview-image":
        path = Path(request["input_path"])
        if not 0 < path.stat().st_size <= 20 << 20:
            raise ValueError("Choose an image up to 20 MiB")
        image = Image.open(path, formats=["JPEG", "PNG", "WEBP"])
    else:
        raise ValueError("Unsupported local model operation")
    with image:
        if image.width * image.height > 40_000_000:
            raise ValueError("Image too large")
        image.thumbnail((1280, 1280))
        rgb = ImageOps.exif_transpose(image).convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, "JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode("ascii")


if __name__ == "__main__":
    try:
        print(prepare(json.load(sys.stdin)))
    except FRAME_ERRORS:
        raise SystemExit(
            "Frame unavailable. Reselect the window or choose a screenshot."
        ) from None
