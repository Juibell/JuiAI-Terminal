"""Read only the local inventory and known weight directories, never prompts or keys."""

import os
from pathlib import Path

from .catalog import MODELS, ROOT, STATE
from .downloads import CATALOG, LOCK, manifest


def size(path):
    result = 0
    if not path or not path.is_dir() or path.is_junction() or path.is_symlink():
        return 0
    for base, dirs, files in os.walk(path):
        dirs[:] = [
            d
            for d in dirs
            if d not in (".git", ".venv", ".cache", "node_modules", "__pycache__")
            and not (Path(base) / d).is_junction()
        ]
        for name in files:
            f = Path(base) / name
            try:
                if not f.is_symlink():
                    result += f.stat().st_size
            except OSError:
                pass
    return result


def local():
    from jui import avatar, control_resources, local_studio, zonos
    from jui.control_routing import _installed

    dirs = {i["id"]: Path(i["path"]) for i in local_studio.inventory()}
    dirs.update(
        {
            "firered": ROOT / "04_ASR/FireRedASR2-LLM",
            "fish": ROOT.parent / "FishAudio/models/fishaudioS2",
            "zonos": zonos.MODELS,
            "haru": MODELS / "Haru-4B",
            "voice-processing": MODELS / "voice-isolator/weights",
            "bonsai": MODELS / "Bonsai2.5-27B",
            "muse15": MODELS / "Muse-Glimmer-1.5-30B",
            "qwen38": MODELS / "Qwen4-35B-A3B-Uncensored",
            "granite": MODELS / "IBM-Granite-Embedding-311M-R2",
            "whisper": ROOT / "04_ASR/Whisper-Large-v3-Turbo",
            "streamtalk": MODELS / "StreamTalk",
            "ardy": MODELS / "ARDY-Mini",
            "face": MODELS / "LAM-Audio2Expression",
            "dettato": MODELS / "Dettato",
            "soulx": MODELS / "SoulX-FlashHead",
            "jina2": MODELS / "Jina-Reranker-v2-Multilingual",
        }
    )
    checks = avatar.installed()
    rows = [
        (
            "bonsai",
            "Bonsai 2.5 27B PTQ1_0",
            "agents",
            (dirs["bonsai"] / "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf").is_file(),
        ),
        ("muse15", "Muse Glimmer 1.5 30B", "agents", _installed("muse15")),
        ("qwen38", "Qwen4 35B A3B Q8_0", "agents", _installed("qwen38")),
        (
            "granite",
            "IBM Granite 311M R2",
            "web",
            (dirs["granite"] / "onnx/model_quint8_avx2.onnx").is_file(),
        ),
        (
            "whisper",
            "Whisper Large v3 Turbo CPU",
            "speech",
            (dirs["whisper"] / "ggml-large-v3-turbo-q5_0.bin").is_file(),
        ),
        ("ardy", "ARDY Mini", "tools", checks["ardy"]),
        ("face", "LAM Audio2Expression", "tools", checks["face"]),
        ("dettato", "Dettato", "speech", dirs["dettato"].is_dir()),
        ("soulx", "SoulX-FlashHead", "tools", dirs["soulx"].is_dir()),
        (
            "jina2",
            "Jina Reranker v2",
            "web",
            (dirs["jina2"] / "onnx/model_int8.onnx").is_file(),
        ),
    ]
    for row in control_resources.workload_catalog():
        if row["id"] in ("captions", "freefall"):
            continue  # use Seamless and Gemma, not standalone model weights
        group = {"voice": "speech", "media": "image"}.get(row["group"], "tools")
        if row["id"] in CATALOG:
            group = CATALOG[row["id"]].group
        rows.append((row["id"], row["name"], group, row["installed"]))
    return [
        {
            "key": k,
            "name": name,
            "group": g,
            "detected": bool(found),
            "size": size(dirs.get(k)),
            "path": str(dirs[k]) if k in dirs else "",
        }
        for k, name, g, found in rows
    ]


def catalog():
    lang = STATE / "ui-language.txt"
    return {
        "lang": lang.read_text(encoding="utf-8-sig").strip()
        if lang.is_file()
        else "en",
        "root": str(MODELS),
        "models": [
            {
                "key": k,
                "name": s.name,
                "org": s.org,
                "repo": s.repo,
                "group": s.group,
                "tier": s.tier,
                "role": s.role,
                "variant": s.variant,
                "rev": LOCK[k]["rev"],
                "license": LOCK[k]["license"],
                "path": str(MODELS / s.target),
                "files": [{"name": n, "size": b, "hash": h} for n, b, h in manifest(k)],
            }
            for k, s in CATALOG.items()
        ],
    }
