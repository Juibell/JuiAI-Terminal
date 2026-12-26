import asyncio
import hmac
import json
import re
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from . import recognition
from .config import APP, ROOT, load_secrets, load_settings, router_python
from .control_local_models import MANAGED_MODELS, MUSE_ID
from .control_models import cloud_guard, endpoint, search
from .control_resources import (
    WORKLOADS,
    cancel_ticket,
    resource_snapshot,
    workload_catalog,
)
from .control_store import AGENTS, ROLES
from .control_voice import (
    synthesize as voice_synthesize,
)
from .control_voice import (
    transcribe as voice_transcribe,
)
from .gpu_scheduler import slot
from .language import localize_error, localize_update
from .work_gate import work_handle

router = APIRouter(prefix="/api/v1")
internal = APIRouter(prefix="/internal")


def shutdown_gate(c):
    import pywintypes

    idle(c)
    if (c.active_requests or c.active_stage or c.broker.pending or c.gpu_lock.locked()
            or (c.update_worker and not c.update_worker.done())):
        raise HTTPException(409, "Tasks are still active. Nothing was stopped.")
    # A desktop activity holds a shared handle until completion, including local-only MIDI.
    try:
        return work_handle(c.store.directory, exclusive=True)
    except pywintypes.error as error:
        if error.winerror == 32:
            raise HTTPException(409, "Tasks are still active. Nothing was stopped.") from None
        raise


@router.get("/shutdown/status")
async def shutdown_status(request: Request):
    shutdown_gate(control(request)).Close()
    return {"guard_version": 1, "idle": True}


@router.post("/shutdown")
async def shutdown(request: Request):
    c = control(request)
    server = getattr(request.app.state, "server", None)
    if server is None:
        raise HTTPException(409, "This server does not support managed shutdown")

    # No await between checking, acquiring the exclusive gate and closing admission.
    c.shutdown_handle = shutdown_gate(c)
    # Windows Proactor can leave wait_closed() pending after a peer disconnect
    # (WinError 10022). Bound only the idle drain, before the launcher's 15s deadline.
    config = getattr(server, "config", None)
    if config is not None and config.timeout_graceful_shutdown is None:
        config.timeout_graceful_shutdown = 5
    server.should_exit = True
    return {"stopping": True}


def control(request):
    value = getattr(request.app.state, "control", None)
    if value is None:
        raise HTTPException(503, "Control center is not ready")
    return value


def idle(c):
    if (
        c.workers
        or c.voice_workers
        or c.debug_workers
        or c.voice_processing.running
        or getattr(getattr(c, "studio", None), "running", [])
        or getattr(getattr(c, "haru", None), "active", False)
        or getattr(c, "avatar_busy", False)
        or c.maintenance
        or (getattr(c, "caption_session", None) and not c.caption_session.task.done())
    ):
        raise HTTPException(409, "Wait for tasks, speech and maintenance to finish")


@router.get("/state")
async def state(request: Request):
    c = control(request)
    return {
        "version": 1,
        "event_cursor": c.store.last_event(),
        "name": "JuiAI Terminal",
        "providers": [c.store.public_provider(p) for p in c.store.list("provider")],
        "models": c.store.list("model"),
        "roles": c.store.get("roles", "global"),
        "workspace_roles": c.store.list("workspace_roles"),
        "workspaces": c.store.library.list("workspace"),
        "workspace_id": c.store.library.preferences()["workspace_id"],
        "policies": c.store.list("policy"),
        "memories": c.store.library.list("memory"),
        "memory_enabled": c.store.library.preferences()["memory_enabled"],
        "preferences": c.store.list("preferences"),
        "running": list(c.workers),
        "debug_running": list(c.debug_workers),
        "voice_processing_running": c.voice_processing.running,
        "needs_restart": c.uncertain,
        "maintenance": c.maintenance,
        "latest_update": c.store.latest_update(),
    }


@router.get("/events")
async def events(request: Request, after: int = 0):
    c = control(request)
    try:
        after = max(after, int(request.headers.get("last-event-id", "0")))
    except ValueError:
        raise ValueError("Invalid event cursor") from None

    async def stream():
        cursor = after
        heartbeat = 0
        while c.shutdown_handle is None and not await request.is_disconnected():
            rows = c.store.events(cursor)
            for event in rows:
                cursor = event["seq"]
                if event["kind"] in {"run", "update"}:
                    localize = (
                        localize_update if event["kind"] == "update" else localize_error
                    )
                    event = {**event, "data": localize(event["data"])}
                yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            heartbeat += 1
            if heartbeat % 40 == 0:
                yield ": heartbeat\n\n"
            await asyncio.sleep(0.25)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class ConversationInput(BaseModel):
    workspace_id: str | None = None


@router.get("/conversations")
async def conversations(request: Request):
    return control(request).store.list("conversation")


