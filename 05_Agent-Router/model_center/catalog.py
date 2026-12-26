"""Curated, fixed upstream sources. Never take a repository or a path from the browser."""

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "05_Agent-Router"
MODELS = ROOT / "02_Models"
STATE = APP / ".runtime"
PORT = 12408


@dataclass(frozen=True)
class Package:
    name: str
    org: str
    repo: str
    target: str
    group: str
    variant: str
    role: str
    tier: str = "core"
    extra: tuple = ()


CATALOG = {
    "asr": Package(
        "Nemotron 3.5 ASR Streaming",
        "NVIDIA",
        "nvidia/nemotron-3.5-asr-streaming-0.6b",
        "Nemotron-3.5-ASR-Streaming-0.6B",
        "speech",
        "0.6B · Safetensors",
        "stream",
    ),
    "translate4": Package(
        "TranslateGemma 4B",
        "Google",
        "mradermacher/translategemma-4b-it-GGUF",
        "TranslateGemma-4B-Q6_K",
        "speech",
        "Q6_K + mmproj",
        "fasttext",
        "core",
        ("translategemma-4b-it.Q6_K.gguf", "translategemma-4b-it.mmproj-Q8_0.gguf"),
    ),
    "translate12": Package(
        "TranslateGemma 12B",
        "Google",
        "mradermacher/translategemma-12b-it-GGUF",
        "TranslateGemma-12B-Q4_K_M",
        "speech",
        "Q4_K_M + mmproj",
        "text",
        "extra",
        ("translategemma-12b-it.Q4_K_M.gguf", "translategemma-12b-it.mmproj-Q8_0.gguf"),
    ),
    "decision": Package(
        "Nemotron 3.5 Decision",
        "NVIDIA",
        "nvidia/NVIDIA-Nemotron-3.5-Decision-8B-NVFP4",
        "Nemotron-3.5-Decision-8B-NVFP4",
        "agents",
        "8B · NVFP4",
        "route",
    ),
    "rank": Package(
        "Jina Reranker 3.5",
        "Jina AI",
        "jinaai/jina-reranker-v3.5",
        "Jina-Reranker-v3.5",
        "web",
        "0.6B · Safetensors",
        "rerank",
        "core",
        ("modeling.py",),
    ),
    "research": Package(
        "DR Tulu 2",
        "Ai2",
        "allenai/DR-Tulu2-4B",
        "DR-Tulu2-4B",
        "web",
        "4B · Safetensors",
        "research",
    ),
    "web4": Package(
        "MolmoWeb 2 4B",
        "Ai2",
        "allenai/molmoweb2_4B",
        "MolmoWeb2-4B",
        "web",
        "4B · Safetensors",
        "browser",
    ),
    "drama": Package(
        "Drama 3 Small",
        "Fish Audio",
        "pentacoxian-dev/drama3-small-GGUF",
        "Drama3-Small-IQ3_XXS",
        "speech",
        "IQ3_XXS",
        "read",
        "extra",
        (
            "drama3-small-IQ3_XXS.gguf",
            "drama3-small-audiocpp.patch",
            "silence_codes.json",
        ),
    ),
    "flash": Package(
        "Kandinsky ImageSR 2.0 Flash",
        "Kandinsky",
        "kandinskylab/Kandinsky-ImageSR-2.0-Flash",
        "Kandinsky-ImageSR-2.0-Flash",
        "image",
        "2B · BF16",
        "upscale",
    ),
    "web2": Package(
        "MolmoWeb 2 2B",
        "Ai2",
        "allenai/molmoweb2_2B",
        "MolmoWeb2-2B",
        "web",
        "2B · Safetensors",
        "lightweb",
        "extra",
    ),
    "cascade": Package(
        "Nemotron Cascade-3",
        "NVIDIA",
        "Jpluethe/Nemotron-Labs-Cascade-3-30B-A3B-GGUF",
        "Nemotron-Cascade-3-Mixed",
        "agents",
        "30B · Q4_0 / Q8_0",
        "code",
        "heavy",
        ("cascade-3-Q4_0-experts-Q8_0.gguf",),
    ),
    "livoice": Package(
        "LIVoice Simul",
        "Tencent",
        "tencent/LIVoice-Simul-4B",
        "LIVoice-Simul-4B",
        "speech",
        "4B · BF16",
        "live",
        "gated",
        (
            "speech_decoder/flow.pt",
            "speech_decoder/hift.pt",
            "speech_decoder/cosyvoice3.yaml",
        ),
    ),
}
