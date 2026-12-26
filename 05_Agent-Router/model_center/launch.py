"""Run in the project's isolated Python, or open the existing manager."""

import argparse
import asyncio
import ctypes
import logging
import sys
import threading
import time
import webbrowser

import httpx
import uvicorn
from filelock import FileLock, Timeout

from .catalog import PORT, ROOT, STATE
from .server import IDENTITY, URL, create


def alive():
    try:
        return (
            httpx.get(URL + "/health", timeout=1, trust_env=False).json()["name"]
            == IDENTITY
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return False


def launch():
    parser = argparse.ArgumentParser()
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    log = ROOT / "12_Logs/Workbench"
    log.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(exist_ok=True)
    logging.basicConfig(
        filename=log / "model-center.log",
        encoding="utf-8",
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s: %(message)s",
    )
    lock = FileLock(STATE / "model-center.lock", timeout=0)
    try:
        lock.acquire()
    except Timeout:
        for _ in range(20):
            if alive():
                if not args.headless:
                    webbrowser.open(URL)
                return
            time.sleep(0.25)
        raise RuntimeError("The model center did not respond")
    try:
        app = create()
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=PORT,
                log_config=None,
                access_log=False,
                proxy_headers=False,
                timeout_graceful_shutdown=5,
            )
        )
        app.state.request_stop = lambda: setattr(server, "should_exit", True)
        if not args.headless:

            def open_window():
                while not server.started and not server.should_exit:
                    time.sleep(0.1)
                if server.started:
                    webbrowser.open(URL)

            threading.Thread(target=open_window, daemon=True).start()
        # No async subprocesses here. Avoid Windows Proactor socket shutdown errors on browser disconnect.
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    finally:
        lock.release()


if __name__ == "__main__":
    try:
        launch()
    except (Exception, SystemExit):
        logging.getLogger(__name__).exception("Model center startup failed")
        if "--headless" not in sys.argv:
            ctypes.windll.user32.MessageBoxW(
                None,
                f"Cannot start {URL}\n12_Logs\\Workbench\\model-center.log",
                "JuiAI Model Center",
                16,
            )
        raise
