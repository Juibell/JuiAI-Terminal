"""Model resources, passive telemetry and cancellation by live ticket."""

import asyncio
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import control_local_models as local
from .config import ROOT, load_settings
from .gpu_scheduler import BUDGET, SHARED, host_headroom

GROUPS = {
    "voice": ("firered", "cohere2", "fish", "zonos", "robin", "atd", "captions", "haru",
              "voice-processing", "deformer", "ace", "asr", "drama"),
    "media": ("ideogram", "image", "flash", "video", "ben3", "vidu"),
    "tools": ("streamtalk", "seamless", "gemma", "nanbeige", "dexter", "freefall", "lumine2",
              "translate4", "translate12", "decision", "rank", "research", "web4"),
}
WORKLOADS = {key for keys in GROUPS.values() for key in keys}


def workload_catalog():
    # Reuse installation checks only on page entry; never probe model endpoints here.
    from . import (
        avatar,
        control_voice_processing,
        haru_control,
        local_studio,
        system_captions,
        zonos,
    )

    voice = load_settings()["voice"]
    local_items = {item["id"]: item for item in local_studio.inventory()}
    special = {
        "firered": ("FireRedASR2-LLM", "debug", all(Path(voice["asr"][field]).is_dir()
                       for field in ("runtime_dir", "source_dir", "model_dir"))),
        "fish": ("Fish Audio S2 Pro", "debug", Path(voice["tts"]["reference_audio"]).is_file()),
        "zonos": ("ZONOS3-Mini", "debug", all(p.is_file() for p in (
            zonos.executable(), zonos.MODELS / "backbone-ptq.gguf", zonos.MODELS / "zac.gguf"))),
        "haru": ("Haru-4B", "live-voice-chat", not haru_control.missing_files()),
        "captions": ("System captions", "system-captions", all(p.is_file() for p in (
            system_captions.WORKER, system_captions.PYTHON,
            ROOT / "02_Models/SeamlessM4T-v2-Large/config.json"))),
        "streamtalk": ("StreamTalk", "avatar", avatar.installed()["gesture"]),
        "voice-processing": ("Inworld Voice Isolator", "voice-processing",
                             control_voice_processing.installation()["inworld_ready"]),
    }
    rows = []
    for group, keys in GROUPS.items():
        for key in keys:
            if key in special:
                name, page, ready = special[key]
            else:
                item = local_items[key]
                name, ready = item["name"], item["ready"]
                page = "music-separation" if key == "deformer" else "local-studio"
            rows.append({"id": key, "group": group, "name": name, "page": page,
                         "installed": ready, "budget_mib": BUDGET[key], "shared": key in SHARED})
    return rows


def cancel_target(center, ticket):
    # An old row must never cancel a newer run of the same model.
    item = center.gpu_lock.tickets.get(ticket)
    if not item or item.background or item.owner.done() or item.owner.cancelling():
        return None
    for identity, worker in center.studio.tasks.items():
        if worker is item.owner:
            return "studio", identity
    voice = center.voice_processing
    if voice.task is item.owner and voice.active_id:
        return "voice", voice.active_id
    session = getattr(center, "caption_session", None)
    if session and session.task is item.owner:
        return "captions", session
    if center.haru.task is item.owner:
        return "haru", None
    for identity, worker in center.workers.items():
        if worker is item.owner:
            return "chat", identity
    return None


async def cancel_ticket(center, ticket):
    target = cancel_target(center, ticket)
    if not target:
        return {"status": "inactive"}
    kind, identity = target
    if kind == "studio":
        center.studio.cancel(identity)
    elif kind == "voice":
        center.voice_processing.cancel(identity)
    elif kind == "captions":
        await identity.stop()
    elif kind == "haru":
        center.haru.stop()
    elif kind == "chat":
        await center.cancel(identity)
    return {"status": "cancelling"}


def workload_status(center, processes, vram, jobs):
    studio = center.studio
    gate = center.gpu_lock
    active = {job["key"] for job in jobs["active"]}
    waiting = {job["key"] for job in jobs["waiting"]}
    # Non-GPU jobs retain the original job-specific stop control. GPU stops
    # live on the individual queue rows, not on the per-model aggregate.
    cancel = {studio.jobs[i]["tool"]: i for i in studio.running if i in studio.jobs}
    if center.voice_processing.active_id:
        cancel["voice-processing"] = center.voice_processing.active_id
    result = {}
    for key in WORKLOADS:
        pids = processes.get(key, set())
        measured = sum(vram[p] for p in pids) if pids and pids <= vram.keys() else None
        state = ("running" if key in active else "queued" if key in waiting else
                 "loaded" if key == "zonos" and center.zonos.owned else "idle")
        result[key] = {"state": state, "enabled": key not in gate.disabled,
                       "budget_mib": gate.budget(key), "shared": not gate.exclusive(key),
                       "peak_mib": gate.peaks.get(key), "dedicated_mib": measured,
                       "job_id": cancel.get(key) if state == "idle" else None}
    return result


