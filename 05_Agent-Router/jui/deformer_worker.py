"""Offline DeFormer-M worker. Loaded only inside the isolated CUDA process."""

import json
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import soundfile as sf
import torch
from deformer.inference import Separator, load_model


def tiled(forward, axis, size):
    def run(*inputs):
        total = inputs[0].shape[axis]
        if total <= size:
            return forward(*inputs)
        for start in range(0, total, size):
            count = min(size, total - start)
            part = forward(*(x.narrow(axis, start, count) for x in inputs))
            if start == 0:
                shape = list(part.shape)
                shape[axis] = total
                result = part.new_empty(shape)
            result.narrow(axis, start, count).copy_(part)
            del part
        return result
    return run


def fit_gpu(model):
    # Only tile independent batch rows. Each attention call keeps all tokens.
    for block in model.bottleneck.blocks:
        for layer in (block.time_attn, block.freq_attn):
            layer.forward = tiled(layer.forward, 0, 12)
        block.mlp.forward = tiled(block.mlp.forward, 1, 1)
    for fusion in model.fusions:
        fusion.forward = tiled(fusion.forward, 0, 1)
    return model


def progress(index, value, eta=None):
    print("SEPARATING", json.dumps({"track": index, "fraction": value, "eta": eta}), flush=True)


@torch.inference_mode()
def separate(separator, audio, output, stems, subtype, index):
    cfg = separator.cfg
    seg = cfg.segment_samples
    length = len(audio)
    if not length or audio.channels != 2 or audio.samplerate != cfg.sample_rate:
        raise ValueError("Expected non-empty 44.1 kHz stereo audio")
    # Official overlap-add, but flush samples as soon as no later window can
    # touch them. RAM stays bounded regardless of track length or batch size.
    starts = separator._window_starts(max(length, seg))
    weight = torch.hann_window(seg).clamp_min(1e-2)
    acc = torch.zeros(len(stems), 2, seg)
    norm = torch.zeros(seg)
    with ExitStack() as stack:
        files = [stack.enter_context(sf.SoundFile(str(path), "w", cfg.sample_rate, 2, subtype=subtype))
                 for path in output]
        started = time.monotonic()
        for i, start in enumerate(starts):
            audio.seek(start)
            mix = torch.from_numpy(audio.read(seg, dtype="float32", fill_value=0).T.copy())
            result = separator.model(mix[None].to(separator.device))[0].float().cpu()
            if not torch.isfinite(result).all():
                raise ValueError("Invalid values in separated audio")
            for j, stem in enumerate(stems):
                signal = (mix - result[cfg.sources.index("vocals")] if stem == "instrumental"
                          else result[cfg.sources.index(stem)])
                acc[j].addcmul_(signal, weight)
            norm += weight
            end = starts[i + 1] if i + 1 < len(starts) else length
            count = end - start
            for f, buf in zip(files, acc):
                f.write((buf[:, :count] / norm[:count]).T.contiguous().numpy())
            if end < length:
                for buf in (acc, norm):
                    buf[..., :-count] = buf[..., count:].clone()
                    buf[..., -count:] = 0
            elapsed = time.monotonic() - started
            progress(index, (i + 1) / len(starts), round(elapsed * (len(starts) - i - 1) / (i + 1)))


def main(job):
    torch.set_num_threads(4)
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError("DeFormer-M requires a CUDA GPU with BF16 support")
    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(0.75, (9 * 1024**3) / total))
    model = fit_gpu(load_model("checkpoints/deformer_m.pt", device="cuda"))
    separator = Separator(model)
    subtype = "FLOAT" if job["format"] == "wav32" else "PCM_24"
    decoded = Path(job["scratch"]) / "decoded.wav"
    ffmpeg = job["ffmpeg"]
    if not ffmpeg:
        raise ValueError("FFmpeg is unavailable")
    for index, track in enumerate(job["tracks"], 1):
        progress(index, 0)
        # No network protocols, playlist demuxers or user-provided ffmpeg switches.
        result = subprocess.run([
            ffmpeg, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file",
            "-format_whitelist", "wav,flac,mp3,ogg,mov,mp4,m4a,3gp,3g2,mj2,aac,asf,aiff,matroska,webm",
            "-i", track["source"], "-map", "0:a:0", "-map_metadata", "-1", "-ac", "2",
            "-ar", "44100", "-c:a", "pcm_f32le", "-rf64", "auto", "-n", str(decoded)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise ValueError(f"Could not decode audio {index}. Check the file and free disk space.")
        with sf.SoundFile(str(decoded)) as audio:
            if shutil.disk_usage(decoded.parent).free < len(audio) * 8 * len(job["stems"]) + 64 * 1024**2:
                raise ValueError("Not enough disk space for separated audio")
            separate(separator, audio, track["output"], job["stems"], subtype, index)
        decoded.unlink()
    print(json.dumps({"peak_mib": torch.cuda.max_memory_reserved() // 1024**2}))


if __name__ == "__main__":
    main(json.load(sys.stdin))
