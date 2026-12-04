"""Desktop-only local model jobs, sharing the controller's GPU and exit gates."""

import asyncio
import json
import os
import shutil
import time
import uuid
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import game_library, lumine_bridge, lumine_play, lumine_window, whisper_cpu
from .config import ROOT
from .control_api import control
from .control_voice_processing import (
    VoiceProcessing,
    local_path,
    processing,
    run_worker,
)

router = APIRouter(prefix="/api/v1/local-studio")
ASR = ROOT / "04_ASR/FireRed-Runtime/.venv/Scripts/python.exe"
MEDIA = ROOT / "02_Models/Runtimes/LocalStudio/.venv/Scripts/python.exe"
RUNNER = Path(__file__).with_name("studio_worker.py")
LLAMA = Path(
    shutil.which("llama-server.exe") or "C:/Tools/AI/llama.cpp/llama-server.exe"
)
LANGS = {
    "cmn": "Simplified Chinese",
    "eng": "English",
    "jpn": "Japanese",
    "kor": "Korean",
    "fra": "French",
    "deu": "German",
    "spa": "Spanish",
}
AUDIO = [".wav", ".flac", ".mp3", ".m4a", ".ogg"]
IMAGE = [".png", ".jpg", ".jpeg", ".webp"]
VIDEO = [".mp4", ".mov", ".mkv", ".webm"]
FRAMES = ("frame-preview", "frame-locate", "frame-keys", "frame-compare")
EXT = {
    "audio-text": AUDIO,
    "audio-speech": AUDIO,
    "image-text": IMAGE,
    "image-sr": IMAGE,
    "video-sr": VIDEO,
    **dict.fromkeys(FRAMES, IMAGE),
}
OUTPUT = {
    "audio-speech": ".wav",
    "speak": ".wav",
    "image-sr": ".png",
    "video-sr": ".mp4",
    "scrape": ".md",
}
# All commands and executable paths are application-owned, never request fields.
TOOLS = {
    "lumine2": (
        "Lumine2 FP8 (SASH)",
        lumine_bridge.PACK / "models/Lumine2",
        ["game-play", *FRAMES],
        lumine_bridge.REQUIRED,
    ),
    "gemma": (
        "Gemma 4 12B QAT",
        "02_Models/Gemma-4-12B-IT-QAT-Q4_0",
        ["text", "audio-text", "image-text"],
        [LLAMA, "gemma-4-12b-it-qat-q4_0.gguf", "mmproj-gemma-4-12b-it-qat-q4_0.gguf"],
    ),
    "seamless": (
        "SeamlessM4T v2 Large",
        "02_Models/SeamlessM4T-v2-Large",
        ["text", "audio-text", "audio-speech"],
        [
            ASR,
            "model-00001-of-00002.safetensors",
            "model-00002-of-00002.safetensors",
            "sentencepiece.bpe.model",
            ROOT
            / "02_Models/Runtimes/LocalStudio/seamless-deps/google/protobuf/__init__.py",
        ],
    ),
    "image": (
        "Kandinsky ImageSR 2.0",
        "02_Models/Kandinsky-ImageSR-2.0",
        ["image-sr"],
        [
            MEDIA,
            "transformer/diffusion_pytorch_model.safetensors",
            "vae/diffusion_pytorch_model.safetensors",
            MEDIA.parents[1] / "Lib/site-packages/kandinsky_image_sr/__init__.py",
        ],
    ),
    "video": (
        "Kandinsky VideoSR 2.0",
        "02_Models/Kandinsky-VideoSR-2.0",
        ["video-sr"],
        [
            MEDIA,
            "transformer/diffusion_pytorch_model.safetensors",
            "vae/diffusion_pytorch_model.safetensors",
            "latent_upscaler/diffusion_pytorch_model.safetensors",
            MEDIA.parents[1] / "Lib/site-packages/diffusers/__init__.py",
        ],
    ),
    "robin": (
        "Robin",
        "03_TTS/Robin",
        ["speak"],
        [
            MEDIA,
            "robin_v1.safetensors",
            "robin_vae.safetensors",
            "speech_tokenizer_v3_25hz.onnx",
            "package/robin/pipeline.py",
        ],
    ),
    "firecrawl": (
        "Firecrawl Local",
        "06_MCP-Tools/Firecrawl-Local",
        ["scrape"],
        ["bin/firecrawl-local.exe"],
    ),
}