@router.post("/conversations", status_code=201)
async def create_conversation(body: ConversationInput, request: Request):
    return control(request).store.conversation(body.workspace_id)


@router.get("/conversations/{identity}")
async def conversation(identity: str, request: Request):
    c = control(request)
    return {
        **c.store.get("conversation", identity),
        "messages": c.store.messages(identity),
        "runs": [
            localize_error(r)
            for r in c.store.list("run")
            if r["conversation_id"] == identity
        ],
    }


class ConversationChange(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    favorite: bool | None = None


@router.patch("/conversations/{identity}")
async def change_conversation(
    identity: str, body: ConversationChange, request: Request
):
    c = control(request)
    changes = body.model_dump(exclude_none=True)
    if body.title is not None:
        changes["title_is_placeholder"] = False
    return c.store.put(
        "conversation", {**c.store.get("conversation", identity), **changes}
    )


class Selection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=1000)


@router.post("/conversations/delete")
async def delete_conversations(body: Selection, request: Request):
    c = control(request)
    for run in c.store.list("run"):
        if run["conversation_id"] in body.ids and (
            run["id"] in c.workers or run["status"] in {"queued", "running"}
        ):
            raise HTTPException(
                409, "A selected conversation has a running task; nothing was deleted"
            )
    legacy_ids = {
        m["run_id"]
        for m in c.store.list("message")
        if m["conversation_id"] in body.ids
        and m["conversation_id"].startswith("legacy-")
    }
    legacy = getattr(request.app.state, "tasks", None)
    if legacy_ids and hasattr(legacy, "list"):
        existing = {task["id"] for task in legacy.list()}
        if legacy_ids & existing:
            legacy.delete(sorted(legacy_ids & existing))
    with c.store.connect() as db:
        for identity in body.ids:
            if identity.startswith("legacy-"):
                db.execute(
                    "INSERT OR REPLACE INTO objects VALUES('legacy_deleted',?,?)",
                    (identity, json.dumps({"id": identity})),
                )
        for kind in ("message", "run", "conversation"):
            for item in c.store.list(kind):
                cid = item["id"] if kind == "conversation" else item["conversation_id"]
                if cid in body.ids:
                    db.execute(
                        "DELETE FROM objects WHERE kind=? AND id=?", (kind, item["id"])
                    )
        # Deleted content must not remain replayable through the event journal.
        db.execute("DELETE FROM events")
    c.helper_cache.forget(set(body.ids))
    return {"deleted": len(set(body.ids))}


@router.get("/resources")
async def resources(request: Request):
    return await resource_snapshot(control(request))


@router.get("/resources/catalog")
async def resource_catalog():
    return await asyncio.to_thread(workload_catalog)


@router.post("/resources/tasks/{ticket}/cancel")
async def cancel_gpu_task(ticket: str, request: Request):
    return await cancel_ticket(control(request), ticket)


@router.post("/resources/{identity}/release")
async def release_model(identity: str, request: Request):
    c = control(request)
    if identity not in MANAGED_MODELS:
        raise HTTPException(404, "Model not found")
    if identity in c.local_models.loading or identity in getattr(c.gpu_lock, "active", {}).values():
        return {"status": "busy"}
    if c.local_models.retained != identity:
        return {"status": "idle"}
    c.local_models.release(identity)
    return {"status": "releasing"}


@router.post("/models/prepare-specialists")
async def prepare_specialists(request: Request):
    c = control(request)
    return await prepare_cpu(c, c.specialist_runtime)


@router.post("/models/prepare-cohere")
async def prepare_cohere(request: Request):
    c = control(request)
    return await prepare_cpu(c, c.asr_runtime)


@router.post("/models/prepare-firered")
async def prepare_firered(request: Request):
    c = control(request)
    return await prepare_cpu(c, c.firered_runtime)


async def prepare_cpu(c, pool):
    if not pool or not pool.allowed():
        return {"status": "disabled"}
    if c.uncertain or c.shutdown_handle or c.broker.pending or c.gpu_lock.locked():
        return {"status": "busy"}
    try:
        idle(c)
    except HTTPException:
        return {"status": "busy"}
    return {"status": await pool.hint()}


class PreheatInput(BaseModel):
    model_ref: Literal["bonsai", "muse15", "qwen38"]
    typing: bool = False


@router.post("/models/preheat")
async def preheat_model(body: PreheatInput, request: Request):
    c = control(request)
    if body.typing and (body.model_ref != "bonsai"
                        or not c.store.get("preferences", "preheat").get("typing")):
        return {"status": "disabled"}
    try:
        idle(c)
    except HTTPException:
        return {"status": "busy"}
    if c.uncertain or c.shutdown_handle or c.active_stage or c.broker.pending:
        return {"status": "busy"}
    profile = c.store.resolve("main", override=body.model_ref)
    return {"status": await c.local_models.preheat(profile, c.engine)}


