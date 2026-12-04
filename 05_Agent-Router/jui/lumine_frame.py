"""WSL-only SASH worker for recorded images and explicitly supplied live frames."""

import base64
import io
import json
import os
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

RUNTIME = Path.home() / "lumine2-fp8-trial"
SERVER = RUNTIME / "source/server"
LIMIT = 20 * 1024 * 1024


def emit(**event):
    print(json.dumps(event, ensure_ascii=True), flush=True)


def image_data(path):
    from PIL import Image, ImageOps

    with Path(path).open("rb") as f:
        raw = f.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Image exceeds 20 MiB")
    with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as im:
        if im.width * im.height > 32_000_000 or getattr(im, "is_animated", False):
            raise ValueError("Choose a single image up to 32 megapixels")
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((1920, 1080))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=94)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def environ(model, port):
    env = dict(
        os.environ,
        MODEL_PATH=model,
        SERVER_HOST="127.0.0.1",
        PORT=str(port),
        MAX_LEN="32768",
        KV_CACHE_DTYPE="fp8",
        CUDA_HOME=str(RUNTIME / "cuda"),
        MAX_JOBS="2",
        NVCC_THREADS="1",
        TORCH_CUDA_ARCH_LIST="12.0",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    for key, folder in (
        ("TORCH_EXTENSIONS_DIR", "cache/extensions"),
        ("TRITON_CACHE_DIR", "cache/triton"),
        ("CUDA_CACHE_PATH", "cache/cuda"),
        ("XDG_CACHE_HOME", "cache"),
        ("TMPDIR", "tmp"),
    ):
        env[key] = str(RUNTIME / folder)
    env["PATH"] = (
        f"{SERVER}/.venv/bin:{RUNTIME}/cuda/bin:{RUNTIME}/hostcc/bin:" + env["PATH"]
    )
    env["LD_LIBRARY_PATH"] = f"{RUNTIME}/cuda/lib64:{RUNTIME}/cuda/lib:" + env.get(
        "LD_LIBRARY_PATH", ""
    )
    cc = RUNTIME / "hostcc/bin/x86_64-conda-linux-gnu-c++"
    if cc.is_file():
        env.update(
            CC=str(cc.with_name("x86_64-conda-linux-gnu-cc")),
            CXX=str(cc),
            NVCC_CCBIN=str(cc),
        )
    env["CPATH"] = ":".join(
        str(p)
        for p in (Path(sys.prefix) / "lib/python3.13/site-packages/nvidia").rglob(
            "include"
        )
    )
    return env


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def own_listener(pid, port):
    rows = Path("/proc/net/tcp").read_text().splitlines()[1:]
    sockets = {
        "socket:[" + r[9] + "]"
        for row in rows
        if (r := row.split())[1] == f"0100007F:{port:04X}" and r[3] == "0A"
    }
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            if os.readlink(fd) in sockets:
                return True
        except FileNotFoundError:
            continue
    return False


def predict(api, prompt, image):
    from sash.protocol.action_validation import parse_output

    start = time.monotonic()
    reply = api(
        "/v1/chat/completions",
        {
            "messages": [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": {"url": image}}],
                },
            ],
            "max_tokens": 512,
            "stream": False,
        },
        240,
    )
    content = reply["choices"][0]["message"]["content"]
    _, slices = parse_output(content)
    dx, dy, wheel = map(
        int, content.split("<|action_start|>")[1].split("<|action_sep|>")[0].split()
    )
    return {
        "dx": dx,
        "dy": dy,
        "wheel": wheel,
        "keys": [k for _, k in slices],
        "ms": round((time.monotonic() - start) * 1000),
    }


