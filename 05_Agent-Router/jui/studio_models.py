"""Local, opt-in models. Never redirect an existing role during installation."""

import asyncio
import base64
import json
import secrets
import socket
import subprocess
from contextlib import asynccontextmanager

import httpx

from .command_worker import own_windows_job
from .config import ROOT, child_environment
from .gpu_scheduler import forget_worker, track_worker

MODELS = ROOT / "02_Models"
RUNTIMES = MODELS / "Runtimes"
NAN = MODELS / "Nanbeige4.3-3B-GGUF/Nanbeige4.3-3B-Q8_0.gguf"
SERVER = RUNTIMES / "llama-b12977-cuda13.5/llama-server.exe"
COHERE = MODELS / "cohere-transcribe-2.0"
ALIAS = "Nanbeige4.3-3B-Q8_0"
COHERE_ID = "cohere-transcribe-2.0"
RUNTIME = {
    "atd": "Fish-ATD",
    "cohere2": "Cohere2",
    "ace": "ACE-Music",
    "dexter": "Dexter/server",
    "vidu": "WanGP",
    "ideogram": "Comfy-Ideogram",
}
PYTHON = {
    name: RUNTIMES / directory / ".venv/Scripts/python.exe"
    for name, directory in RUNTIME.items()
}
VROOT = RUNTIMES / "WanGP/ckpts"
ENC = "t5gemma-9b-9b-prefixlm-it"
TOOLS = {
    "nanbeige": ("Nanbeige 4.3 3B Q8_0", NAN.parent, ["generate"], [SERVER, NAN]),
    "cohere2": (
        "Cohere Transcribe 2.0 2B",
        COHERE,
        ["transcribe", "verbatim"],
        [PYTHON["cohere2"], "config.json", "tokenizer.json", "model.safetensors"],
    ),
    "atd": (
        "Fish Audio Realtime1-Mini ATD",
        MODELS / "realtime1-mini-atd",
        ["turn-audio", "turn-live"],
        [
            PYTHON["atd"], PYTHON["atd"].parents[1] / "Lib/site-packages/imageio_ffmpeg/__init__.py",
            "SHA256SUMS", "config.json", "mel_calibration.json", "tokenizer.json",
            "tokenizer_config.json", "streaming_engine.py", "decode_chain.py",
            "audio_mel.py", "audio_encoder_fish_atd.py", "modeling_fish_atd.py",
            "configuration_fish_atd.py", "model.safetensors.index.json",
            "model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors",
        ],
    ),
    "ace": (
        "ACE Music V1 Flash INT8",
        MODELS / "ACE-Music-V1-Flash",
        ["compose"],
        [
            PYTHON["ace"],
            "lm-int8/model.safetensors",
            "lm-int8/loop/weights.safetensors",
            "dit/weights.safetensors",
            "decoder/weights.safetensors",
            "lm-int8/tokenizer.json",
        ],
    ),
    "ideogram": (
        "Ideogram 4.6 Dev INT8",
        MODELS / "Ideogram-4.6-dev-Comfy",
        ["draw", "edit-image"],
        [
            PYTHON["ideogram"],
            "diffusion_models/ideogram_4.6_int8_convrot.safetensors",
            "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
            "vae/flux2-vae.safetensors",
        ],
    ),
    "dexter": (
        "Dexter-1 0.8B",
        MODELS / "Dexter-1-0.8B",
        ["predict-pointer"],
        [
            PYTHON["dexter"],
            "pretrained_model/config.json",
            "pretrained_model/model.safetensors",
            "processor/tokenizer.json",
        ],
    ),
    "vidu": (
        "Vidu S3 Avatar Mini NVFP4",
        VROOT,
        ["avatar"],
        [
            PYTHON["vidu"],
            "vidu_s3_avatar_mini_nvfp4_mixed.safetensors",
            "vidu_s3_avatar_mini_refiner_nvfp4.safetensors",
            f"{ENC}/{ENC}_w4a8.safetensors",
            f"{ENC}/config.json",
            f"{ENC}/tokenizer.json",
            "vidu_s3/vidu_s3_dac_encoder_fp32.safetensors",
            "vidu_s3/vidu_s3_lightvae_decoder_bf16.safetensors",
            "wav2vec/model.safetensors",
            "Wan2.2_VAE.safetensors",
        ],
    ),
}


