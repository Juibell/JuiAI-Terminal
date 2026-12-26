"""Desktop-only local model jobs, sharing the controller's GPU and exit gates."""

import asyncio
import base64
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
from PIL import Image
from pydantic import BaseModel, Field

from model_center.downloads import CATALOG, manifest

from . import (
    freefall_frame,
    game_library,
    lumine_bridge,
    lumine_play,
    lumine_window,
    studio_models,
    whisper_cpu,
)
from .config import ROOT, router_python
from .control_api import control
from .control_voice_processing import (
    VoiceProcessing,
    local_path,
    processing,
    run_worker,
)
from .gpu_scheduler import BUDGET, SHARED, GpuScheduler, slot
from .language import localize_error

router = APIRouter(prefix="/api/v1/local-studio")
ASR = ROOT / "04_ASR/FireRed-Runtime/.venv/Scripts/python.exe"
MEDIA = ROOT / "02_Models/Runtimes/LocalStudio/.venv/Scripts/python.exe"
BEN3 = ROOT / "02_Models/BEN3"
BEN3_PYTHON = BEN3 / ".venv/Scripts/python.exe"
BEN3_RUNNER = BEN3 / "run_ben3.py"
RUNNER = Path(__file__).with_name("studio_worker.py")
FREEFALL = Path(os.environ.get("JUI_FREEFALL_HOME") or ROOT / "integrations/freefall")
FREEFALL_PYTHON = FREEFALL / "brain/python/python.exe"
FRAME_PYTHON = router_python()
DEFORMER = ROOT / "02_Models/Meta-DeFormer"
DEFORMER_PYTHON = DEFORMER / ".venv/Scripts/python.exe"
STEMS = (
    "drums", "bass", "vocals", "piano", "ac_guitar", "e_guitar", "wind",
    "pitched_perc", "keys", "sitar", "sfx", "strings", "instrumental",
)
GEMMA = ROOT / "02_Models/Gemma-4-12B-IT-QAT-Q4_0"
LLAMA = Path(
    shutil.which("llama-server.exe") or ROOT / "integrations/llama.cpp/llama-server.exe"
)
BONSAI = ROOT / "02_Models/Bonsai2.5-27B"
# The router chooses the executable and the matching projection, never the caller.
GUIDE_MODELS = {
    "gemma": (
        "Gemma 4 12B QAT", LLAMA, GEMMA / "gemma-4-12b-it-qat-q4_0.gguf",
        GEMMA / "mmproj-gemma-4-12b-it-qat-q4_0.gguf",
    ),
    "bonsai": (
        "Bonsai 2.5 27B PTQ1_0",
        ROOT / "02_Models/Runtimes/PrismML-llama.cpp/prism-b12232-f702476-cuda-13.3-x64/llama-server.exe",
        BONSAI / "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf",
        BONSAI / "Ternary-Bonsai-2.5-27B-mmproj-Q8_0.gguf",
    ),
}


def guide_models():
    return [
        {"id": key, "name": name}
        for key, (name, *files) in GUIDE_MODELS.items()
        if all(path.is_file() for path in files)
    ]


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
    "clone": AUDIO, "recognize": AUDIO, "web-suggestion": IMAGE,
    "turn-audio": AUDIO,
    "transcribe": AUDIO, "verbatim": AUDIO, "predict-pointer": IMAGE,
    "avatar": IMAGE, "edit-image": IMAGE,
    "preview-image": IMAGE,
    "audio-text": AUDIO,
    "audio-speech": AUDIO,
    "image-text": IMAGE,
    "image-sr": IMAGE,
    "remove-background": IMAGE,
    "video-sr": VIDEO,
    **dict.fromkeys(FRAMES, IMAGE),
}
OUTPUT = {
    "clone": ".wav",
    "compose": ".wav", "draw": ".png", "edit-image": ".png", "avatar": ".mp4",
    "audio-speech": ".wav",
    "speak": ".wav",
    "image-sr": ".png",
    "remove-background": ".png",
    "video-sr": ".mp4",
    "scrape": ".md",
}
PACK_MODES = {
    # Do not pass images to 12B's unreliable Q4 projector. The desktop sends reviewed OCR text.
    "asr": ["recognize"], "translate4": ["text","image-text"], "translate12": ["text", "ocr-text"],
    "decision": ["decide"], "rank": ["rerank"], "research": ["evidence"], "web4": ["web-suggestion"],
    "drama": ["clone"], "flash": ["image-sr"],
}
STUDIO_DIR = MEDIA.parents[2]
PACK_FILES = {
    "web4": [RUNNER.with_name("studio_web_target.py")],
    "flash": [STUDIO_DIR / "flash-deps/kandinsky_image_sr/__init__.py"],
    "decision": [RUNNER.with_name("studio_decision.py")] + [
        STUDIO_DIR / f"nvidia_decision/{name}.py"
        for name in ("modeling_nemotron_decision","decision_utils","decision_attention")],
    "drama": [STUDIO_DIR.parent / "Drama3/build/windows-cuda-release/bin/audiocpp_cli.exe"],
    **{key: [STUDIO_DIR.parent / "llama-b13562-cuda13.5/llama-server.exe"]
       for key in ("translate4", "translate12")},
}


