"""Chat-only recognition routing. Never infer an external provider or replay audio."""

import asyncio
import time
from datetime import UTC, datetime
from pathlib import Path

from . import studio_models
from .config import load_settings
from .gpu_scheduler import BUDGET, GpuScheduler, host_headroom, stage_metrics

MODES = {"bound", "auto", "speed", "quality"}
LOCAL = {"firered": "firered-asr2-llm", "cohere2": studio_models.COHERE_ID}
SHORT_SECONDS = 12


def native(profile):
    key = profile["id"]
    provider = profile["provider"]
    return (key in LOCAL and profile["model_id"] == LOCAL[key]
            and provider["id"] == key and provider.get("local") is True
            and provider["protocol"] == "native-asr")


def installed(key):
    if key == "cohere2":
        _, folder, _, required = studio_models.TOOLS[key]
        return all((folder / item).is_file() for item in required)
    from .firered import verify_assets

    asr = load_settings()["voice"]["asr"]
    try:
        return bool((Path(asr["runtime_dir"]) / ".venv/Lib/site-packages").is_dir()
                    and Path(asr["source_dir"]).is_dir() and verify_assets(asr))
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        return False


async def route(c, workspace, seconds):
    roles = c.store.roles_for(workspace)
    bound = c.store.resolve("asr", roles)
    mode = c.store.get("preferences", "voice").get("recognition", "bound")
    if mode not in MODES or mode == "bound" or not native(bound):
        return bound, "bound"
    try:
        if c.store.get("workspace_roles", workspace).get("bindings", {}).get("asr"):
            return bound, "workspace"
    except KeyError:
        pass

    gate = c.gpu_lock
    reason = mode
    if mode == "auto":
        reason = "short"
        if seconds > SHORT_SECONDS:
            reason = "long"
            if isinstance(gate, GpuScheduler):
                gpu = await gate.sample(display=True)
                # FireRed's loader has a much larger transient footprint than its decoder.
                minimum = load_settings()["voice"]["asr"].get("min_free_vram_gib", 14) * 1024
                if (gate.game_priority or gate.locked() or not gpu["total"]
                        or gpu["free"] < max(minimum, BUDGET["firered"] + gate.reserve)
                        or (host_headroom() or 0) < 8192):
                    reason = "pressure"
    key = "firered" if reason in {"quality", "long"} else "cohere2"
    for candidate in (key, "cohere2" if key == "firered" else "firered"):
        if candidate != key and mode != "auto":
            break
        if candidate in getattr(gate, "disabled", set()):
            continue
        try:
            profile = c.store.resolve("asr", roles, candidate)
        except (KeyError, ValueError):
            continue
        if native(profile) and await asyncio.to_thread(installed, candidate):
            return profile, reason if candidate == key else "fallback"
    raise ValueError("Selected local recognizer is unavailable. Check models or use the bound model.")


async def run(c, workspace, profile, reason, seconds, operation):
    metrics = {"model": profile["id"], "reason": reason, "duration_ms": round(seconds * 1000),
               "at": datetime.now(UTC).isoformat(), "status": "failed"}
    started = time.monotonic()
    token = stage_metrics.set(metrics)
    try:
        text = await operation()
        metrics["status"] = "completed"
        return {"text": text, "recognition": metrics}
    except asyncio.CancelledError:
        metrics["status"] = "cancelled"
        raise
    finally:
        stage_metrics.reset(token)
        metrics["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        c.voice_history.appendleft((workspace, metrics))