def seed_profiles(store):
    for key, protocol, alias, caps in (
        ("nanbeige", "openai", ALIAS, ["text", "tools"]),
        ("cohere2", "native-asr", COHERE_ID, ["asr"]),
    ):
        name, folder, _, required = TOOLS[key]
        if not all((folder / item).is_file() for item in required):
            continue
        provider = {
            "id": key,
            "name": name,
            "enabled": True,
            "local": True,
            "protocol": protocol,
            "base_url": "http://127.0.0.1:0/v1" if key == "nanbeige" else "",
        }
        model = {
            "id": key,
            "name": name,
            "provider_id": key,
            "enabled": True,
            "model_id": alias,
            "capabilities": caps,
            "context": 16384,
            "max_tokens": 2048,
            "timeout": 240,
            "stream": key == "nanbeige",
            "temperature": 0.6,
        }
        with store.connect() as db:
            for kind, item in (("provider", provider), ("model", model)):
                db.execute(
                    "INSERT OR IGNORE INTO objects VALUES(?,?,?)",
                    (kind, key, json.dumps(item)),
                )


@asynccontextmanager
async def nanbeige():
    # A per-inference process cannot retain GPU memory when its lease ends.
    if not NAN.is_file():
        raise ValueError("Nanbeige Q8_0 is not installed")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    token = secrets.token_urlsafe(32)
    env = child_environment()
    env["LLAMA_API_KEY"] = token
    base = f"http://127.0.0.1:{port}/v1"
    log = ROOT / "12_Logs/Workbench/nanbeige.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as out:
        launch = asyncio.create_task(
            asyncio.create_subprocess_exec(
                str(SERVER),
                "-m",
                str(NAN),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--alias",
                ALIAS,
                "-ngl",
                "all",
                "-c",
                "16384",
                "-np",
                "1",
                "--jinja",
                "-fa",
                "on",
                "--no-warmup",
                "--cache-ram",
                "0",
                env=env,
                cwd=SERVER.parent,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        )
        try:
            proc = await asyncio.shield(launch)
        except asyncio.CancelledError:
            proc = await launch
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise
        job = None
        try:
            job = own_windows_job(proc.pid)
            track_worker(proc.pid)
            async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                for _ in range(240):
                    if proc.returncode is not None:
                        break
                    try:
                        resp = await client.get(
                            base + "/models",
                            headers={"Authorization": "Bearer " + token},
                        )
                        if resp.status_code == 200 and any(
                            x["id"] == ALIAS for x in resp.json()["data"]
                        ):
                            yield base, token
                            return
                    except (httpx.ConnectError, httpx.TimeoutException):
                        pass
                    await asyncio.sleep(0.25)
                raise ValueError("The Nanbeige server did not become ready")
        finally:
            forget_worker(proc.pid)
            if job:
                job.Close()
            elif proc.returncode is None:
                proc.kill()
            await proc.wait()


async def recognize(c, audio):
    from .control_local_models import wait_for_model_sleep
    from .control_voice_processing import run_worker
    from .gpu_scheduler import slot, speech_result

    async with slot(c.gpu_lock, "cohere2", realtime=True):
        await c.zonos.close()
        await wait_for_model_sleep()
        payload = {
            "tool": "cohere2",
            "mode": "transcribe",
            "model": str(COHERE),
            "wav": base64.b64encode(audio).decode("ascii"),
        }
        prepared = getattr(c, "asr_runtime", None)
        if prepared and prepared.spare:
            raw = await prepared.run(payload, None)
        else:
            raw = await run_worker(
                ROOT / "05_Agent-Router/jui/studio_extras.py",
                [],
                python=PYTHON["cohere2"],
                cwd=ROOT,
                payload=payload,
            )
        return speech_result(json.loads(raw))