class MessageInput(BaseModel):
    prompt: str = Field(min_length=1, max_length=24000)
    mode: Literal["auto", "smart", "chat", "general", "code", "research", "pipeline"] = "auto"
    model_ref: str | None = None
    use_memory: bool = True
    use_search: bool | None = None
    image: str | None = Field(default=None, max_length=4_000_000)
    regenerate_run_id: str | None = None


@router.post("/conversations/{identity}/messages", status_code=202)
async def message(identity: str, body: MessageInput, request: Request):
    if not body.prompt.strip():
        raise ValueError("Message is empty")
    if body.image:
        from base64 import b64decode

        if not re.fullmatch(
            r"data:image/(png|jpeg);base64,[A-Za-z0-9+/=]+", body.image
        ):
            raise ValueError("Only inline PNG/JPEG images are accepted")
        raw = b64decode(body.image.split(",", 1)[1], validate=True)
        if not raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            raise ValueError("Image signature does not match PNG/JPEG")
    c = control(request)
    options = body.model_dump()
    if options["use_search"] is None:
        options["use_search"] = c.store.get("preferences", "search").get("enabled") is True
    return c.submit(identity, **options)


@router.get("/runs/{identity}")
async def run(identity: str, request: Request):
    value = dict(control(request).store.get("run", identity))
    value.pop("profiles", None)
    return localize_error(value)


@router.get("/runs/{identity}/progress")
async def progress(identity: str, request: Request):
    c = control(request)
    meter = c.progress.get(identity)
    if meter:
        return meter.snapshot(c)
    run = c.store.get("run", identity)
    return run.get("timing", {"status": run["status"], "steps": []})


@router.post("/runs/{identity}/cancel")
async def cancel(identity: str, request: Request):
    return localize_error(await control(request).cancel(identity))


class ProviderInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    protocol: Literal["openai", "anthropic", "gemini", "brave", "tavily", "searxng"]
    base_url: str = Field(min_length=1, max_length=1000)
    enabled: bool = True
    api_key: str | None = Field(default=None, max_length=4096)


def provider_record(c, body, identity=None):
    base, local = endpoint(body.base_url, body.protocol)
    old = c.store.get("provider", identity) if identity else {}
    if old.get("protocol", "").startswith("native-") or identity in {
        *MANAGED_MODELS,
        "zonos3",
    }:
        raise ValueError(
            "Built-in local connections are read-only; add a new connection instead"
        )
    identity = identity or uuid.uuid4().hex
    ref = old.get("secret_ref")
    if ref and body.api_key is None and (
        base != old.get("base_url") or body.protocol != old.get("protocol")
    ):
        raise ValueError("Clear or replace the saved key before changing the endpoint or protocol.")
    if body.api_key is not None:
        if any(ch in body.api_key for ch in "\r\n\x00"):
            raise ValueError("Invalid credential")
        ref = "provider-" + uuid.uuid4().hex if body.api_key else None
        if ref:
            c.store.vault.put(ref, body.api_key)
    value = {
        **body.model_dump(exclude={"api_key"}),
        "id": identity,
        "base_url": base,
        "local": local,
        "secret_ref": ref,
    }
    return value


def save_provider(c, body, identity=None):
    value = provider_record(c, body, identity)
    c.store.put("provider", value)
    return c.store.public_provider(value)


@router.post("/providers", status_code=201)
async def add_provider(body: ProviderInput, request: Request):
    return save_provider(control(request), body)


@router.put("/providers/{identity}")
async def edit_provider(identity: str, body: ProviderInput, request: Request):
    return save_provider(control(request), body, identity)


@router.delete("/providers/{identity}")
async def delete_provider(identity: str, request: Request):
    c = control(request)
    if identity in {*MANAGED_MODELS, "fish", "firered", "zonos3"} or any(
        m["provider_id"] == identity for m in c.store.list("model")
    ):
        raise ValueError("Built-in or referenced connections cannot be deleted")
    c.store.remove("provider", identity)
    return {"deleted": True}


class ProbeInput(BaseModel):
    model_ref: str | None = None
    generate: bool = False


@router.post("/providers/{identity}/probe")
async def probe_provider(identity: str, body: ProbeInput, request: Request):
    c = control(request)
    provider = c.store.get("provider", identity)
    model = None
    if body.generate:
        if not body.model_ref:
            raise ValueError("Select a model for the explicit generation test")
        model = c.store.get("model", body.model_ref)
        if model["provider_id"] != identity:
            raise ValueError("Model belongs to another connection")
        model = {**model, "provider": provider}
        if identity not in {"nanbeige", MUSE_ID}:
            async with c.engine.model_session(model):
                pass
    return await c.engine.probe(provider, model)


class ModelInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    provider_id: str
    model_id: str = Field(min_length=1, max_length=300)
    enabled: bool = True
    context: int = Field(default=8192, ge=512, le=2_000_000)
    max_tokens: int = Field(default=2048, ge=1, le=131072)
    temperature: float = Field(default=0.7, ge=0, le=2)
    timeout: int = Field(default=240, ge=5, le=600)
    stream: bool = True
    capabilities: list[Literal["text", "tools", "vision", "asr", "tts"]] = ["text"]
    voice: str = Field(default="alloy", max_length=200)
    speed: float = Field(default=1, ge=0.25, le=4)
    language: str = Field(default="", max_length=30)


def save_model(c, body, identity=None):
    provider = c.store.get("provider", body.provider_id)
    if provider["protocol"].startswith("native-"):
        raise ValueError(
            "Built-in voice runtimes use their existing model configuration. Add a compatible local/API connection for additional voice models"
        )
    if body.max_tokens >= body.context:
        raise ValueError("Maximum output must be less than the context size")
    if "tools" in body.capabilities and "text" not in body.capabilities:
        raise ValueError("Tool calling requires text capability")
    if provider["protocol"] not in {"openai", "native-asr", "native-tts"} and set(
        body.capabilities
    ) & {"asr", "tts"}:
        raise ValueError(
            "Voice API profiles require an OpenAI-compatible audio endpoint"
        )
    if identity in {*MANAGED_MODELS, "firered", "fish"}:
        raise ValueError(
            "Built-in model profiles are read-only; duplicate to customize"
        )
    if identity:
        c.store.get("model", identity)
    return c.store.put(
        "model", {**body.model_dump(), "id": identity or uuid.uuid4().hex}
    )


@router.post("/models", status_code=201)
async def add_model(body: ModelInput, request: Request):
    return save_model(control(request), body)


@router.put("/models/{identity}")
async def edit_model(identity: str, body: ModelInput, request: Request):
    return save_model(control(request), body, identity)


@router.delete("/models/{identity}")
async def delete_model(identity: str, request: Request):
    c = control(request)
    assignments = [c.store.get("roles", "global"), *c.store.list("workspace_roles")]
    if identity in {*MANAGED_MODELS, "firered", "fish"} or any(
        identity in roles.get(group, {}).values()
        for roles in assignments for group in ("bindings", "agents")
    ):
        raise ValueError("Built-in or bound models cannot be deleted")
    c.store.remove("model", identity)
    return {"deleted": True}


class RolesInput(BaseModel):
    bindings: dict[str, str | None]
    agents: dict[str, str | None] = {}


@router.put("/roles")
async def roles(body: RolesInput, request: Request):
    c = control(request)
    if set(body.bindings) - set(ROLES) or set(body.agents) - set(AGENTS):
        raise ValueError("Unknown role or agent")
    value = {"id": "global", "bindings": body.bindings, "agents": body.agents}
    for role in ROLES:
        if body.bindings.get(role) or role in {
            "main",
            "decision",
            "code",
            "reasoning",
            "summary",
        }:
            c.store.resolve(role, value)
    for ref in body.agents.values():
        if ref:
            profile = c.store.resolve("main", value, ref)
            if "tools" not in profile["capabilities"]:
                raise ValueError("Agent overrides require tool capability")
    return c.store.put("roles", value)


class QuickBinding(BaseModel):
    workspace_id: str | None = None
    model_ref: str | None = None
    connection: ProviderInput | None = None
    provider_id: str | None = None
    model_id: str | None = Field(default=None, min_length=1, max_length=300)
    tools: bool = False
    voice: str = Field(default="alloy", max_length=200)


