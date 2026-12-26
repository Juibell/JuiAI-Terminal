"""One-shot, offline adapters for verified Model Center packages."""

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import ProxyHandler, Request, build_opener

from studio_worker import FF, ROOT, media, pcm, vision_server

STUDIO = ROOT / "02_Models/Runtimes/LocalStudio"
SERVER = STUDIO.parent / "llama-b13562-cuda13.5/llama-server.exe"
LANGUAGES = {
    "eng": "English (en)",
    "cmn": "Chinese (zh)",
    "jpn": "Japanese (ja)",
    "kor": "Korean (ko)",
    "fra": "French (fr)",
    "deu": "German (de)",
    "spa": "Spanish (es)",
}


def stage(n):
    print("STUDIO_PROGRESS", n, flush=True)


def translate(b, path):
    src, dst = LANGUAGES[b["source"]], LANGUAGES[b["target"]]
    image = b["mode"] == "image-text"
    source, target = src.split(" (")[0], dst.split(" (")[0]
    prompt = (
        f"You are a professional {src} to {dst} translator. Your goal is to accurately convey the meaning and "
        f"nuances of the original {source} text while adhering to {target} grammar, vocabulary, and cultural sensitivities.\n"
    )
    if image:
        prompt += (
            f"Please translate the {source} text in the provided image into {target}. "
            f"Produce only the {target} translation, without any additional explanations, alternatives or commentary. "
            "Focus only on the text, do not output where the text is located, surrounding objects or any other "
            "explanation about the picture. Ignore symbols, pictogram, and arrows!\n\n\n"
        )
    else:
        prompt += (
            f"Produce only the {target} translation, without any additional explanations or commentary. "
            f"Please translate the following {source} text into {target}:\n\n\n"
            + b["text"].strip()
        )
    content = [{"type": "text", "text": prompt}]
    if image:
        p = Path(b["input_path"])
        if p.stat().st_size > 12 << 20:
            raise ValueError("Choose an image smaller than 12 MiB")
        mime = "jpeg" if p.suffix.lower() == ".jpg" else p.suffix[1:].lower()
        data = base64.b64encode(p.read_bytes()).decode()
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/{mime};base64,{data}"},
            }
        )
    proj = next(path.glob("*.mmproj-*.gguf")) if image else None
    # The stock TranslateGemma template expects language fields outside the
    # OpenAI message format. Preserve the runtime's actual image placeholder.
    template = "{{bos_token}}<start_of_turn>user\n{{ messages[0]['content'] }}<end_of_turn>\n<start_of_turn>model\n"
    with vision_server(
        SERVER, next(path.glob("*.Q*.gguf")), proj, context=8192, template=template
    ) as (url, token):
        stage(50)
        params = {
            "temperature": 0,
            "n_predict": min(3072, max(96, len(b["text"]) * 3)),
            "stop": ["<end_of_turn>", "<start_of_turn>", "<eos>"],
        }
        if image:
            params.update(
                model="studio",
                messages=[{"role": "user", "content": content}],
                max_tokens=1536,
            )
            params.pop("n_predict")
        else:
            params["prompt"] = (
                f"<start_of_turn>user\n{prompt}<end_of_turn>\n<start_of_turn>model\n"
            )
        endpoint = "/v1/chat/completions" if image else "/completion"
        req = Request(
            url + endpoint,
            json.dumps(params).encode(),
            {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        with build_opener(ProxyHandler({})).open(req, timeout=300) as response:
            reply = json.load(response)
        if not image:
            if reply.get("stop_type") == "limit":
                raise ValueError(
                    "Translation too long; split the source into shorter passages"
                )
            return reply["content"].strip()
        choice = reply["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ValueError(
                "Translation too long; split the source into shorter passages"
            )
        return choice["message"]["content"].strip()


def transcribe(b, path):
    import numpy as np
    import torch
    from transformers import AutoModelForRNNT, AutoProcessor

    audio = (
        np.frombuffer(pcm(b["input_path"], 120), dtype="<i2").astype("float32") / 32768
    )
    processor = AutoProcessor.from_pretrained(path, local_files_only=True)
    model = (
        AutoModelForRNNT.from_pretrained(
            path, dtype=torch.bfloat16, local_files_only=True
        )
        .eval()
        .cuda()
    )
    stage(55)
    inputs = processor(audio, sampling_rate=16000, language="auto").to(
        model.device, dtype=model.dtype
    )
    result = model.generate(**inputs, return_dict_in_generate=True)
    text = processor.decode(result.sequences, skip_special_tokens=True)
    return " ".join(text) if isinstance(text, list) else text


def rank(b, path):
    import torch
    from transformers import AutoTokenizer

    code = path / "modeling.py"
    if (
        hashlib.sha256(code.read_bytes()).hexdigest()
        != "ec6612461b4307eb3bab089e6916c00881b7e6b2e8edfbd56a9ace4560244837"
    ):
        raise RuntimeError("Unexpected Jina implementation. Verify the model package.")
    spec = importlib.util.spec_from_file_location("jina35", code)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    model = (
        module.JinaForRanking.from_pretrained(
            path, local_files_only=True, dtype=torch.bfloat16
        )
        .eval()
        .cuda()
    )
    model._tokenizer = AutoTokenizer.from_pretrained(
        path, local_files_only=True, padding_side="left"
    )
    stage(60)
    if b["mode"] == "rank-sources":
        query, docs = b["text"], b["documents"]
    else:
        query, *docs = [s.strip() for s in b["text"].splitlines() if s.strip()]
    results = model.rerank(query, docs)
    if b["mode"] == "rank-sources":
        return {"order": [int(row["index"]) for row in results]}
    return "\n".join(
        f"{row['index'] + 1}  {row['relevance_score']:.4f}   {row['document']}"
        for row in results
    )


def generate(b, path):
    import torch
    from transformers import (
        AutoProcessor,
        AutoTokenizer,
        Qwen3_5ForConditionalGeneration,
    )

    image = b["tool"] == "web4"
    if image:
        from PIL import Image
        from studio_web_target import Screenshot

        with Image.open(b["input_path"]) as source:
            screen = Screenshot.prepare(source)
        proc = AutoProcessor.from_pretrained(path, local_files_only=True)
        messages = [
            {"role": "system", "content": "molmoweb"},
            {
                "role": "user",
                "content": [
                    {"type": "image", "image": screen.canvas},
                    {"type": "text", "text": b["text"]},
                ],
            },
        ]
    else:
        proc = AutoTokenizer.from_pretrained(path, local_files_only=True)
        messages = [
            {
                "role": "system",
                "content": "Answer from the supplied evidence only. No tools are available. Cite the supplied sources and note missing evidence.",
            },
            {"role": "user", "content": b["text"]},
        ]
    inputs = proc.apply_chat_template(
        messages,
        add_generation_prompt=True,
        tokenize=True,
        return_dict=True,
        return_tensors="pt",
        enable_thinking=False,
    ).to("cuda")
    if inputs.input_ids.shape[1] > 6144:
        raise ValueError("Input too large")
    model = Qwen3_5ForConditionalGeneration.from_pretrained(
        path, dtype=torch.bfloat16, local_files_only=True, device_map="cuda"
    ).eval()
    stage(60)
    ids = model.generate(
        **inputs, max_new_tokens=256 if image else 1024, do_sample=False
    )
    reply = (
        proc.decode(ids[0, inputs.input_ids.shape[1] :], skip_special_tokens=True)
        .split("</think>")[-1]
        .strip()
    )
    return screen.result(reply) if image else reply


def clone(b, path):
    engine = STUDIO.parent / "Drama3/build/windows-cuda-release/bin/audiocpp_cli.exe"
    out = Path(b["out"])
    with TemporaryDirectory(dir=out.parent) as folder:
        work = Path(folder)
        ref = work / "reference.wav"
        subprocess.run(
            [
                *FF,
                "-i",
                b["input_path"],
                "-t",
                "30.1",
                "-ac",
                "1",
                "-ar",
                "44100",
                "-c:a",
                "pcm_s16le",
                str(ref),
            ],
            check=True,
            timeout=60,
        )
        with wave.open(str(ref)) as wav:
            if not 10 <= wav.getnframes() / wav.getframerate() <= 30:
                raise ValueError("Choose 10 to 30 seconds of reference speech")
        data = {
            "id": "speech",
            "voice_ref": "reference.wav",
            "text": b["text"],
            "options": {"reference_text": b["lyrics"]},
            "seed": 8000,
            "temperature": 0.7,
            "top_k": 30,
            "top_p": 0.7,
            "max_tokens": 430,
        }
        (work / "requests.json").write_text(
            json.dumps({"requests": [data]}, ensure_ascii=False), encoding="utf-8"
        )
        env = dict(
            os.environ,
            AUDIOCPP_DRAMA3_MAX_PAUSE_FRAMES="10",
            AUDIOCPP_DRAMA3_SILENCE_CODES=str(path / "silence_codes.json"),
        )
        stage(30)
        subprocess.run(
            [
                str(engine),
                "--task",
                "clon",
                "--family",
                "fish_drama3",
                "--backend",
                "cuda",
                "--mode",
                "offline",
                "--model",
                str(path / "drama3-small-IQ3_XXS.gguf"),
                "--request-sequence",
                "requests.json",
                "--out-dir",
                "result",
                "--session-option",
                "fish_drama3.cpu_expert_layers=0",
                "--session-option",
                "fish_drama3.context_length=4096",
            ],
            cwd=work,
            env=env,
            timeout=300,
            check=True,
        )
        files = list((work / "result").rglob("*.wav"))
        if len(files) != 1:
            raise ValueError("Missing Drama3 output")
        with wave.open(str(files[0])) as wav:
            if not wav.getnframes():
                raise ValueError("Empty Drama3 output")
        files[0].rename(out)
    return ""


def run(b):
    path = Path(b["model"])
    stage(10)
    if b["tool"] in ("translate4", "translate12"):
        return translate(b, path)
    if b["tool"] == "flash":
        sys.path.insert(0, str(STUDIO / "flash-deps"))
        return media(b) or ""
    if b["tool"] == "drama":
        return clone(b, path)
    import torch

    with torch.inference_mode():
        if b["tool"] == "decision":
            from studio_decision import decide

            return decide(b, path, stage)
        return {
            "rank": rank,
            "research": generate,
            "web4": generate,
            "asr": transcribe,
        }[b["tool"]](b, path)


def prepare_cpu():
    """Import both architectures, without model paths, requests or CUDA initialization."""
    import accelerate  # noqa: F401
    import torch
    from transformers import AutoTokenizer  # noqa: F401
    from transformers.models.ministral3 import modeling_ministral3  # noqa: F401
    from transformers.models.qwen3 import modeling_qwen3  # noqa: F401

    if torch.cuda.is_initialized():
        raise RuntimeError("CPU preparation unexpectedly initialized CUDA")
    print("STUDIO_CPU_READY", flush=True)


if __name__ == "__main__":
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HUB_DISABLE_PROGRESS_BARS="1",
        TRANSFORMERS_VERBOSITY="error",
    )
    prepared = sys.argv[1:] == ["--prepare-cpu"]
    if prepared:
        prepare_cpu()
    payload = json.load(sys.stdin)
    if prepared and payload["tool"] not in {"rank", "decision"}:
        raise ValueError("Unsupported prepared workload")
    result = run(payload)
    report = result if isinstance(result, dict) else {"text": result}
    if payload["mode"] not in ("rank-sources", "classify") and not report["text"].strip() and not (
        payload.get("out") and Path(payload["out"]).is_file()
    ):
        raise ValueError("No output returned by the local model")
    print(json.dumps(report), flush=True)
