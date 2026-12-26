"""Bounded, desktop-authenticated local motion generation for the 3D stage."""

import asyncio
import base64
import binascii
import io
import json
import math
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .config import ROOT, STATE
from .control_api import control
from .control_voice_processing import run_worker
from .gpu_scheduler import slot

router = APIRouter(prefix="/api/v1/avatar")
MODELS = {
    "ardy": ROOT / "02_Models/ARDY-Mini",
    "face": ROOT / "02_Models/LAM-Audio2Expression",
    "gesture": ROOT / "02_Models/StreamTalk",
}
PYTHON = ".venv/Scripts/python.exe"
MANIFEST = Path(__file__).with_name("avatar_files.json")
LIMIT = 40


class Generation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["ardy", "face", "gesture", "both"]
    prompt: str | None = Field(None, max_length=280)
    seconds: int = Field(4, ge=2, le=10)
    seed: int = Field(42, ge=0, le=2147483647)
    audio: str | None = Field(None, max_length=1_720_000)


def installed():
    files = json.loads(MANIFEST.read_text(encoding="utf-8"))
    result = {}
    for key, folder in MODELS.items():
        required = files.get(key, {})
        try:
            result[key] = (
                bool(required)
                and all(
                    (folder / file).is_file() and (folder / file).stat().st_size > 0
                    for file in [PYTHON, "run.py"]
                )
                and all(
                    (folder / file).stat().st_size == expected
                    for file, expected in required.items()
                )
            )
        except OSError:
            result[key] = False
    return result


def decode_audio(encoded):
    try:
        raw = base64.b64decode(encoded or "", validate=True)
        with wave.open(io.BytesIO(raw), "rb") as source:
            frames = source.getnframes()
            if (
                source.getnchannels(),
                source.getsampwidth(),
                source.getframerate(),
            ) != (1, 2, 16000) or not 16000 <= frames <= 16000 * LIMIT:
                raise ValueError
            pcm = source.readframes(frames)
            if len(pcm) != frames * 2:
                raise ValueError
        return pcm
    except (wave.Error, EOFError, ValueError, binascii.Error):
        raise ValueError("Choose 1 to 40 seconds of audio.") from None


def validate_track(kind, data):
    def numbers(value, count):
        return (
            isinstance(value, list)
            and len(value) == count
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in value)
        )

    def check(condition):
        if not condition:
            raise ValueError(f"Invalid {kind} motion data")

    check(
        isinstance(data, dict)
        and isinstance(data.get("fps"), (int, float))
        and 1 <= data["fps"] <= 120
    )
    if kind != "gesture":
        names = data.get("names")
        check(
            isinstance(names, list)
            and 1 <= len(names) <= 200
            and all(isinstance(n, str) and n for n in names)
            and len(set(names)) == len(names)
        )
    key = {"ardy": "positions", "face": "frames", "gesture": "poses"}[kind]
    frames = data.get(key)
    check(isinstance(frames, list) and 1 <= len(frames) <= (LIMIT + 5) * data["fps"])
    if kind == "ardy":
        check(
            len(names) == 27
            and {
                "Hips",
                "Spine3",
                "LeftFoot",
                "RightFoot",
                "LeftToeBase",
                "RightToeBase",
            }
            <= set(names)
        )
        check(
            all(
                len(row) == len(names) and all(numbers(p, 3) for p in row)
                for row in frames
            )
        )
        rotations = data.get("rotations")
        check(
            isinstance(rotations, list)
            and len(rotations) == len(frames)
            and all(
                len(row) == len(names) and all(numbers(q, 4) for q in row)
                for row in rotations
            )
        )
    else:
        if kind == "face":
            check("jawOpen" in names and len(names) == 52)
        check(
            all(
                numbers(row, 165 if kind == "gesture" else len(names)) for row in frames
            )
        )
    return data


async def invoke(kind, folder, spec, gpu):
    root = MODELS[kind]
    target = folder / (kind + ".json")
    args = ["--output", target]
    if kind == "ardy":
        # One argument with '=' also handles user text beginning with a dash.
        args.extend(
            [
                "--prompt=" + spec.prompt.strip(),
                "--seconds",
                spec.seconds,
                "--seed",
                spec.seed,
            ]
        )
    else:
        args.extend(["--audio", folder / "input.wav"])

    async def run():
        await run_worker(root / "run.py", args, python=root / PYTHON, cwd=root)

    if kind == "gesture":
        async with slot(gpu, "streamtalk"):
            await run()
    else:
        await run()
    if not target.is_file() or target.stat().st_size > 32_000_000:
        raise ValueError("The motion worker did not return a usable track.")
    return await asyncio.to_thread(
        lambda: validate_track(kind, json.loads(target.read_text(encoding="utf-8")))
    )


async def render(spec, center):
    keys = ["face", "gesture"] if spec.mode == "both" else [spec.mode]
    ready = installed()
    for key in keys:
        if not ready[key]:
            raise HTTPException(503, f"{MODELS[key].name} is incomplete.")
    if spec.mode == "ardy":
        if (
            spec.audio
            or not spec.prompt
            or not spec.prompt.strip()
            or "\0" in spec.prompt
        ):
            raise ValueError("Enter a motion prompt.")
    elif spec.prompt:
        raise ValueError("Use an audio clip for speech animation.")
    STATE.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="avatar-", dir=STATE) as temp:
        path = Path(temp)
        if spec.mode != "ardy":
            pcm = decode_audio(spec.audio)
            with wave.open(str(path / "input.wav"), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(pcm)
        # Run sequentially so large speech models do not share peak memory.
        return {key: await invoke(key, path, spec, center.gpu_lock) for key in keys}


@router.get("/status")
async def status(request: Request):
    control(request)
    return installed()


@router.post("/generate")
async def generate(spec: Generation, request: Request):
    center = control(request)
    if getattr(center, "avatar_busy", False) or center.maintenance:
        raise HTTPException(409, "Wait for the current task to finish.")
    center.avatar_busy = True
    job = asyncio.create_task(render(spec, center))
    try:
        # Client cancellation also reaps the worker job and its temporary files.
        async with asyncio.timeout(300):
            while not job.done():
                await asyncio.wait([job], timeout=0.25)
                if await request.is_disconnected():
                    raise HTTPException(499, "Stage closed.")
            return await job
    except TimeoutError:
        raise HTTPException(504, "Motion generation timed out.") from None
    except OSError:
        raise HTTPException(503, "Cannot access local avatar files.") from None
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        center.avatar_busy = False
