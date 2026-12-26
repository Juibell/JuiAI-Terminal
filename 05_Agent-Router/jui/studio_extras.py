"""Isolated offline workers. The controller owns this process and all children."""

import base64
import io
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

RUNTIMES = Path(__file__).resolve().parents[2] / "02_Models/Runtimes"


def progress(n):
    print("STUDIO_PROGRESS", n, flush=True)


def load_cohere(folder):
    import torch
    from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

    processor = AutoProcessor.from_pretrained(folder, local_files_only=True)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(
        folder, local_files_only=True, dtype=torch.bfloat16
    ).eval()
    return processor, model


def transcribe(req, folder, prepared=None, metrics=None):
    import numpy as np
    import torch

    if "wav" in req:
        import soundfile as sf

        data, rate = sf.read(io.BytesIO(base64.b64decode(req["wav"])), dtype="float32")
        if rate != 16000 or data.ndim != 1:
            raise ValueError("Expected mono 16 kHz audio")
    else:
        data = np.frombuffer(
            subprocess.check_output(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-i",
                    req["input_path"],
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-t",
                    "1801",
                    "-f",
                    "f32le",
                    "pipe:1",
                ],
                timeout=150,
            ),
            dtype="<f4",
        )
    if not 0 < len(data) <= 1800 * 16000:
        raise ValueError("Choose an audio clip up to 30 minutes")
    start = time.monotonic()
    processor, model = prepared or load_cohere(folder)
    model = model.to("cuda")
    if metrics is not None:
        metrics["load_ms"] = round((time.monotonic() - start) * 1000)
    progress(28)
    mode = "verbatim" if req["mode"] == "verbatim" else "clean"
    parts = []
    with torch.inference_mode():
        for offset in range(0, len(data), 16000 * 30):
            segment = data[offset : offset + 16000 * 30].copy()
            inputs = processor.apply_transcription_request(
                segment, language=None, transcript_mode=mode
            ).to(model.device, dtype=model.dtype)
            output = model.generate(**inputs)
            parts.append(
                processor.decode(
                    output,
                    skip_special_tokens=True,
                    audio_chunk_index=inputs["audio_chunk_index"],
                )[0].strip()
            )
            progress(28 + int(70 * (offset + len(segment)) / len(data)))
    return "\n".join(parts)


def predict(req, folder):
    from dexter_model.episode import VISION_TEMPORAL_PATCH_FRAMES, PixelSize
    from dexter_server.runner import Fire, ModelRunner, require_model_dir
    from PIL import Image

    buf = io.BytesIO()
    with Image.open(req["input_path"]) as source:
        frame = source.convert("RGB")
        frame.thumbnail((1600, 1000))
        frame.save(buf, format="JPEG", quality=92)
    runner = ModelRunner.load(
        require_model_dir(folder), "cuda:0", (PixelSize(*frame.size),)
    )
    cfg = runner.checkpoint
    progress(65)
    n = VISION_TEMPORAL_PATCH_FRAMES
    state = [0.0] * cfg.action_dim
    state[:2] = [0.5, 0.5]
    try:
        pred = runner.run(
            Fire(
                [buf.getvalue()] * n,
                [state] * cfg.n_history_cursor_states,
                [i * cfg.input_frame_stride_ms / 1000 for i in range(n)],
                0.0,
                req["text"],
            )
        )
        return json.dumps(
            {
                "pointer_xy": pred.pointer_xy,
                "task_status": pred.task_status,
                "actions": pred.actions[:4].tolist(),
                "executed": False,
            },
            default=float,
            allow_nan=False,
            indent=2,
        )
    finally:
        runner.executor.shutdown(wait=True)


def compose(req, folder):
    dest = Path(req["out"])
    work = RUNTIMES / "ACE-Music"
    # Only model code receives these inputs; no shell command interpretation.
    from importlib.util import find_spec

    backend = "vllm" if find_spec("vllm") else "nanovllm"
    args = [
        sys.executable,
        "-m",
        "acemusic.generate",
        "--models",
        str(folder),
        "--target",
        str(folder / "lm-int8"),
        "--backend",
        "pytorch",
        "--lm-backend",
        backend,
        "--bits",
        "8",
        "--staged",
        "--out",
        str(dest.parent),
        "--quiet",
        "--duration",
        str(req["duration"]),
        "--caption=" + req["text"],
        "--lyrics=" + req.get("lyrics", ""),
    ]
    subprocess.run(args, cwd=work, check=True)
    shutil.move(next(dest.parent.rglob("music.wav")), dest)
    return ""


