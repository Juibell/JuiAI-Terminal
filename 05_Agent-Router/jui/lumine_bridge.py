"""Connect a screenshot or game session to SASH. The open stdin is its lifetime."""

import asyncio
import json
import os
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path, PureWindowsPath

from .config import ROOT, child_environment

PACK = ROOT.parent / "Lumine2-Transfer"
WORKER = Path(__file__).with_name("lumine_frame.py").resolve()
WSL = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/wsl.exe"
DISTRO = os.getenv("JUI_LUMINE_DISTRO", "Ubuntu-26.04")
REQUIRED = [
    WSL,
    WORKER,
    "config.json",
    "model.safetensors.index.json",
    "tokenizer.json",
    "processor_config.json",
    *(f"model-{i:05d}-of-00004.safetensors" for i in range(1, 5)),
]
LIMIT = 20 * 1024 * 1024


def mounted(path):
    p = PureWindowsPath(path)
    if (
        not p.is_absolute()
        or len(p.drive) != 2
        or not p.drive[0].isascii()
        or not p.drive[0].isalpha()
    ):
        raise ValueError("Choose a local drive path")
    return "/mnt/" + p.drive[0].lower() + "/" + "/".join(p.parts[1:])


async def message(proc):
    while line := await proc.stdout.readline():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if isinstance(event, dict):
            if "error" in event:
                raise ValueError(event["error"])
            return event
    raise RuntimeError(
        f"Lumine2 stopped in WSL ({DISTRO}). Check the local FP8 runtime and free VRAM."
    )


async def write(proc, msg):
    proc.stdin.write(json.dumps(msg).encode("ascii") + b"\n")
    await proc.stdin.drain()


@asynccontextmanager
async def worker(msg):
    args = [
        str(WSL),
        "--distribution",
        DISTRO,
        "--exec",
        "/usr/bin/python3",
        "-I",
        "-u",
        mounted(WORKER),
    ]
    launch = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=child_environment(),
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    )
    proc = None
    try:
        proc = await asyncio.shield(launch)
        await write(proc, dict(msg, model=mounted(PACK / "models/Lumine2")))
        yield proc
    finally:
        if proc is None:
            proc = await asyncio.shield(launch)
        # EOF tells the Linux supervisor to stop its own process group and wait
        # for GPU release. Do not terminate wsl.exe, a distribution, or another server.
        proc.stdin.close()
        await proc.communicate()


async def frame(body, stage):
    msg = {
        "mode": body.mode,
        "image": mounted(body.input_path),
        "instruction": body.text.strip(),
    }
    if body.mode == "frame-compare":
        msg["second_image"] = mounted(body.second_image)
    async with worker(msg) as proc, asyncio.timeout(2500):
        while True:
            event = await message(proc)
            if "stage" in event:
                stage(event["stage"])
            if "prediction" in event:
                return event["prediction"]