class StudioInput(BaseModel):
    tool: str
    mode: str
    text: str = Field(default="", max_length=4000)
    input_path: str = Field(default="", max_length=32767)
    second_image: str = Field(default="", max_length=32767)
    game_window: str = Field(default="", max_length=120)
    game_voice: bool = False
    forwarded: bool = False
    consent: str = Field(default="", max_length=64)
    output_dir: str = Field(default="", max_length=32767)
    source: str = "eng"
    target: str = "cmn"
    scale: int = 2


def inventory():
    items = []
    for key, (name, directory, modes, required) in TOOLS.items():
        base = ROOT / directory
        paths = [base / p for p in required]
        if key in ("robin", "video", "image"):
            site = MEDIA.parents[1] / "Lib/site-packages"
            paths.extend(
                site / pkg / "__init__.py"
                for pkg in {
                    "robin": ["torch", "tokenizers", "s3tokenizer"],
                    "video": ["torch", "imageio", "PIL"],
                    "image": ["torch", "diffusers", "PIL"],
                }[key]
            )
        missing = [
            str(p.relative_to(ROOT) if p.is_relative_to(ROOT) else p)
            for p in paths
            if not p.is_file()
        ]
        if key in ("gemma", "seamless", "video") and not shutil.which("ffmpeg"):
            missing.append("ffmpeg")
        if key == "video" and not shutil.which("ffprobe"):
            missing.append("ffprobe")
        items.append(
            {
                "id": key,
                "name": name,
                "path": str(base),
                "modes": modes,
                "missing": missing,
                "ready": not missing,
            }
        )
    return items


def validate(body):
    if body.tool not in TOOLS or body.mode not in TOOLS[body.tool][2]:
        raise ValueError("Unsupported local model operation")
    if body.target not in LANGS or body.source not in LANGS or body.scale not in (2, 4):
        raise ValueError("Unsupported language or scale")
    if body.mode == "speak" and body.target not in ("eng", "jpn"):
        raise ValueError("Robin supports English and Japanese")
    if (
        body.mode in ("text", "speak", "scrape", *FRAMES, "game-play")
        and not body.text.strip()
    ):
        raise ValueError("Enter text first")
    if body.mode == "scrape":
        u = urlsplit(body.text.strip())
        if (
            u.scheme not in ("https", "http")
            or not u.hostname
            or u.username
            or u.password
        ):
            raise ValueError("Enter one HTTP or HTTPS URL without credentials")
    if body.mode == "game-play":
        if body.input_path or body.second_image:
            raise ValueError("Choose an open game window, not a file")
        if body.game_voice and not (
            whisper_cpu.EXECUTABLE.is_file() and whisper_cpu.WEIGHTS.is_file()
        ):
            raise ValueError("Local CPU speech recognition is not installed")
    if body.second_image and body.mode != "frame-compare":
        raise ValueError("Second screenshot is only for comparison")
    for field in (
        ("input_path", "second_image")
        if body.mode == "frame-compare"
        else ("input_path",)
        if body.mode in EXT
        else ()
    ):
        p = Path(getattr(body, field))
        if not p.is_absolute() or p.drive.startswith("\\\\"):
            raise ValueError("Choose a local media file")
        try:
            p = p.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ValueError("The selected media file is unavailable") from None
        if (
            not p.is_file()
            or p.drive.startswith("\\\\")
            or p.suffix.lower() not in EXT[body.mode]
        ):
            raise ValueError("Choose a supported local media file")
        setattr(body, field, str(p))
        if body.mode in FRAMES and not 0 < p.stat().st_size <= lumine_bridge.LIMIT:
            raise ValueError("Choose an image up to 20 MiB")
    if body.mode == "frame-compare" and Path(body.input_path).samefile(
        body.second_image
    ):
        raise ValueError("Choose two different screenshots")
    if body.mode in OUTPUT:
        body.output_dir = str(local_path(body.output_dir, directory=True))


