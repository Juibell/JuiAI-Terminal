"""One request per owned process. No model remains resident after a job."""

import base64
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import wave
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[2]
FF = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe"]


def pcm(p, limit):
    raw = subprocess.check_output(
        [
            *FF,
            "-i",
            p,
            "-vn",
            "-t",
            str(limit + 0.1),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-f",
            "s16le",
            "pipe:1",
        ],
        timeout=90,
    )
    if not raw or len(raw) > limit * 32000:
        raise ValueError(f"Choose audio between 0 and {limit} seconds")
    return raw


def gemma(b):
    content = [
        {
            "type": "text",
            "text": f"Translate the supplied input into {b['language']}. Return only the translation.",
        }
    ]
    if b["mode"] == "text":
        content[0]["text"] += "\n" + b["text"]
    elif b["mode"] == "image-text":
        path = Path(b["input_path"])
        if path.stat().st_size > 12 << 20:
            raise ValueError("Choose an image smaller than 12 MiB")
        mime = (
            "jpeg"
            if path.suffix.lower() in (".jpg", ".jpeg")
            else path.suffix.lower()[1:]
        )
        data = base64.b64encode(path.read_bytes()).decode()
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/{mime};base64,{data}"},
            }
        )
    else:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as f:
            f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            f.writeframes(pcm(b["input_path"], 30))
        content.append(
            {
                "type": "input_audio",
                "input_audio": {
                    "format": "wav",
                    "data": base64.b64encode(buf.getvalue()).decode(),
                },
            }
        )
    model = Path(b["model"])
    with vision_server(b["llama"], next(model.glob("gemma*.gguf")), next(model.glob("mmproj*.gguf"))) as (url, token):
        body = {
            "model": "studio",
            "messages": [{"role": "user", "content": content}],
            "temperature": 0,
            "max_tokens": 1536,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        with build_opener(ProxyHandler({})).open(
            Request(
                url + "/v1/chat/completions",
                data=json.dumps(body).encode(),
                headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            ),
            timeout=240,
        ) as r:
            choice = json.load(r)["choices"][0]
        if choice["finish_reason"] == "length":
            raise ValueError(
                "Translation exceeded the output limit; use a shorter input"
            )
        return choice["message"]["content"]


@contextmanager
def vision_server(server, weights, projection, *, context=4096, disable_reasoning=False, template=None):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = secrets.token_urlsafe(32)
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    url = f"http://127.0.0.1:{port}"
    http = build_opener(ProxyHandler({}))
    proc = subprocess.Popen(
        [
            str(server),
            "--offline",
            "-m",
            str(weights),
            *(["--mmproj", str(projection)] if projection else []),
            *(["--chat-template", template] if template else []),
            "-c",
            str(context),
            *(["--reasoning", "off"] if disable_reasoning else []),
            "-ngl",
            "99",
            "-np",
            "1",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--alias",
            "studio",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "LLAMA_API_KEY": token},
    )
    try:
        until = time.monotonic() + 180
        while proc.poll() is None and time.monotonic() < until:
            try:
                with http.open(Request(url + "/health", headers=headers), timeout=2):
                    break
            except (OSError, URLError):
                time.sleep(0.5)
        else:
            raise RuntimeError("Vision model did not start; check available GPU memory")
        yield url, token
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def seamless(b):
    sys.path.insert(0, str(ROOT / "02_Models/Runtimes/LocalStudio/seamless-deps"))
    import numpy as np
    import soundfile as sf
    import torch
    from transformers import (
        AutoProcessor,
        SeamlessM4Tv2ForSpeechToSpeech,
        SeamlessM4Tv2ForSpeechToText,
        SeamlessM4Tv2ForTextToText,
    )

    mode = b["mode"]
    cls = {
        "text": SeamlessM4Tv2ForTextToText,
        "audio-text": SeamlessM4Tv2ForSpeechToText,
        "audio-speech": SeamlessM4Tv2ForSpeechToSpeech,
    }[mode]
    processor = AutoProcessor.from_pretrained(b["model"], local_files_only=True)
    if mode == "text":
        data = processor(text=b["text"], src_lang=b["source"], return_tensors="pt")
        if data.input_ids.shape[-1] > 512:
            raise ValueError("Use a shorter text passage (maximum 512 tokens)")
    else:
        audio = (
            np.frombuffer(pcm(b["input_path"], 60), dtype="<i2").astype("float32")
            / 32768
        )
        data = processor(audio=audio, sampling_rate=16000, return_tensors="pt")
    model = (
        cls.from_pretrained(b["model"], dtype=torch.float16, local_files_only=True)
        .to("cuda")
        .eval()
    )
    data = {
        k: v.to("cuda", dtype=torch.float16) if v.is_floating_point() else v.to("cuda")
        for k, v in data.items()
    }
    with torch.inference_mode():
        if mode == "audio-speech":
            r = model.generate(
                **data,
                tgt_lang=b["target"],
                text_num_beams=3,
                text_max_new_tokens=512,
                return_intermediate_token_ids=True,
            )
            samples = (
                r.waveform.flatten()[: int(r.waveform_lengths.flatten()[0])]
                .float()
                .cpu()
                .numpy()
            )
            if not len(samples) or not np.isfinite(samples).all():
                raise ValueError("Invalid synthesized waveform")
            sf.write(b["out"], samples, model.config.sampling_rate, subtype="PCM_16")
            ids = r.sequences[0]
        else:
            ids = model.generate(
                **data, tgt_lang=b["target"], num_beams=3, max_new_tokens=512
            )[0]
    return processor.decode(ids.tolist(), skip_special_tokens=True)


def frame_batches(stream, frame_size, stride):
    previous = None
    while True:
        batch = [] if previous is None else [previous]
        overlap = len(batch)
        while len(batch) < stride + 1:
            frame = stream.read(frame_size)
            if not frame:
                break
            if len(frame) != frame_size:
                raise ValueError("Incomplete decoded video frame")
            batch.append(frame)
        if len(batch) == overlap:
            return
        yield batch, overlap
        if len(batch) < stride + 1:
            return
        previous = batch[-1]


def media(b):
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA runtime is unavailable")
    model, out = b["model"], b["out"]
    if b["tool"] == "robin":
        import soundfile as sf

        sys.path.insert(0, str(Path(model) / "package"))
        from robin import pieces
        from robin.pipeline import Robin

        r = Robin.from_pretrained(
            model,
            device="cuda",
            lora=str(Path(model) / "robin_character_lora.safetensors"),
        )
        audio = pieces.read(r, b["text"], lang="en" if b["target"] == "eng" else "ja")
        sf.write(out, audio, pieces.RATE, subtype="PCM_24")
    elif b["tool"] in ("image", "flash"):
        from kandinsky_image_sr import KandinskyImageSRPipeline
        from PIL import Image, ImageOps

        with Image.open(b["input_path"]) as src:
            limit = 4_000_000 if b["tool"] == "flash" else 32_000_000
            if src.width * src.height * b["scale"] ** 2 > limit:
                raise ValueError(f"Choose a smaller image or scale ({limit // 1_000_000} MP output limit)")
            image = ImageOps.exif_transpose(src).convert("RGB")
        pipe = KandinskyImageSRPipeline.from_pretrained(model, dtype=torch.bfloat16).to(
            "cuda"
        )
        pipe(image, upscale_factor=b["scale"], creativity=4).images[0].save(out)
    else:
        import imageio.v2 as imageio
        import numpy as np
        from diffusers import Kandinsky6SRPipeline
        from PIL import Image

        p = b["input_path"]
        meta = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height,avg_frame_rate:format=duration",
                    "-of",
                    "json",
                    p,
                ],
                timeout=20,
            )
        )
        st = meta["streams"][0]
        w, h, fps = st["width"], st["height"], float(Fraction(st["avg_frame_rate"]))
        if not (
            0 < float(meta["format"]["duration"]) <= 600
            and 0 < fps <= 60
            and w * h * b["scale"] ** 2 <= 2_100_000
        ):
            raise ValueError(
                "Use a clip up to 10 minutes, 60 fps and 2.1 MP output per frame"
            )
        pipe = Kandinsky6SRPipeline.from_pretrained(
            model, torch_dtype=torch.bfloat16, local_files_only=True
        )
        pipe.enable_model_cpu_offload()
        # The checkpoint needs a trained spatial tile and 1 + 4k frames.
        # Pad only for inference, then remove the padding and shared boundary frame.
        scale = b["scale"]
        tile_h, tile_w = min(
            pipe.transformer_tile_sizes, key=lambda hw: abs(hw[1] / hw[0] - w / h)
        )
        snap = pipe.vae_scale_factor_spatial
        ph = max(tile_h // scale, (h + snap - 1) // snap * snap) - h
        pw = max(tile_w // scale, (w + snap - 1) // snap * snap) - w
        silent = str(Path(out).with_name("silent.mp4"))
        stride = pipe.vae_scale_factor_temporal
        decoded = 0
        estimated = max(1, round(fps * float(meta["format"]["duration"])))
        args = [
            *FF,
            "-noautorotate",
            "-i",
            p,
            "-map",
            "0:v:0",
            "-an",
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
        with subprocess.Popen(args, stdout=subprocess.PIPE) as decoder:
            try:
                with imageio.get_writer(
                    silent, fps=fps, codec="libx264", macro_block_size=1
                ) as writer:
                    for chunk, overlap in frame_batches(
                        decoder.stdout, w * h * 3, stride
                    ):
                        batch = [
                            Image.fromarray(
                                np.pad(
                                    np.frombuffer(frame, np.uint8).reshape(h, w, 3),
                                    ((0, ph), (0, pw), (0, 0)),
                                    mode="edge",
                                )
                            )
                            for frame in chunk
                        ]
                        count = len(batch)
                        batch.extend([batch[-1]] * (stride + 1 - count))
                        result = pipe(
                            video=batch, resolution_scale=scale, num_inference_steps=2
                        ).frames[0]
                        for frame in result[overlap:count]:
                            writer.append_data(
                                np.asarray(frame)[: h * scale, : w * scale]
                            )
                        decoded += count - overlap
                        print(
                            "STUDIO_PROGRESS",
                            min(99, round(100 * decoded / estimated)),
                            flush=True,
                        )
                if decoder.wait() or not decoded:
                    raise ValueError("Video decoding failed")
            finally:
                if decoder.poll() is None:
                    decoder.kill()
        subprocess.run(
            [
                *FF,
                "-i",
                silent,
                "-i",
                p,
                "-map",
                "0:v:0",
                "-map",
                "1:a:0?",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                out,
            ],
            check=True,
            timeout=120,
        )
    return ""


def scrape(b):
    cmd = str(Path(b["model"]) / "bin/firecrawl-local.exe")
    with open(b["out"], "wb") as f:
        proc = subprocess.run(
            [
                cmd,
                "scrape",
                b["text"].strip(),
                "--markdown",
                "--public-only",
                "--browser",
                "never",
                "--timeout",
                "30000",
            ],
            stdout=f,
            stderr=subprocess.PIPE,
            check=False,
            timeout=60,
            env={**os.environ, "FIRECRAWL_CLOUD": "off"},
        )
        if proc.returncode:
            if b"does not resolve to an address" in proc.stderr:
                raise ValueError(
                    "Public address required. A VPN or proxy using fake-IP DNS can cause this refusal."
                )
            raise ValueError("The local fetch failed; no cloud fallback was used")
    with open(b["out"], encoding="utf-8") as f:
        return f.read(4000)


if __name__ == "__main__":
    b = json.load(sys.stdin)
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_PROGRESS_BARS="1",
        TRANSFORMERS_VERBOSITY="error",
    )
    text = {"seamless": seamless, "gemma": gemma, "firecrawl": scrape}.get(
        b["tool"], media
    )(b)
    print(json.dumps({"text": text}, ensure_ascii=True), flush=True)
