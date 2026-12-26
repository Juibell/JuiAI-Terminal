"""Windows compatibility path for the mixed NVFP4/FP8 Decision checkpoint.

Use NVIDIA's official prompt, label decoder and noncausal attention. Keep the
checkpoint packed in VRAM and expand one projection for BF16 matmul, not a
second, full 16+ GB copy. No native FP4 kernel or static activation emulation.
"""

import sys
from pathlib import Path

import torch
from accelerate import init_empty_weights
from safetensors import safe_open
from torch import nn
from transformers import AutoConfig, AutoTokenizer


class PackedLinear(nn.Module):
    def __init__(self, reader, name):
        super().__init__()
        self.register_buffer("packed", reader.get_tensor(name + ".weight"))
        self.register_buffer("scale", reader.get_tensor(name + ".weight_scale").float())
        if self.packed.dtype == torch.uint8:
            self.scale.mul_(reader.get_tensor(name + ".weight_scale_2"))
            levels = [0, 0.5, 1, 1.5, 2, 3, 4, 6]
            self.register_buffer("levels", torch.tensor(levels + [-v for v in levels]))

    def forward(self, x):
        if self.packed.dtype == torch.uint8:
            # ModelOpt: low nibble first, one E4M3 scale per 16 E2M1 values.
            values = torch.stack((self.packed & 15, self.packed >> 4), dim=-1)
            weight = self.levels[values.int()].view(*self.scale.shape, 16)
            weight = weight.mul_(self.scale.unsqueeze(-1)).flatten(1)
        else:
            weight = self.packed.float().mul_(self.scale)
        return nn.functional.linear(x, weight.to(x.dtype))


def load(path):
    sys.path.insert(0, str(path.parent / "Runtimes/LocalStudio"))
    from nvidia_decision.modeling_nemotron_decision import (
        DecisionConfig,
        NemotronForDecision,
    )

    config = AutoConfig.from_pretrained(path, local_files_only=True)
    del config.quantization_config
    config._attn_implementation = "sdpa"
    with init_empty_weights():
        model = NemotronForDecision(config)
    with safe_open(path / "model.safetensors", framework="pt", device="cpu") as f:
        keys = set(f.keys())
        for name, layer in list(model.named_modules()):
            if isinstance(layer, nn.Linear) and name + ".weight_scale" in keys:
                model.set_submodule(name, PackedLinear(f, name).cuda())
        for name, param in list(model.named_parameters()):
            module, field = name.rsplit(".", 1)
            weight = f.get_tensor(name)
            if param.shape != weight.shape:
                raise ValueError(f"Invalid tensor shape: {name}")
            setattr(
                model.get_submodule(module),
                field,
                nn.Parameter(weight.cuda(), requires_grad=False),
            )
    model.decision_config = DecisionConfig.from_pretrained(str(path))
    return model.eval().cuda()


def decide(b, path: Path, stage):
    if b["mode"] == "classify":
        state, query, items = b["text"], b["question"], b["choices"]
    else:
        state, query, *items = [
            line.strip() for line in b["text"].splitlines() if line.strip()
        ]
    criteria = {str(i): text for i, text in enumerate(items, 1)}
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = load(path)
    stage(65)
    reply = model.system_one(
        state=state,
        tokenizer=tok,
        questions={
            "route": {"type": "choice", "instructions": query, "criteria": criteria}
        },
    )
    answer = reply["answers"]["route"]
    scores = answer["probabilities"]
    if isinstance(scores, dict):
        scores = [scores[key] for key in criteria]
    if b["mode"] == "classify":
        return {"scores": [float(value) for value in scores]}
    ordered = sorted(zip(items, scores, strict=True), key=lambda row: -row[1])
    return "\n".join(f"{value:.2%}   {label}" for label, value in ordered)
