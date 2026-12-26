"""One-shot FireRed worker. Import only; CUDA and audio wait for admission."""

import base64
import contextlib
import io
import json
import sys
from pathlib import Path


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from jui.asr_worker import recognize

    if sys.argv[1:] == ["--prepare-cpu"]:
        with contextlib.redirect_stdout(io.StringIO()):
            import peft  # noqa: F401
            import torch
            from transformers import (  # noqa: F401
                AutoModelForCausalLM,
                BitsAndBytesConfig,
            )

        if torch.cuda.is_initialized():
            raise RuntimeError("FireRed preparation must remain on CPU")
        print("STUDIO_CPU_READY", flush=True)

    payload = json.load(sys.stdin)
    if payload.get("tool") != "firered":
        raise ValueError("Invalid speech request")
    metrics = {}
    with contextlib.redirect_stdout(sys.stderr):
        text = recognize(base64.b64decode(payload["wav"], validate=True), metrics)
    print(json.dumps({"text": text, **metrics}, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
