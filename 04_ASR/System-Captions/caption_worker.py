"""Offline playback worker; newline-delimited control and caption messages only."""

import json
import sys
import threading

SOURCES = {
    "eng": "English",
    "cmn": "简体中文",
    "jpn": "日本語",
    "kor": "한국어",
    "fra": "Français",
    "deu": "Deutsch",
    "spa": "Español",
}


def worker(target):
    from caption_engine import run

    stop = threading.Event()
    source = None
    live = False
    denoise = False

    # Parent crash or session exit closes the pipe; never leave capture unattended.
    def parent_lifeline():
        nonlocal source, live, denoise
        import ctypes
        import msvcrt
        import os
        from ctypes import wintypes

        fd = sys.stdin.fileno()
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(fd))
        peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
        peek.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
        ]
        peek.restype = wintypes.BOOL
        pending = b""
        try:
            while not stop.is_set():
                available = wintypes.DWORD()
                if not peek(handle, None, 0, None, ctypes.byref(available), None):
                    break
                if not available.value:
                    stop.wait(0.05)
                    continue
                chunk = os.read(fd, min(available.value, 4096))
                if not chunk:
                    break
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    settings = json.loads(line)
                    live = settings.get("live") is True
                    denoise = settings.get("denoise") is True
                    value = settings["source"]
                    if value is None or value in SOURCES:
                        source = value
        finally:
            stop.set()

    threading.Thread(target=parent_lifeline, daemon=True).start()

    def send(kind, data):
        print(json.dumps(dict(kind=kind, **data), ensure_ascii=True), flush=True)

    try:
        run(
            target,
            stop,
            send,
            lambda: source,
            lambda: live,
            denoise_enabled=lambda: denoise,
        )
    except Exception as exc:  # noqa: BLE001 - report worker failures to the window.
        send("error", {"message": str(exc)[:500]})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(worker(sys.argv[1]))
