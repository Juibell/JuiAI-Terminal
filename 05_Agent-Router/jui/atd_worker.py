"""Single GPU lease. Audio is read from the chosen file or from the native client."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from statistics import median

import numpy as np

SAMPLE_RATE = 16000
CHUNK = 5120
LOOKAHEAD = 240
MAX_SECONDS = 600
MANIFEST = "fa4c1eeb85212fb357e8d031942af1839163aee1c7710de000f6c3b1bf57d55e"


def verify_code(folder):
    # The official ATD engine uses Transformers' custom model loader.
    manifest = (folder / "SHA256SUMS").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != MANIFEST:
        raise ValueError("Unexpected Fish ATD release")
    for line in manifest.decode("utf-8").splitlines():
        digest, name = line.split()
        if name.endswith((".py", ".json")) and hashlib.sha256(
            (folder / name).read_bytes()
        ).hexdigest() != digest:
            raise ValueError(f"Fish ATD checksum mismatch: {name}")


def file_frames(path):
    from imageio_ffmpeg import get_ffmpeg_exe

    result = subprocess.run(
        [
            get_ffmpeg_exe(),
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-t",
            str(MAX_SECONDS + 1),
            "-f",
            "f32le",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
        check=True,
        timeout=120,
    )
    pcm = np.frombuffer(result.stdout, dtype="<f4")
    if not 0 < pcm.size <= SAMPLE_RATE * MAX_SECONDS:
        raise ValueError("Choose a non-empty audio file up to 10 minutes")
    # Keep the last partial chunk and give the end-of-turn detector a quiet tail.
    chunks = (pcm.size + CHUNK - 1) // CHUNK + 4
    pcm = np.pad(pcm, (0, chunks * CHUNK + LOOKAHEAD - pcm.size))
    start = 0
    for k in range(chunks):
        end = CHUNK * (k + 1) + LOOKAHEAD
        yield pcm[start:end], int(90 * (k + 1) / chunks) + 9
        start = end


def live_frames():
    # No access to a recording device here. EOF ends this session.
    for k in range(MAX_SECONDS * SAMPLE_RATE // CHUNK):
        size = 2 * (CHUNK + (0 if k else LOOKAHEAD))
        print("ATD_NEXT", flush=True)
        data = sys.stdin.buffer.read(size)
        if not data:
            return
        if len(data) != size:
            raise ValueError("Incomplete audio frame")
        yield np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768, None


def detect(engine, frames, playing):
    previous = progress = None
    latencies = []
    for samples, percent in frames:
        result = engine.step(samples, playing=playing)
        event = result.decoded_token.removeprefix("<|").removesuffix("|>")
        latencies.append(result.step_ms)
        if event != previous:
            print("ATD_EVENT", json.dumps([result.t_end_s, event, playing]), flush=True)
            previous = event
        if event == "user_turn_taken":
            playing = False
        if percent != progress:
            progress = percent
            print("STUDIO_PROGRESS", progress, flush=True)
    return {
        "chunks": len(latencies),
        "step_ms": round(median(latencies[1:] or latencies), 1) if latencies else 0,
    }


def main():
    payload = json.loads(sys.stdin.buffer.readline())
    folder = Path(payload["model"])
    verify_code(folder)
    os.environ["HF_HOME"] = str(Path(sys.prefix).parent / "hf")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    sys.path.insert(0, str(folder))
    from streaming_engine import AtdStreamingEngine

    live = payload["mode"] == "turn-live"
    engine = AtdStreamingEngine(folder, device="cuda", preroll_chunks=4)
    engine.warmup()
    frames = live_frames() if live else file_frames(payload["input_path"])
    stats = detect(engine, frames, payload["simulate_reply"])
    print(json.dumps({"text": "", "atd": stats}), flush=True)


if __name__ == "__main__":
    main()