def draw(req, folder):
    import numpy as np
    import torch
    from PIL import Image, ImageOps

    work = RUNTIMES / "Comfy-Ideogram"
    os.chdir(work)
    sys.path.insert(0, str(work))
    import comfy.options

    comfy.options.enable_args_parsing()
    sys.argv = [
        "main.py",
        "--reserve-vram",
        "1.5",
        "--disable-all-custom-nodes",
        "--disable-dynamic-vram",
        "--lowvram",
    ]
    import folder_paths
    import nodes
    from comfy_extras.nodes_custom_sampler import (
        BasicGuider,
        KSamplerSelect,
        RandomNoise,
        SamplerCustomAdvanced,
    )
    from comfy_extras.nodes_edit_model import ReferenceMultiLatent
    from comfy_extras.nodes_flux import EmptyFlux2LatentImage
    from comfy_extras.nodes_ideogram4 import Ideogram4Scheduler

    for name in ("diffusion_models", "text_encoders", "vae"):
        folder_paths.add_model_folder_path(name, str(folder / name), is_default=True)
    with torch.inference_mode():
        clip = nodes.CLIPLoader().load_clip(
            "qwen3vl_8b_int8_convrot.safetensors", "ideogram4"
        )[0]
        cond = nodes.CLIPTextEncode().encode(clip, req["text"])[0]
        del clip
        progress(25)
        vae = nodes.VAELoader().load_vae("flux2-vae.safetensors")[0]
        width = height = 1024
        if req["mode"] == "edit-image":
            with Image.open(req["input_path"]) as im:
                image = ImageOps.exif_transpose(im).convert("RGB")
                image.thumbnail((1024, 1024))
                width, height = (max(32, round(n / 32) * 32) for n in image.size)
                array = (
                    np.asarray(image.resize((width, height)), dtype=np.float32) / 255
                )
            ref = ReferenceMultiLatent.execute(
                cond,
                {"resolution": "keep resolution"},
                vae=vae,
                images={"image0": torch.from_numpy(array)[None]},
            )
            cond, latent = ref[0], ref[2]
        else:
            latent = EmptyFlux2LatentImage.execute(width, height, 1)[0]
        unet = nodes.UNETLoader().load_unet(
            "ideogram_4.6_int8_convrot.safetensors", "default"
        )[0]
        progress(46)
        sample = SamplerCustomAdvanced.execute(
            RandomNoise.execute(secrets.randbits(50))[0],
            BasicGuider.execute(unet, cond)[0],
            KSamplerSelect.execute("euler")[0],
            Ideogram4Scheduler.execute(12, width, height, 1.25, 2.25, 0.25)[0],
            latent,
        )[0]
        progress(91)
        result = vae.decode(sample["samples"])[0].cpu().numpy()
        Image.fromarray((result * 255).clip(0, 255).astype(np.uint8)).save(req["out"])
    return ""


def avatar(req, folder):
    dest = Path(req["out"])
    params = {
        "model_type": "vidu_s3_avatar_mini_nvfp4",
        "config": "w4a8",
        "image_mode": 0,
        "image_prompt_type": "S",
        "image_start": req["input_path"],
        "audio_prompt_type": "A",
        "audio_guide": req["second_image"],
        "video_prompt_type": "",
        "prompt": req["text"],
        "resolution": "480x832",
        "video_length": 121,
        "num_inference_steps": 3,
        "guidance_scale": 1,
        "seed": -1,
        "prompt_enhancer": "",
        "multi_prompts_gen_type": "FG",
        "custom_settings": {"live_audio": "off", "kv_cache": "int8"},
        "settings_version": 2.84,
    }
    job = dest.parent / "request.json"
    job.write_text(json.dumps(params), encoding="utf8")
    subprocess.run(
        [
            sys.executable,
            "wgp.py",
            "--process",
            str(job),
            "--profile",
            "5",
            "--attention",
            "sdpa",
            "--output-dir",
            str(dest.parent),
        ],
        cwd=folder.parent,
        check=True,
    )
    result = next(dest.parent.rglob("*.mp4"))
    if result != dest:
        shutil.move(result, dest)
    return ""


if __name__ == "__main__":
    prepared = None
    if sys.argv[1:] == ["--prepare-cpu"]:
        folder = RUNTIMES.parent / "cohere-transcribe-2.0"
        prepared = load_cohere(folder)
        import torch

        if torch.cuda.is_initialized() or prepared[1].device.type != "cpu":
            raise RuntimeError("Speech preparation must remain on CPU")
        print("STUDIO_CPU_READY", flush=True)
    req = json.load(sys.stdin)
    progress(5)
    runner = {
        "cohere2": transcribe,
        "ace": compose,
        "dexter": predict,
        "ideogram": draw,
        "vidu": avatar,
    }[req["tool"]]
    metrics = {}
    if prepared:
        if req["tool"] != "cohere2" or Path(req["model"]) != folder:
            raise ValueError("Invalid prepared recognition request")
        text = transcribe(req, folder, prepared, metrics)
    elif req["tool"] == "cohere2":
        text = transcribe(req, Path(req["model"]), metrics=metrics)
    else:
        text = runner(req, Path(req["model"]))
    print(json.dumps({"text": text, **metrics}, ensure_ascii=True), flush=True)