@router.patch("/bindings/{role}")
async def quick_binding(role: str, body: QuickBinding, request: Request):
    c = control(request)
    if role not in (*ROLES, *AGENTS):
        raise ValueError("Unknown role or agent")
    group = "agents" if role in AGENTS else "bindings"
    if body.workspace_id is not None:
        c.store.library.get("workspace", body.workspace_id)
        kind = "workspace_roles"
        try:
            value = c.store.get(kind, body.workspace_id)
        except KeyError:
            value = {"id": body.workspace_id, "bindings": {}, "agents": {}}
    else:
        kind = "roles"
        value = c.store.get(kind, "global")
    refs = value.setdefault(group, {})
    needed = role if role in {"asr", "tts", "vision"} else "text"
    if body.model_id is None:
        if body.connection is not None or body.provider_id is not None:
            raise ValueError("Model ID is required")
        if body.model_ref:
            profile = c.store.resolve(needed, override=body.model_ref)
            if role in AGENTS and "tools" not in profile["capabilities"]:
                raise ValueError("Agent overrides require tool capability")
            refs[role] = body.model_ref
        elif kind == "roles" and role == "main":
            raise ValueError("Select a main model")
        else:
            refs.pop(role, None)
        return c.store.put(kind, value)

    if body.model_ref or bool(body.connection) == bool(body.provider_id) or not body.model_id.strip():
        raise ValueError("Specify one connection and a model ID")
    provider = body.connection.model_dump(exclude={"api_key"}) if body.connection else c.store.get("provider", body.provider_id)
    if not provider["enabled"] or provider["protocol"] not in {"openai", "anthropic", "gemini"}:
        raise ValueError("Select an enabled model connection")
    if needed in {"asr", "tts"} and provider["protocol"] != "openai":
        raise ValueError("Voice API profiles require an OpenAI-compatible audio endpoint")
    capabilities = [needed]
    if needed == "text" and (role in AGENTS or body.tools):
        capabilities.append("tools")
    if needed == "vision":
        capabilities.append("text")
    # Commit the connection, profile and assignment together. The secret stays in the vault.
    new_provider = provider_record(c, body.connection) if body.connection else None
    profile = ModelInput(name=body.model_id.strip()[:100], model_id=body.model_id.strip(),
                         provider_id=new_provider["id"] if new_provider else body.provider_id,
                         capabilities=capabilities, voice=body.voice)
    refs[role] = uuid.uuid4().hex
    records = [("model", {**profile.model_dump(), "id": refs[role]}), (kind, value)]
    if new_provider:
        records.append(("provider", new_provider))
    try:
        with c.store.connect() as db:
            for category, record in records:
                record["updated"] = datetime.now(UTC).isoformat()
                db.execute("INSERT OR REPLACE INTO objects VALUES(?,?,?)",
                           (category, record["id"], json.dumps(record, ensure_ascii=False)))
    except Exception:
        if new_provider and new_provider.get("secret_ref") and hasattr(c.store.vault, "path"):
            c.store.vault.path(new_provider["secret_ref"]).unlink(missing_ok=True)
        raise
    return value


class MainRoleInput(BaseModel):
    model_ref: str = Field(min_length=1, max_length=100)


@router.patch("/roles/main")
async def main_role(body: MainRoleInput, request: Request):
    c = control(request)
    value = c.store.get("roles", "global")
    value["bindings"]["main"] = body.model_ref
    c.store.resolve("main", value)
    return c.store.put("roles", value)


class PolicyInput(BaseModel):
    allow_cloud_context: bool = False
    allow_cloud_audio: bool = False


@router.put("/workspaces/{identity}/policy")
async def policy(identity: str, body: PolicyInput, request: Request):
    c = control(request)
    c.store.library.get("workspace", identity)
    return c.store.put("policy", {"id": identity, **body.model_dump()})


class PreferenceInput(BaseModel):
    values: dict


@router.put("/preferences/{identity}")
async def preferences(identity: str, body: PreferenceInput, request: Request):
    c = control(request)
    allowed = {
        "resources": WORKLOADS | {"game_priority"},
        "preheat": {"typing", *c.cpu_pools},
        "routing": {"performance"},
        "retention": set(MANAGED_MODELS),
        "tools": {"workspace", "git", "desktop", "commands", "skip_bounded_approval"},
        "updates": {"automatic"},
        "search": {"enabled", "provider_id", "language", "region", "count"},
        "voice": {"language", "voice", "speed", "auto_speak", "recognition"},
    }
    if identity not in allowed or set(body.values) - allowed[identity]:
        raise ValueError("Unknown preference")
    value = {**c.store.get("preferences", identity), **body.values}
    if identity == "routing" and value["performance"] not in ("fast", "balanced", "quality"):
        raise ValueError("Invalid routing preference")
    if identity == "resources":
        if any(not isinstance(v, bool) for v in body.values.values()):
            raise ValueError("Tool switches must be boolean")
        gate = c.gpu_lock
        if not hasattr(gate, "configure"):
            raise HTTPException(409, "Resource status unavailable")
        saved = c.store.put("preferences", value)
        gate.configure(saved)
        for pool in c.cpu_pools.values():
            if pool and not pool.allowed():
                await pool.clear()
        if gate.game_priority and c.local_models.retained:
            c.local_models.release(c.local_models.retained)
        if (gate.game_priority or "zonos" in gate.disabled) and c.zonos.owned and not gate.locked():
            async with gate.claim("service-stop"):
                await c.zonos.close()
        return saved
    if identity == "retention":
        if any(v not in ("adaptive", "quick", "keep") for v in body.values.values()):
            raise ValueError("Invalid retention policy")
        saved = c.store.put("preferences", value)
        c.local_models.set_retention(saved)
        return saved
    if identity in {"tools", "updates", "preheat"} and any(
        not isinstance(value[k], bool) for k in allowed[identity]
    ):
        raise ValueError("Tool switches must be boolean")
    if identity == "preheat":
        saved = c.store.put("preferences", value)
        for key, pool in c.cpu_pools.items():
            if pool:
                pool.enabled = saved[key]
                if not pool.enabled:
                    await pool.clear()
        return saved
    if identity == "search":
        if not isinstance(value["enabled"], bool) or not 1 <= int(value["count"]) <= 10:
            raise ValueError("Invalid search configuration")
        if value["enabled"] and c.store.get("provider", value["provider_id"])[
            "protocol"
        ] not in {"brave", "tavily", "searxng"}:
            raise ValueError("Select a search connection")
    if identity == "voice" and (not isinstance(value.get("recognition", "bound"), str)
                                or value.get("recognition", "bound") not in recognition.MODES):
        raise ValueError("Invalid recognition mode")
    if identity == "voice" and not 0.25 <= float(value["speed"]) <= 4:
        raise ValueError("Invalid speech speed")
    return c.store.put("preferences", value)


class SearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=500)


@router.post("/search/test")
async def search_test(body: SearchInput, request: Request):
    c = control(request)
    return await search(c.store, body.query, c.store.get("preferences", "search"))


@router.get("/approvals")
async def approvals(request: Request):
    return control(request).store.list("approval")[-200:]


class DecisionInput(BaseModel):
    accept: bool


@router.post("/approvals/{identity}/decision")
async def approval_decision(identity: str, body: DecisionInput, request: Request):
    return control(request).broker.decide(identity, body.accept)


@router.get("/services")
async def services(request: Request):
    c = control(request)
    # Rapid navigation must not start a new set of probes while one is in flight.
    task = getattr(c, "service_overview_task", None)
    if task is None or task.done():
        c.service_overview_task = task = asyncio.create_task(_service_overview(c))
    return await asyncio.shield(task)


async def _service_overview(c):
    settings = load_settings()
    from update_tools import installed_versions
    has_zonos = any(p["id"] == "zonos3" for p in c.store.list("provider"))

    async def zonos_health():
        try:
            return (await asyncio.wait_for(c.zonos.ready(), 3), False) if has_zonos else (False, False)
        except (TimeoutError, httpx.TimeoutException):
            return False, True
        except (httpx.HTTPError, ValueError, KeyError):
            return False, False

    health, versions, (zonos_ready, zonos_timeout) = await asyncio.gather(
        c.adapters.health(include_model=False),
        asyncio.to_thread(installed_versions, settings, git_timeout=1.5),
        zonos_health(),
    )
    roles = c.store.roles_for(c.store.library.preferences()["workspace_id"])
    result = [
        {
            "id": name,
            "ready": health.get(name, {}).get("ready", False),
            "timed_out": health.get(name, {}).get("timed_out", False),
            "owned": name in c.runtime.instances,
            "path": settings["executables"][name],
            "version": versions.get(name, versions.get("hermes_commit", "unknown")),
            "model_ref": roles.get("agents", {}).get(name),
        }
        for name in AGENTS
    ]
    if has_zonos:
        from .zonos import executable
        result.append(
            {
                "id": "zonos3",
                "ready": zonos_ready,
                "timed_out": zonos_timeout,
                "owned": c.zonos.owned,
                "path": str(executable()),
                "version": "ZONOS3-Mini / 96d9e0ec",
                "model_ref": None,
            }
        )
    return result


class ServiceInput(BaseModel):
    action: Literal["start", "stop", "restart"]


@router.post("/services/{identity}")
async def service(identity: str, body: ServiceInput, request: Request):
    c = control(request)
    idle(c)
    if identity == "zonos3":
        async with slot(c.gpu_lock, "service-stop" if body.action == "stop" else "zonos"):
            if body.action in {"stop", "restart"}:
                await c.zonos.close()
            if body.action in {"start", "restart"}:
                await c.zonos.ensure()
        return {"owned": c.zonos.owned}
    if identity not in AGENTS:
        raise ValueError("Unknown managed service")
    if body.action in {"stop", "restart"}:
        await c.runtime.stop(identity)
    if body.action in {"start", "restart"}:
        roles = c.store.roles_for(c.store.library.preferences()["workspace_id"])
        profile = c.store.resolve(
            {"openclaw": "main", "opencode": "code", "hermes": "reasoning"}[identity],
            roles,
            roles.get("agents", {}).get(identity),
        )
        await c.runtime.ensure(identity, profile)
    if not c.runtime.instances:
        c.uncertain = False
    return {"owned": identity in c.runtime.instances}


@router.get("/logs/{identity}")
async def logs(identity: str, request: Request):
    if identity not in {*AGENTS, "updates", "workbench", "zonos3"}:
        raise ValueError("Unknown log")
    name = "updates.log" if identity == "updates" else identity + ".stderr.log"
    path = ROOT / "12_Logs/Workbench" / name
    if not path.exists():
        return {"text": ""}
    with path.open("rb") as source:
        source.seek(max(0, path.stat().st_size - 16000))
        text = source.read().decode("utf-8", errors="replace")
    c = control(request)
    for token in [
        *load_secrets().values(),
        *c.runtime.tokens.values(),
        c.store.desktop_token(),
    ]:
        if isinstance(token, str) and token:
            text = text.replace(token, "[redacted]")
    for provider in c.store.list("provider"):
        if provider.get("secret_ref"):
            key = c.store.key(provider)
            if key:
                text = text.replace(key, "[redacted]")
    return {"text": text}