def dedicated_mib(pids):
    """Windows dedicated process memory, summed across adapters, not a VRAM estimate."""
    if not pids:
        return {}
    try:
        import win32pdh as pdh
    except ImportError:
        return {}
    counters = []
    totals = {}
    try:
        obj = "GPU Process Memory"
        pdh.EnumObjects(None, None, pdh.PERF_DETAIL_WIZARD, True)
        instances = pdh.EnumObjectItems(None, None, obj, pdh.PERF_DETAIL_WIZARD)[1]
        query = pdh.OpenQuery()
        try:
            for name in set(instances):
                prefix, _, number = name.partition("_")
                pid = number.partition("_")[0]
                if prefix != "pid" or not pid.isdigit() or int(pid) not in pids:
                    continue
                path = pdh.MakeCounterPath((None, obj, name, None, 0, "Dedicated Usage"))
                counters.append((int(pid), pdh.AddCounter(query, path)))
            if counters:
                pdh.CollectQueryData(query)
            for pid, counter in counters:
                value = pdh.GetFormattedCounterValue(counter, pdh.PDH_FMT_LARGE)[1]
                totals[pid] = totals.get(pid, 0) + value
        finally:
            pdh.CloseQuery(query)
    except (OSError, pdh.error, ValueError):
        return {}
    return {pid: round(size / (1024 * 1024), 1) for pid, size in totals.items()}


async def resource_snapshot(center):
    models = center.local_models
    gate = center.gpu_lock
    _, listeners = await asyncio.gather(gate.sample(display=True), asyncio.to_thread(local._listeners))
    owned = {key: models.started[key] for key in local.MANAGED_MODELS if models.owns(key, listeners)}
    processes = gate.process_ids()
    workers = {t: set(pids) for t, pids in gate.workers.items() if pids}
    if center.zonos.owned:
        processes["zonos"] = {center.zonos.process.pid}
    vram = await asyncio.to_thread(dedicated_mib, set(owned.values()).union(*processes.values()))
    gate.record_peaks(workers, vram)
    ports = {port for port, _ in listeners or ()}

    async def inspect(key):
        pid = owned.get(key)
        if key in models.loading:
            state = "loading"
        elif listeners is None:
            state = "unknown"
        elif not pid:
            port = urlsplit(local.configured_model(key)["base_url"]).port
            state = "external" if port in ports else "stopped"
        else:
            sleeping = await models.sleeping(key)
            if sleeping is None:
                state = "unknown"
            elif sleeping:
                state = "sleeping"
            elif models.releasing.get(key, 0) > time.monotonic():
                state = "releasing"
            elif models.retained == key:
                state = "warm"
            else:
                state = "loaded"
        try:
            profile = center.store.resolve("main", override=key)
            enabled = models.can_preheat(profile)
        except (ValueError, KeyError):
            enabled = False
        return {
            "id": key, "state": state, "enabled": enabled,
            "pid": pid, "dedicated_mib": vram.get(pid), "budget_mib": BUDGET[key],
            "load_ms": models.load_ms.get(key), "policy": models.retention.get(key, "adaptive"),
        }

    rows = await asyncio.gather(*(inspect(key) for key in ("bonsai", local.MUSE_ID, local.QWEN_ID)))
    jobs = gate.activity()
    for item in jobs["active"] + jobs["waiting"]:
        item["cancellable"] = cancel_target(center, item["id"]) is not None
    jobs["recent"] = list(gate.recent)
    runtime = getattr(center, "specialist_runtime", None)
    speech = getattr(center, "asr_runtime", None)
    firered = getattr(center, "firered_runtime", None)
    return {"gpu": gate.snapshot(), "host_mib": host_headroom(), "jobs": jobs, "models": rows,
            "firered_cpu": firered.status() if firered else "idle",
            "cohere_cpu": speech.status() if speech else "idle",
            "specialist_cpu": runtime.status() if runtime else "idle",
            "workloads": workload_status(center, processes, vram, jobs)}