class LocalStudio(VoiceProcessing):
    approval = None
    session = None

    @staticmethod
    def signature(body, install):
        return (
            body.game_window,
            body.text.strip(),
            body.game_voice,
            body.forwarded,
            install["id"],
            install["sha256"],
        )

    def game_catalog(self):
        return game_library.catalog(
            self.center.store.list(game_library.KIND), lumine_window.windows()
        )

    def game_install(self, identity):
        catalog = self.game_catalog()
        match = next((w for w in catalog["items"] if w["id"] == identity), None)
        if match is None:
            raise ValueError(
                "Select an open game from a registered, supported installation"
            )
        return self.center.store.get(game_library.KIND, match["install_id"])

    def allow_library_change(self):
        if self.running:
            raise HTTPException(409, "Wait for the active local runner job to finish")

    def arm(self, body):
        if body.tool != "lumine2" or body.mode != "game-play" or self.running:
            raise HTTPException(409, "No game session can be armed now")
        validate(body)
        install = self.game_install(body.game_window)
        token = uuid.uuid4().hex
        self.approval = (token, self.signature(body, install), time.monotonic() + 30)
        return {"consent": token}

    def update(self, job, **changes):
        job.update(changes, revision=job["revision"] + 1)

    def submit(self, body, voice):
        if (
            self.running
            or self.center.maintenance
            or self.center.shutdown_handle
            or self.center.uncertain
        ):
            raise HTTPException(409, "Wait for the active job or maintenance to finish")
        validate(body)
        install = None
        if body.mode == "game-play":
            approval, self.approval = self.approval, None
            install = self.game_install(body.game_window)
            if (
                not approval
                or not body.consent
                or approval[0] != body.consent
                or approval[1] != self.signature(body, install)
                or time.monotonic() > approval[2]
            ):
                raise HTTPException(
                    403, "Confirm this game, goal and input settings before starting"
                )
        item = next(i for i in inventory() if i["id"] == body.tool)
        if item["missing"]:
            raise HTTPException(503, "Missing: " + ", ".join(item["missing"]))
        identity = uuid.uuid4().hex
        job = {
            "id": identity,
            "tool": body.tool,
            "mode": body.mode,
            "revision": 0,
            "status": "queued",
            "result": "",
            "file": "",
            "error": "",
        }
        if len(self.jobs) >= 12:
            self.jobs.pop(next(iter(self.jobs)))
        self.jobs[identity] = job
        self.active_id = identity
        self.task = asyncio.create_task(self.execute(job, body, voice, install))
        self.task.add_done_callback(lambda task: self.finish(job, task))
        return dict(job)

    async def execute(self, job, body, voice, install=None):
        gpu = body.tool != "firecrawl" and not (
            body.mode == "game-play" and body.forwarded
        )
        ext = OUTPUT.get(body.mode)
        async with self.center.gpu_lock if gpu else nullcontext():
            if body.mode == "game-play":
                await asyncio.to_thread(game_library.verify, install)
            if gpu:
                await self.center.zonos.close()
                await voice.wait_for_model_sleep()
            self.update(job, status="running")
            if body.mode == "game-play":
                if not body.forwarded:
                    await asyncio.to_thread(lumine_play.check_local_headroom)
                self.session = lumine_play.Session(
                    body.text, lambda **changes: self.update(job, **changes)
                )
                try:
                    reason = await self.session.run(body, install["path"])
                    self.update(job, status="completed", result=reason, progress=100)
                finally:
                    self.session = None
                return
            if body.tool == "lumine2":
                prediction = await lumine_bridge.frame(
                    body, lambda stage: self.update(job, stage=stage)
                )
                self.update(
                    job, status="completed", prediction=prediction, progress=100
                )
                return
            with TemporaryDirectory(
                prefix=".jui-studio-", dir=body.output_dir if ext else None
            ) as temp:
                out = Path(temp) / ("output" + (ext or ".txt"))
                payload = dict(
                    body.model_dump(),
                    model=str(ROOT / TOOLS[body.tool][1]),
                    out=str(out),
                    llama=str(LLAMA),
                    language=LANGS[body.target],
                )
                python = (
                    MEDIA
                    if body.tool in ("image", "video", "robin")
                    else ASR
                    if body.tool == "seamless"
                    else os.sys.executable
                )

                def progress(line):
                    prefix, _, value = line.partition(" ")
                    if (
                        prefix == "STUDIO_PROGRESS"
                        and value.isdecimal()
                        and 0 <= int(value) < 100
                        and int(value) != job.get("progress")
                    ):
                        self.update(job, progress=int(value))

                response = await run_worker(
                    RUNNER, [], progress, python=python, cwd=ROOT, payload=payload
                )
                text = json.loads(response)["text"]
                path = ""
                if ext:
                    if not out.is_file() or not out.stat().st_size:
                        raise ValueError("The model produced an empty output file")
                    dest = Path(body.output_dir) / f"{body.tool}-{job['id']}{ext}"
                    out.rename(dest)
                    path = str(dest)
                self.update(
                    job, status="completed", result=text, file=path, progress=100
                )