@router.get("/diagnostics")
async def diagnostics(request: Request):
    c = control(request)
    return {
        "version": 1,
        "name": "JuiAI Terminal",
        "needs_restart": c.uncertain,
        "running_count": len(c.workers),
        "conversation_count": len(c.store.list("conversation")),
        "models": [
            {k: m.get(k) for k in ("name", "model_id", "capabilities", "enabled")}
            for m in c.store.list("model")
        ],
        "approvals": [
            {k: a[k] for k in ("action", "agent", "status")}
            for a in c.store.list("approval")[-50:]
        ],
    }


@router.get("/configuration/export")
async def export_configuration(request: Request):
    c = control(request)
    return {
        "version": 1,
        "providers": [
            {k: v for k, v in c.store.public_provider(p).items() if k != "has_key"}
            for p in c.store.list("provider")
        ],
        "models": c.store.list("model"),
        "roles": c.store.get("roles", "global"),
        "preferences": c.store.list("preferences"),
    }


class SpeechInput(BaseModel):
    local_only: bool = False
    text: str = Field(min_length=1, max_length=600)
    workspace_id: str = "default"
    source_run_id: str | None = None


@router.get("/voice/history")
async def recognition_history(request: Request, workspace_id: str = "default"):
    c = control(request)
    c.store.library.get("workspace", workspace_id)
    return [entry for workspace, entry in c.voice_history if workspace == workspace_id]


@router.post("/voice/prepare")
async def prepare_recognition(request: Request, workspace_id: str = "default"):
    c = control(request)
    c.store.library.get("workspace", workspace_id)
    profile, _ = await recognition.route(c, workspace_id, 0)
    if not recognition.native(profile):
        return {"status": "disabled"}
    pool = c.firered_runtime if profile["id"] == "firered" else c.asr_runtime
    return await prepare_cpu(c, pool)


@router.post("/voice/transcribe")
async def transcribe(request: Request, workspace_id: str = "default"):
    c = control(request)
    audio = bytearray()
    async for chunk in request.stream():
        audio.extend(chunk)
        if len(audio) > 2_000_000:
            raise HTTPException(413, "Recording exceeds the limit")
    seconds = len(request.app.state.voice.validate_audio(bytes(audio))) / 16000
    c.store.library.get("workspace", workspace_id)
    worker = asyncio.current_task()
    c.voice_workers.add(worker)
    try:
        profile, reason = await recognition.route(c, workspace_id, seconds)
        cloud_guard(profile, False, c.store.policy(workspace_id), audio=True)
        if recognition.native(profile):
            other = c.asr_runtime if profile["id"] == "firered" else c.firered_runtime
            if other and other.spare:
                await other.clear()
        return await recognition.run(
            c, workspace_id, profile, reason, seconds,
            lambda: voice_transcribe(c, request.app.state.voice, profile, bytes(audio)),
        )
    finally:
        c.voice_workers.discard(worker)


@router.post("/voice/speak")
async def speak(body: SpeechInput, request: Request):
    c = control(request)
    c.store.library.get("workspace", body.workspace_id)
    profile = c.store.resolve("tts", c.store.roles_for(body.workspace_id))
    if body.local_only and not profile["provider"].get("local"):
        raise ValueError("Avatar speech needs a local voice.")
    sensitive = False
    if body.source_run_id:
        source = c.store.get("run", body.source_run_id)
        if source["workspace_id"] != body.workspace_id:
            raise ValueError("Speech source belongs to another workspace")
        sensitive = source["sensitive"]
    cloud_guard(profile, sensitive, c.store.policy(body.workspace_id), audio=True)

    async def generate():
        return await voice_synthesize(c, request.app.state.voice, profile, body.text)

    worker = asyncio.create_task(generate())
    c.voice_workers.add(worker)
    request.app.state.speech.add(worker)
    worker.add_done_callback(c.voice_workers.discard)
    worker.add_done_callback(request.app.state.speech.discard)
    return Response(await asyncio.shield(worker), media_type="audio/wav")


class UpdateInput(BaseModel):
    stop_owned: bool = False