def preview(msg):
    mode = msg.get("mode", "frame-preview")
    live = mode == "game-play"
    frames = [] if live else [image_data(msg["image"])]
    if mode == "frame-compare":
        frames.append(image_data(msg["second_image"]))
    template = (SERVER / "sash/assets/default_prompt.txt").read_text(encoding="utf-8")
    template = template.replace("<thinking_mode>", "Adaptive Thinking")
    mailbox = queue.Queue(maxsize=1)
    forwarded = live and msg.get("forwarded") is True
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = 18080 if forwarded else reserved.getsockname()[1]
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def api(route, data=None, timeout=2):
        req = Request(
            f"http://127.0.0.1:{port}" + route,
            data=json.dumps(data).encode() if data is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with opener.open(req, timeout=timeout) as r:
            return json.load(r)

    emit(stage="loading")
    proc = (
        None
        if forwarded
        else subprocess.Popen(
            ["bash", "start.sh", "--log-file", "/dev/null"],
            cwd=SERVER,
            env=environ(msg["model"], port),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    )

    def disconnected():
        try:
            if live:
                while line := sys.stdin.buffer.readline(3_000_001):
                    if len(line) > 3_000_000 or not line.endswith(b"\n"):
                        break
                    mailbox.put_nowait(json.loads(line))
            else:
                os.read(0, 1)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)

    def cancelled(*_):
        raise InterruptedError("Preview cancelled")

    try:
        signal.signal(signal.SIGTERM, cancelled)
        signal.signal(signal.SIGHUP, cancelled)
        threading.Thread(target=disconnected, daemon=True).start()
        deadline = time.monotonic() + (12 if forwarded else 1800)
        while time.monotonic() < deadline:
            if proc is not None and proc.poll() is not None:
                raise RuntimeError(
                    f"SASH exited before ready (code {proc.returncode}). Check free GPU memory and the WSL runtime."
                )
            if forwarded or own_listener(proc.pid, port):
                try:
                    health = api("/health")
                except (URLError, TimeoutError):
                    time.sleep(0.5)
                    continue
                if (
                    health.get("engine") == "sash"
                    and health.get("kv_backend") == "paged_fp8"
                    and (forwarded or health.get("max_len") == 32768)
                    and health.get("reasoning") is True
                ):
                    if forwarded and health.get("busy"):
                        raise RuntimeError("Forwarded SASH server is busy")
                    break
            time.sleep(0.5)
        else:
            raise TimeoutError(
                "No ready SASH service at the WSL SSH tunnel on port 18080"
                if forwarded
                else "SASH did not become ready within 30 minutes"
            )
        emit(stage="predicting")
        if live:
            # Same prompt retains visual history. SASH resets it when the goal changes.
            slug = msg["profile"]
            if slug not in ("genshin_impact", "cyberpunk_2077", "spider_man_2"):
                raise ValueError("Unsupported game profile")
            prompts = SERVER.parent / "client/prompts"
            template = (
                (prompts / "games" / (slug + "_en.txt")).read_text(encoding="utf-8-sig")
                + "\n"
                + (prompts / "modes/reasoning.en.txt").read_text(encoding="utf-8-sig")
            )
            template = template.replace(
                "<history_rounds>", str(health["reasoning_history_rounds"])
            )
            previous = None
            while True:
                command = mailbox.get()
                if command["revision"] != previous:
                    api("/reset", {}, 10)
                    previous = command["revision"]
                emit(
                    prediction=predict(
                        api,
                        template.replace("<instruction>", command["goal"]),
                        command["image"],
                    )
                )
        instruction = msg["instruction"]
        if mode == "frame-locate":
            instruction = f"Move the cursor toward this visible target without pressing any button: {instruction}"
        if mode == "frame-keys":
            instruction = f"Suggest the next in-game interaction keys for this objective based on the visible prompts: {instruction}"
        prompt = template.replace("<instruction>", instruction)
        first = predict(api, prompt, frames[0])
        if len(frames) == 2:
            api("/reset", {}, 10)
            first["comparison"] = predict(api, prompt, frames[1])
        return first
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            emit(stage="releasing")
        except OSError:
            pass
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(20)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            except ProcessLookupError:
                proc.wait()


if __name__ == "__main__":
    try:
        venv = SERVER / ".venv"
        if Path(sys.prefix) != venv:
            if not (venv / "bin/python").is_file():
                raise RuntimeError(
                    "Missing Lumine2 FP8 runtime in WSL: ~/lumine2-fp8-trial"
                )
            os.execv(
                str(venv / "bin/python"),
                [str(venv / "bin/python"), "-I", "-u", __file__],
            )
        emit(prediction=preview(json.loads(sys.stdin.buffer.readline(65536))))
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        TypeError,
        IndexError,
        ImportError,
    ) as error:
        emit(error=str(error)[:360])
        sys.exit(1)