def pack_tools():
    for key, modes in PACK_MODES.items():
        spec = CATALOG[key]
        files = [MEDIA, RUNNER.with_name("catalog_worker.py"), *PACK_FILES.get(key, ())]
        yield key, (spec.name, "02_Models/" + spec.target, modes, files)


# All commands and executable paths are application-owned, never request fields.
TOOLS = {
    **studio_models.TOOLS,
    **dict(pack_tools()),
    "deformer": (
        "Meta DeFormer-M", DEFORMER, ["separate"],
        [DEFORMER_PYTHON, "checkpoints/deformer_m.pt", ".venv/Lib/site-packages/deformer/inference.py",
         RUNNER.with_name("deformer_worker.py")],
    ),
    "lumine2": (
        "Lumine2 FP8 (SASH)",
        lumine_bridge.PACK / "models/Lumine2",
        ["game-play", *FRAMES],
        lumine_bridge.REQUIRED,
    ),
    "gemma": (
        "Gemma 4 12B QAT",
        GEMMA,
        ["text", "audio-text", "image-text"],
        [LLAMA, "gemma-4-12b-it-qat-q4_0.gguf", "mmproj-gemma-4-12b-it-qat-q4_0.gguf"],
    ),
    "freefall": (
        "Freefall",
        FREEFALL,
        ["preview-window", "preview-image"],
        [
            FREEFALL_PYTHON, FRAME_PYTHON,
            "brain/python/Lib/site-packages/freefall/brain/loop.py",
            RUNNER.with_name("freefall_worker.py"), RUNNER.with_name("freefall_frame.py"),
        ],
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
    "ben3": (
        "BEN3",
        BEN3,
        ["remove-background"],
        [
            BEN3_PYTHON,
            BEN3_RUNNER,
            "weights/ben3.pth",
            ".venv/Lib/site-packages/ben3/__init__.py",
            ".venv/Lib/site-packages/torch/__init__.py",
            ".venv/Lib/site-packages/transformers/__init__.py",
            ".venv/Lib/site-packages/PIL/__init__.py",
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
    audio_files: list[str] = Field(default_factory=list, max_length=20)
    stems: list[str] = Field(default_factory=list, max_length=len(STEMS))
    audio_format: str = "wav32"
    simulate_reply: bool = False
    text: str = Field(default="", max_length=4000)
    input_path: str = Field(default="", max_length=32767)
    second_image: str = Field(default="", max_length=32767)
    game_window: str = Field(default="", max_length=120)
    preview_window: str = Field(default="", max_length=64)
    guide_model: str = Field(default="gemma", max_length=64)
    game_voice: bool = False
    forwarded: bool = False
    consent: str = Field(default="", max_length=64)
    output_dir: str = Field(default="", max_length=32767)
    lyrics: str = Field(default="", max_length=6000)
    duration: int = Field(default=30,ge=10,le=600)
    source: str = "eng"
    target: str = "cmn"
    scale: int = 2


class TurnFrame(BaseModel):
    sequence: int = Field(ge=0, le=1875)
    pcm: str = Field(max_length=14300)


class TurnStream:
    def __init__(self):
        self.queue = asyncio.Queue(maxsize=4)
        self.sequence = 0

    def submit(self, frame):
        if frame.sequence != self.sequence or self.queue.full():
            raise HTTPException(409, "Audio stream is out of sync")
        try:
            data = base64.b64decode(frame.pcm, validate=True)
        except ValueError as exc:
            raise HTTPException(400, "Invalid audio frame") from exc
        if len(data) != (10720 if not self.sequence else 10240):
            raise HTTPException(400, "Unexpected audio frame length")
        self.queue.put_nowait(data)
        self.sequence += 1


def deformer_ffmpeg():
    # Desktop launches can inherit a shorter PATH than the developer shell.
    installed = ROOT / "integrations/ffmpeg/bin/ffmpeg.exe"
    return str(installed) if installed.is_file() else shutil.which("ffmpeg")


def missing_weights(key, base):
    for filename, size, _ in manifest(key):
        file = base / filename
        try:
            if not file.is_symlink() and file.stat().st_size == size and file.is_file():
                continue
        except OSError:
            pass
        yield filename


def pack_ready(key):
    """Check one optional worker without scanning unrelated runtimes."""
    _, directory, _, required = TOOLS[key]
    base = ROOT / directory
    return all((base / p).is_file() for p in required) and not any(missing_weights(key, base))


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
        if key in PACK_MODES:
            missing.extend(missing_weights(key, base))
        if key == "deformer" and not deformer_ffmpeg():
            missing.append("ffmpeg")
        if key in ("gemma", "seamless", "video", "asr", "drama") and not shutil.which("ffmpeg"):
            missing.append("ffmpeg")
        if key == "video" and not shutil.which("ffprobe"):
            missing.append("ffprobe")
        if key == "freefall":
            choices = guide_models()
            if not choices:
                missing.append("Gemma 4 12B or Bonsai 2.5 27B + mmproj")
        items.append(
            {
                **({"models": choices} if key == "freefall" else {}),
                "id": key,
                "name": name,
                "path": str(base),
                "modes": modes,
                "missing": missing,
                "ready": not missing,
                "budget": BUDGET.get(key,0),
                "exclusive": key not in SHARED and key != "firecrawl",
            }
        )
    return items


def validate(body):
    if body.tool not in TOOLS or body.mode not in TOOLS[body.tool][2]:
        raise ValueError("Unsupported local model operation")
    if body.tool == "deformer":
        if not body.stems or set(body.stems) - set(STEMS) or len(set(body.stems)) != len(body.stems):
            raise ValueError("Choose one or more different stems")
        if body.audio_format not in ("wav32", "wav24", "flac"):
            raise ValueError("Unsupported audio format")
        if not body.audio_files or any(len(p) > 32767 for p in body.audio_files):
            raise ValueError("Choose local audio files")
        files = [local_path(p) for p in body.audio_files]
        if len(set(files)) != len(files) or not all(p.stat().st_size for p in files):
            raise ValueError("Choose different non-empty audio files")
        body.audio_files = list(map(str, files))
        body.output_dir = str(local_path(body.output_dir, directory=True))
        return
    if body.target not in LANGS or body.source not in LANGS or body.scale not in (2, 4):
        raise ValueError("Unsupported language or scale")
    if body.mode == "speak" and body.target not in ("eng", "jpn"):
        raise ValueError("Robin supports English and Japanese")
    if body.tool in ("translate4","translate12") and body.source == body.target:
        raise ValueError("Choose different source and output languages")
    if body.mode == "ocr-text" and body.input_path:
        raise ValueError("Only recognized text is accepted for this translation")
    if body.mode in ("decide", "rerank"):
        count = sum(bool(s.strip()) for s in body.text.splitlines())
        minimum = 4 if body.mode == "decide" else 3
        if not minimum <= count <= minimum + 14:
            raise ValueError("Provide a question and 2 to 16 candidates, one per line. For decisions add the state first.")
    if body.mode == "clone" and (not body.lyrics.strip() or len(body.lyrics)>1200 or len(body.text)>350):
        raise ValueError("Provide a reference transcript and up to 350 characters of speech")
    if (
        body.mode in ("text", "speak", "scrape", *FRAMES, "game-play", "draw", "preview-window", "preview-image",
                      "edit-image", "generate", "compose", "predict-pointer", "avatar",
                      "clone", "web-suggestion", "evidence", "ocr-text")
        and not body.text.strip()
    ):
        raise ValueError("Enter text first")
    if body.tool == "freefall" and body.guide_model not in GUIDE_MODELS:
        raise ValueError("Select an installed local vision model.")
    if body.mode == "preview-window":
        if body.input_path or len(body.preview_window) != 64 or body.consent != body.preview_window:
            raise ValueError("Select a window for this preview.")
    elif body.preview_window:
        raise ValueError("Unexpected window selection.")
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
    if body.second_image and body.mode not in ("frame-compare", "avatar"):
        raise ValueError("Second screenshot is only for comparison")
    for field in (
        ("input_path", "second_image")
        if body.mode in ("frame-compare", "avatar")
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
            or p.suffix.lower() not in (
                AUDIO if field == "second_image" and body.mode == "avatar" else EXT[body.mode]
            )
        ):
            raise ValueError("Choose a supported local media file")
        setattr(body, field, str(p))
        if (body.mode in FRAMES or body.mode == "preview-image") and not 0 < p.stat().st_size <= lumine_bridge.LIMIT:
            raise ValueError("Choose an image up to 20 MiB")
    if body.mode == "frame-compare" and Path(body.input_path).samefile(
        body.second_image
    ):
        raise ValueError("Choose two different screenshots")
    if body.mode in OUTPUT:
        body.output_dir = str(local_path(body.output_dir, directory=True))


async def run_ben3(source, output):
    report = await run_worker(
        BEN3_RUNNER,
        ("image", "--input", source, "--output", output, "--device", "cuda"),
        python=BEN3_PYTHON,
        cwd=BEN3,
    )
    try:
        result = json.loads(report)
        if result["device"] != "cuda" or result["mode"] != "image":
            raise ValueError
        size = (result["width"], result["height"])
    except (ValueError, KeyError, TypeError):
        raise ValueError("BEN3 did not return valid image details") from None

    try:
        with Image.open(output, formats=["PNG"]) as image:
            if image.mode != "RGBA" or image.size != size:
                raise ValueError
            image.verify()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValueError("BEN3 did not produce a complete RGBA PNG") from None
    return {"width": size[0], "height": size[1], "device": result["device"]}


class LocalStudio(VoiceProcessing):
    approval = None
    session = None

    def __init__(self, center):
        super().__init__(center)
        self.tasks = {}
        self.turn_streams = {}

    @property
    def running(self):
        return list(self.tasks) or super().running

    def cancel(self, identity):
        job = self.jobs[identity]
        task = self.tasks.get(identity)
        if task and not task.done() and not task.cancelling():
            self.update(job, status="cancelling")
            task.cancel()
        return dict(job)

    def finish(self, job, task):
        self.tasks.pop(job["id"], None)
        self.turn_streams.pop(job["id"], None)
        super().finish(job, task)
        if self.tasks:
            self.active_id = next(reversed(self.tasks))
            self.task = self.tasks[self.active_id]

    async def close(self):
        tasks = list(self.tasks.values())
        for identity in list(self.tasks):
            self.cancel(identity)
        await asyncio.gather(*tasks, return_exceptions=True)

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
            len(self.tasks) >= 6
            or any(self.jobs[k]["tool"] == body.tool or self.jobs[k]["mode"] == "game-play" for k in self.tasks)
            or (self.running and body.mode == "game-play")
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
        if body.tool == "freefall" and body.guide_model not in {m["id"] for m in item["models"]}:
            raise ValueError("Select an installed local vision model.")
        identity = uuid.uuid4().hex
        job = {
            "id": identity,
            **({"guide_model": body.guide_model} if body.tool == "freefall" else {}),
            "tool": body.tool,
            "mode": body.mode,
            "revision": 0,
            "status": "queued",
            "result": "",
            "file": "",
            "error": "",
        }
        if len(self.jobs) >= 12:
            self.jobs.pop(next(k for k in self.jobs if k not in self.tasks))
        self.jobs[identity] = job
        self.active_id = identity
        self.task = asyncio.create_task(self.execute(job, body, voice, install))
        self.tasks[identity] = self.task
        self.task.add_done_callback(lambda task: self.finish(job, task))
        return dict(job)

    async def separate(self, job, body):
        dest = Path(body.output_dir) / f"DeFormer-{job['id'][:12]}"
        ext = ".flac" if body.audio_format == "flac" else ".wav"
        count = len(body.audio_files)
        self.update(job, progress=0, count=count, track=0)

        def progress(line):
            if line.startswith("SEPARATING "):
                state = json.loads(line.split(" ", 1)[1])
                pct = int(100 * (state["track"] - 1 + state["fraction"]) / count)
                self.update(job, progress=min(pct, 99), track=state["track"], eta=state["eta"])

        # Stage on the destination volume; publish the complete batch in one rename.
        with TemporaryDirectory(prefix=".jui-deformer-", dir=body.output_dir) as scratch:
            ready = Path(scratch) / "outputs"
            tracks, files = [], []
            for i, source in enumerate(body.audio_files, 1):
                folder = f"{i:02d}-{Path(source).stem[:48].rstrip(' .')}"
                (ready / folder).mkdir(parents=True)
                output = []
                for stem in body.stems:
                    name = Path(folder) / (stem + ext)
                    output.append(str(ready / name))
                    files.append({"source": source, "stem": stem, "path": str(dest / name)})
                tracks.append({"source": source, "output": output})
            report = json.loads(await run_worker(
                RUNNER.with_name("deformer_worker.py"), [], progress, python=DEFORMER_PYTHON,
                cwd=DEFORMER, payload={"scratch": scratch, "tracks": tracks, "ffmpeg": deformer_ffmpeg(),
                                       "format": body.audio_format, "stems": body.stems},
            ))
            peak = int(report["peak_mib"])
            for track in tracks:
                for name in track["output"]:
                    if not Path(name).is_file() or Path(name).stat().st_size < 44:
                        raise ValueError("Incomplete output from DeFormer-M")
            if dest.exists():
                raise FileExistsError(dest)
            ready.rename(dest)
            self.update(job, status="completed", progress=100, files=files,
                        folder=str(dest), peak_mib=peak)

    async def execute(self, job, body, voice, install=None):
        if body.tool == "freefall":
            # Snapshot now, never after an unbounded wait for VRAM. A hung window
            # cannot stall the controller or leave an orphan capture process.
            try:
                jpeg = await asyncio.wait_for(run_worker(
                    RUNNER.with_name("freefall_frame.py"), [], python=FRAME_PYTHON, cwd=ROOT,
                    payload={"mode": body.mode, "window": body.preview_window, "input_path": body.input_path},
                ), 12)
            except TimeoutError:
                raise ValueError("Window capture timed out. Choose a screenshot instead.") from None
        gpu = body.tool != "firecrawl" and not (
            body.mode == "game-play" and body.forwarded
        )
        ext = OUTPUT.get(body.mode)
        prepared = getattr(self.center, "specialist_runtime", None) if body.tool in ("rank", "decision") else None
        if prepared:
            prepared.prepare()
        if body.tool == "cohere2" and getattr(self.center, "asr_runtime", None) and self.center.asr_runtime.spare:
            prepared = self.center.asr_runtime
        async with slot(self.center.gpu_lock, body.tool) if gpu else nullcontext():
            if body.mode == "game-play":
                await asyncio.to_thread(game_library.verify, install)
            if gpu:
                await self.center.zonos.close()
                await voice.wait_for_model_sleep()
            self.update(job, status="running")
            if body.tool == "deformer":
                await self.separate(job, body)
                return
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
            if body.tool == "freefall":
                _, server, weights, projection = GUIDE_MODELS[body.guide_model]

                def stage(line):
                    if line in ("STUDIO_PROGRESS 20", "STUDIO_PROGRESS 65"):
                        self.update(job, progress=int(line.split()[1]))

                report = await asyncio.wait_for(run_worker(
                    RUNNER.with_name("freefall_worker.py"), [], stage, python=FREEFALL_PYTHON,
                    cwd=ROOT, payload={"weights": str(weights), "projection": str(projection),
                                       "llama": str(server), "text": body.text, "jpeg": jpeg},
                ), 320)
                result = json.loads(report)
                self.update(job, status="completed", progress=100, result=result["text"],
                            width=result["width"], height=result["height"])
                return
            if body.tool == "nanbeige":
                async with studio_models.nanbeige() as (address, token):
                    import httpx
                    async with httpx.AsyncClient(trust_env=False, timeout=240) as client:
                        result = await client.post(address+"/chat/completions",
                            headers={"Authorization":"Bearer "+token},
                            json={"model":studio_models.ALIAS,"messages":[{"role":"user","content":body.text}],
                                  "max_tokens":2048,"chat_template_kwargs":{"enable_thinking":False}})
                        result.raise_for_status()
                        text = result.json()["choices"][0]["message"]["content"]
                        self.update(job, status="completed", result=text, progress=100)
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
                if body.tool == "ben3":
                    details = await run_ben3(body.input_path, out)
                    dest = Path(body.output_dir) / f"ben3-{job['id']}.png"
                    out.rename(dest)
                    self.update(
                        job, status="completed", file=str(dest), progress=100, **details
                    )
                    return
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
                    if body.tool == "atd" and prefix == "ATD_EVENT":
                        turns = job.get("turns", [])[-63:] + [json.loads(value)]
                        self.update(job, turns=turns)
                    if (
                        prefix == "STUDIO_PROGRESS"
                        and value.isdecimal()
                        and 0 <= int(value) < 100
                        and int(value) != job.get("progress")
                    ):
                        self.update(job, progress=int(value))

                script = RUNNER
                if body.tool in PACK_MODES:
                    python = MEDIA
                    script = RUNNER.with_name("catalog_worker.py")
                if body.tool in studio_models.PYTHON:
                    python = studio_models.PYTHON[body.tool]
                    script = RUNNER.with_name("studio_extras.py")
                if body.tool == "atd":
                    script = RUNNER.with_name("atd_worker.py")

                async def read_frame():
                    if job["id"] not in self.turn_streams:
                        self.turn_streams[job["id"]] = TurnStream()
                        self.update(job, stage="ready")
                    stream = self.turn_streams[job["id"]]
                    try:
                        return await asyncio.wait_for(stream.queue.get(), 6 if stream.sequence else 60)
                    except TimeoutError:
                        return b""

                if prepared:
                    response = await prepared.run(payload, progress)
                else:
                    response = await run_worker(
                        script, [], progress, python=python, cwd=ROOT, payload=payload,
                        **({"read_frame": read_frame} if body.mode == "turn-live" else {}),
                    )
                report = json.loads(response)
                if body.tool == "atd":
                    job["atd"] = report["atd"]
                text = report["text"]
                if body.tool == "web4" and report.get("target_preview"):
                    job["target_preview"] = report["target_preview"]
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
    return {"items": inventory(), "active": s.active_id, "jobs":[s.jobs[i] for i in s.running]}


@router.get("/gpu")
async def gpu_status(request: Request):
    gate = studio(request).center.gpu_lock
    if isinstance(gate, GpuScheduler):
        return await gate.sample(display=True)
    return {"running": [], "queued": 0, "total": 0, "free": 0}


@router.get("/freefall/windows")
async def preview_windows(request: Request):
    studio(request)
    items = await asyncio.to_thread(freefall_frame.windows)
    return list(items.values())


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
    return localize_error(studio(request).jobs[identity])


@router.post("/jobs/{identity}/cancel")
async def cancel(identity: str, request: Request):
    return studio(request).cancel(identity)


@router.post("/jobs/{identity}/turn-frame")
async def turn_frame(identity: str, body: TurnFrame, request: Request):
    s = studio(request)
    stream = s.turn_streams.get(identity)
    if stream is None or s.jobs[identity]["status"] != "running":
        raise HTTPException(409, "Turn detector is not accepting audio")
    stream.submit(body)
    return {"accepted": body.sequence}