def studio(request):
    processing(request)  # same desktop-only authorization as the audio studio
    return control(request).studio


@router.get("/status")
async def status(request: Request):
    s = studio(request)
    return {"items": inventory(), "active": s.active_id}


@router.get("/game/windows")
async def game_windows(request: Request):
    s = studio(request)
    catalog = await asyncio.to_thread(s.game_catalog)
    return {
        **catalog,
        "voice_ready": whisper_cpu.EXECUTABLE.is_file()
        and whisper_cpu.WEIGHTS.is_file(),
    }


class GameFile(BaseModel):
    path: str = Field(min_length=1, max_length=32767)


@router.post("/game/library")
async def register_game(body: GameFile, request: Request):
    s = studio(request)
    s.allow_library_change()
    entry = await asyncio.to_thread(game_library.inspect, body.path)
    s.allow_library_change()
    s.center.store.put(game_library.KIND, entry)
    s.approval = None
    return {"id": entry["id"]}


@router.delete("/game/library/{identity}")
async def forget_game(identity: str, request: Request):
    s = studio(request)
    s.allow_library_change()
    s.center.store.remove(game_library.KIND, identity)
    s.approval = None
    return {"ok": True}


@router.post("/game/arm")
async def game_arm(body: StudioInput, request: Request):
    return studio(request).arm(body)


class GoalInput(BaseModel):
    goal: str = Field(min_length=1, max_length=4000)


@router.post("/jobs/{identity}/goal")
async def change_goal(identity: str, body: GoalInput, request: Request):
    s = studio(request)
    if not body.goal.strip():
        raise ValueError("Enter a goal")
    if (
        identity != s.active_id
        or not s.session
        or s.jobs[identity]["status"] != "running"
    ):
        raise HTTPException(409, "Game session is not active")
    s.session.redirect(body.goal)
    return {"ok": True}


@router.post("/jobs", status_code=202)
async def submit(body: StudioInput, request: Request):
    return studio(request).submit(body, request.app.state.voice)


@router.get("/jobs/{identity}")
async def read(identity: str, request: Request):
    return studio(request).jobs[identity]


@router.post("/jobs/{identity}/cancel")
async def cancel(identity: str, request: Request):
    return studio(request).cancel(identity)