async def update_job(c, identity, apply, automatic=False):
    value = {"id": identity, "status": "running", "apply": apply, "tools": {}, "automatic": automatic}

    def publish():
        value["updated"] = c.store.put("update", value)["updated"]
        c.emit("update", **value)

    try:
        publish()
        process = await asyncio.create_subprocess_exec(
            str(router_python()), str(APP / "update_tools.py"), "--events",
            *(["--apply"] if apply else []),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        report = {}
        async for line in process.stdout:
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(event, dict) or not isinstance(event.get("data"), dict):
                continue
            if event.get("kind") == "progress":
                value["tools"] = event["data"]
                publish()
            elif event.get("kind") == "result":
                report = event["data"]
        code = await process.wait()
        value["result"] = report
        if code == 2:
            value.update(status="deferred", error="Another update/check is already running; nothing was repeated")
        elif code or not report or report.get("failed"):
            value.update(status="failed", error="Update command failed; inspect the update log")
        else:
            value["status"] = "deferred" if report.get("deferred") else "completed"
        publish()
    except Exception as error:  # noqa: BLE001 -- never leave a failed worker displayed as running.
        value.update(status="failed", error=type(error).__name__)
        publish()
    finally:
        c.maintenance = False


async def begin_update(c, apply=False, stop_owned=False, *, automatic=False):
    if c.shutdown_handle or c.maintenance or (c.update_worker and not c.update_worker.done()):
        raise HTTPException(409, "Another update/check is already running; nothing was repeated")
    if apply or automatic:
        idle(c)
    # Only installation takes the maintenance gate. A version lookup never disables chat.
    c.maintenance = apply
    try:
        if apply and c.runtime.instances:
            if not stop_owned:
                raise ValueError(
                    "Confirm stopping this application's idle Agent services before updating"
                )
            await c.runtime.close()
        identity = uuid.uuid4().hex
        c.store.put("update", {"id": identity, "status": "queued", "apply": apply})
        c.update_worker = asyncio.create_task(update_job(c, identity, apply, automatic))
        return {"id": identity, "status": "queued"}
    except BaseException:
        c.maintenance = False
        raise


async def check_if_due(c):
    if not c.store.get("preferences", "updates").get("automatic"):
        return
    previous = c.store.latest_update()
    if previous and previous.get("updated"):
        then = datetime.fromisoformat(previous["updated"])
        interval = timedelta(hours=24 if previous["status"] == "completed" else 1)
        if timedelta(0) <= datetime.now(UTC) - then < interval:
            return
    return await begin_update(c, automatic=True)


async def automatic_updates(c):
    await asyncio.sleep(15)
    while not c.shutdown_handle:
        try:
            await check_if_due(c)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
        await asyncio.sleep(900)


@router.post("/updates/check", status_code=202)
async def check_updates(request: Request):
    return await begin_update(control(request))


@router.post("/updates/apply", status_code=202)
async def apply_updates(body: UpdateInput, request: Request):
    return await begin_update(control(request), True, body.stop_owned)


@router.get("/updates")
async def updates(request: Request):
    return [
        localize_update(item) for item in control(request).store.list("update")[-20:]
    ]


@router.get("/updates/targets")
async def update_targets():
    from .update_targets import LAYOUT, target

    executable = load_settings()["executables"]
    return [target(name, executable) for name in LAYOUT]


def agent_identity(request):
    c = control(request)
    value = request.headers.get("authorization", "").removeprefix("Bearer ")
    for agent, token in c.runtime.tokens.items():
        if hmac.compare_digest(value, token):
            return agent
    raise HTTPException(401, "Invalid agent credential")


class ToolInput(BaseModel):
    action: str
    arguments: dict = {}


@internal.post("/tools")
async def tool(body: ToolInput, request: Request):
    return await control(request).broker.call(
        agent_identity(request), body.action, body.arguments
    )


@internal.get("/model/v1/models")
async def gateway_models(request: Request):
    agent_identity(request)
    return {
        "object": "list",
        "data": [
            {"id": load_settings()["model"]["id"], "object": "model", "owned_by": "jui"}
        ],
    }


@internal.post("/model/v1/chat/completions")
async def gateway(request: Request):
    c = control(request)
    agent = agent_identity(request)
    _, run = c.broker.context(agent)
    profile = run["profiles"][agent]
    cloud_guard(profile, run["sensitive"], run["policy"])
    body = await request.json()
    messages = body.get("messages")
    if not isinstance(messages, list) or len(json.dumps(messages)) > 2_000_000:
        raise ValueError("Invalid model messages")

    async def generate():
        async with c.engine.model_session(profile):
            response = await c.engine.completion(
                profile,
                messages,
                stream=bool(body.get("stream")),
                tools=body.get("tools"),
                tool_choice=body.get("tool_choice"),
            )
            if body.get("stream"):
                try:
                    async for chunk in response:
                        value = chunk.model_dump(exclude_none=True)
                        for choice in value.get("choices", []):
                            choice.get("delta", {}).pop("reasoning_content", None)
                        yield "data: " + json.dumps(value) + "\n\n"
                    yield "data: [DONE]\n\n"
                finally:
                    close = getattr(response, "aclose", None)
                    if close:
                        await close()
            else:
                value = response.model_dump(exclude_none=True)
                for choice in value.get("choices", []):
                    choice.get("message", {}).pop("reasoning_content", None)
                yield json.dumps(value)

    if body.get("stream"):
        return StreamingResponse(generate(), media_type="text/event-stream")
    async for value in generate():
        return Response(value, media_type="application/json")
