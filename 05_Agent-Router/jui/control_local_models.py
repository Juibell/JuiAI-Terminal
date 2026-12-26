"""Lifecycle of optional local llama.cpp chat runtimes."""

import asyncio
import ctypes
import json
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

import httpx

from .config import ROOT, load_secrets, load_settings
from .gpu_scheduler import GpuScheduler, track_worker

# Keep the persisted profile key: existing task history and role bindings reference it.
QWEN_ID = "qwen38"
QWEN_NAME = "Qwen4-35B-A3B Uncensored Q8_0"
QWEN_ALIAS = "jui-qwen4-35b-a3b"
QWEN_BASE = "http://127.0.0.1:8086/v1"
QWEN_CONTEXT = 4096
MUSE_ID = "muse15"
MUSE_ALIAS = "jui-muse-glimmer-1.5-30b"
MUSE_BASE = "http://127.0.0.1:8087/v1"
MUSE_CONTEXT = 8192
MUSE_DIR = ROOT / "02_Models/Muse-Glimmer-1.5-30B"
MUSE_FILES = {
    MUSE_DIR / "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf": 15686273440,
    MUSE_DIR / "mmproj-Muse-Glimmer-1.5-30B-INT4.gguf": 1664293760,
}
MANAGED_MODELS = {
    MUSE_ID: ("Start-MuseGlimmer.ps1", "Muse-Glimmer-1.5"),
    "bonsai": ("Start-Bonsai2.ps1", "Bonsai2-Main"),
    QWEN_ID: ("Start-Qwen4.ps1", "Qwen4-35B-A3B"),
}


def muse_ready():
    try:
        return (
            all(path.stat().st_size == size for path, size in MUSE_FILES.items())
            and (ROOT / "02_Models/Runtimes/llama-b13562-cuda13.5/llama-server.exe").is_file()
            and (ROOT / MANAGED_MODELS[MUSE_ID][0]).is_file()
            and (ROOT / "Start-LocalGGUF.ps1").is_file()
        )
    except OSError:
        return False


def configured_model(identity):
    if identity == MUSE_ID:
        return {"base_url": MUSE_BASE, "id": MUSE_ALIAS, "context": MUSE_CONTEXT}
    if identity == QWEN_ID:
        return {"base_url": QWEN_BASE, "id": QWEN_ALIAS, "context": QWEN_CONTEXT}
    return load_settings()["model"]


def managed_model(profile):
    identity = profile["provider"].get("id")
    if identity not in MANAGED_MODELS:
        return None
    expected = configured_model(identity)
    if (profile["model_id"] == expected["id"]
            and profile["provider"].get("base_url") == expected["base_url"]):
        return identity
    return None


def _listeners():
    """A refused loopback connect on Windows can take ~2s. Never cache this snapshot."""
    if sys.platform != "win32":
        return None
    try:
        get_table = ctypes.windll.iphlpapi.GetExtendedTcpTable
        size = ctypes.c_uint32(16384)
        for _ in range(3):
            if not 4 <= size.value <= 16 * 1024 * 1024:
                return None
            words = (ctypes.c_uint32 * ((size.value + 3) // 4))()
            # TCP_TABLE_OWNER_PID_LISTENER: six DWORDs per IPv4 listener.
            result = get_table(words, ctypes.byref(size), False, socket.AF_INET, 3, 0)
            if result == 122:  # ERROR_INSUFFICIENT_BUFFER: size now holds the required bytes.
                continue
            if result or 1 + words[0] * 6 > len(words):
                return None
            return {
                (socket.ntohs(words[i + 2] & 0xffff), words[i + 5])
                for i in range(1, 1 + words[0] * 6, 6)
                if words[i] == 2  # MIB_TCP_STATE_LISTEN
            }
    except (AttributeError, OSError):
        pass
    return None  # Fall back to the normal HTTP check if the snapshot failed.


def _listening_ports():
    listeners = _listeners()
    return None if listeners is None else {port for port, _ in listeners}


def _absent(url, ports):
    endpoint = urlsplit(url)
    return (ports is not None and endpoint.hostname == "127.0.0.1"
            and endpoint.port is not None and endpoint.port not in ports)


async def wait_for_model_sleep(exclude=None):
    """Wait for loaded chat weights to leave the shared GPU without waking them."""
    pending = {
        identity: configured_model(identity)["base_url"].removesuffix("/v1") + "/props"
        for identity in MANAGED_MODELS
        if identity != exclude
    }
    ports = await asyncio.to_thread(_listening_ports)
    pending = {key: url for key, url in pending.items() if not _absent(url, ports)}
    if not pending:
        return
    headers = {"Authorization": "Bearer " + load_secrets()["model_key"]}
    deadline = time.monotonic() + 65
    async with httpx.AsyncClient(
        timeout=5, trust_env=False, follow_redirects=False
    ) as client:
        while pending:
            for identity, url in list(pending.items()):
                try:
                    response = await client.get(url, headers=headers)
                    response.raise_for_status()
                    if response.json().get("is_sleeping") is not True:
                        continue
                except httpx.ConnectError:
                    pass  # A stopped service is already out of GPU memory.
                pending.pop(identity)
            if not pending:
                return
            if time.monotonic() >= deadline:
                raise ValueError(
                    "A local chat model has not released GPU memory. Wait for its current work to finish and try again."
                )
            await asyncio.sleep(1)


class ManagedModels:
    def __init__(self, store, zonos, gate=None):
        self.store = store
        self.zonos = zonos
        self.gate = gate
        self.started = {}
        self.keep_task = None
        self.retained = None
        self.releasing = {}
        self.retention = {}
        self.loading = set()
        self.load_ms = {}
        self.last_use = None

    def owns(self, identity, listeners):
        pid = self.started.get(identity)
        port = urlsplit(configured_model(identity)["base_url"]).port
        return bool(pid and listeners and {p for n, p in listeners if n == port} == {pid})

    def release(self, identity):
        # Only stop renewing the idle lease. The server handles unloading when safe.
        if self.retained == identity:
            if self.keep_task:
                self.keep_task.cancel()
            self.retained = None
            self.releasing[identity] = time.monotonic() + 12

    def set_retention(self, settings):
        current = self.retained
        changed = current and self.retention.get(current) != settings.get(current)
        self.retention = settings
        if changed and self.keep_task and not self.keep_task.done():
            self.used(current, preheat=True)

    def used(self, identity, *, preheat=False):
        if not isinstance(self.gate, GpuScheduler) or identity not in self.started:
            return
        now = time.monotonic()
        recent = self.last_use and self.last_use[0] == identity and now - self.last_use[1] < 90
        if not preheat:
            self.last_use = identity, now
        if self.retained:
            self.release(self.retained)
        self.releasing.pop(identity, None)
        policy = self.retention.get(identity, "adaptive")
        if policy == "quick" or self.gate.game_priority or self.gate.queue:
            return
        # Even a pinned model yields to foreground work and memory pressure.
        duration = 56 if recent and identity == "bonsai" else 24
        if policy == "adaptive" and self.gate.memory:
            headroom = self.gate.memory[1] - self.gate.reserve
            if headroom < 1024:
                return
            if headroom < 2048:
                duration = 14
            elif recent and headroom >= 4096:
                duration = 75
        deadline = float("inf") if policy == "keep" else now + duration
        self.retained = identity
        self.keep_task = asyncio.create_task(self._keep(identity, deadline))

    async def _keep(self, identity, deadline):
        try:
            while time.monotonic() + 8 < deadline:
                await asyncio.sleep(4)
                if time.monotonic() >= deadline or self.gate.locked():
                    return
                async with self.gate.claim(identity, opportunistic=True) as allowed:
                    if (not allowed or not self.gate.memory
                            or self.gate.memory[1] < self.gate.reserve + 1024
                            or not await self.resident(identity) or self.gate.queue):
                        return
                    # A slot query resets the native idle timer without generating tokens.
                    # Never refresh an already sleeping or externally launched server.
                    url = configured_model(identity)["base_url"].removesuffix("/v1")
                    headers = {"Authorization": "Bearer " + load_secrets()["model_key"]}
                    async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
                        response = await client.get(url + "/slots", headers=headers)
                        response.raise_for_status()
        except (OSError, httpx.HTTPError, ValueError, KeyError):
            return  # Keeping a runtime warm is optional; let native sleep take over.
        finally:
            if asyncio.current_task() is self.keep_task:
                self.retained = None

    def can_preheat(self, profile):
        identity = managed_model(profile)
        return bool(isinstance(self.gate, GpuScheduler) and identity in MANAGED_MODELS
                    and profile["provider"].get("local") and profile.get("id") == identity
                    and profile["provider"].get("secret_ref") == "builtin-model"
                    and profile["provider"].get("protocol") == "openai"
                    and profile["provider"].get("base_url") in {
                        "http://127.0.0.1:8085/v1", MUSE_BASE, QWEN_BASE,
                    })

    async def preheat(self, profile, engine):
        if not self.can_preheat(profile):
            return "unsupported"
        identity = profile["id"]
        if self.gate.game_priority:
            return "game_priority"
        if self.zonos.owned or self.gate.locked():
            return "busy"
        async with self.gate.claim(identity, opportunistic=True) as allowed:
            if not allowed:
                return "busy"
            listeners = await asyncio.to_thread(_listeners)
            if listeners is None:
                return "busy"
            ports = {port for port, _ in listeners}
            for key in MANAGED_MODELS:
                if not _absent(configured_model(key)["base_url"], ports):
                    if not self.owns(key, listeners):
                        return "busy"
                    if key != identity and await self.sleeping(key) is not True:
                        return "busy"
            if self.gate.queue:
                return "busy"
            if self.owns(identity, listeners):
                sleeping = await self.sleeping(identity)
                if sleeping is None:
                    return "busy"
                if sleeping:
                    # Wake only a known, owned service. No draft content is sent.
                    url = profile["provider"]["base_url"].removesuffix("/v1")
                    headers = {"Authorization": "Bearer " + self.store.key(profile["provider"])}
                    self.loading.add(identity)
                    start = time.monotonic()
                    try:
                        async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
                            response = await client.post(url + "/tokenize", json={"content": " "}, headers=headers)
                            response.raise_for_status()
                        self.load_ms[identity] = round((time.monotonic() - start) * 1000)
                    finally:
                        self.loading.discard(identity)
                await engine.load_transport()
            else:
                await engine.prepare_local(self.ensure(profile))
            if not await self.resident(identity):
                return "busy"
            self.used(identity, preheat=True)
            return "ready"

    async def resident(self, identity):
        if identity == "zonos":
            return self.zonos.owned
        if identity not in self.started or not self.owns(identity, await asyncio.to_thread(_listeners)):
            return False
        return await self.sleeping(identity) is False

    async def sleeping(self, identity):
        # /props reports sleep state without waking the model.
        url = configured_model(identity)["base_url"].removesuffix("/v1") + "/props"
        headers = {"Authorization": "Bearer " + load_secrets()["model_key"]}
        try:
            async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                props = response.json()
                if isinstance(props, dict) and isinstance(props.get("is_sleeping"), bool):
                    return props["is_sleeping"]
        except (httpx.HTTPError, ValueError):
            pass
        return None

    async def ensure(self, profile):
        identity = managed_model(profile)
        if identity is None:
            return
        await self.zonos.close()
        await wait_for_model_sleep(exclude=identity)
        provider = profile["provider"]
        url = provider["base_url"] + "/models"
        if not _absent(url, await asyncio.to_thread(_listening_ports)):
            headers = {"Authorization": "Bearer " + self.store.key(provider)}
            async with httpx.AsyncClient(
                timeout=5, trust_env=False, follow_redirects=False
            ) as client:
                try:
                    response = await client.get(url, headers=headers)
                except httpx.ConnectError:
                    pass
                else:
                    response.raise_for_status()
                    if not any(
                        item.get("id") == profile["model_id"]
                        for item in response.json().get("data", [])
                    ):
                        raise ValueError(
                            "The configured local port is serving a different model"
                        )
                    if identity in self.started and self.owns(identity, await asyncio.to_thread(_listeners)):
                        track_worker(self.started[identity])
                    return

        # If the caller cancels during startup, finish recording ownership before
        # allowing other GPU work or shutdown to proceed.
        start = asyncio.create_task(self.start(identity))
        try:
            await asyncio.shield(start)
        except asyncio.CancelledError:
            await asyncio.gather(start, return_exceptions=True)
            raise

    async def start(self, identity):
        self.loading.add(identity)
        start = time.monotonic()
        try:
            output = await self.launch(identity, "Start")
            if output.get("StartedNew"):
                self.started[identity] = output["Pid"]
                track_worker(output["Pid"])
                self.load_ms[identity] = round((time.monotonic() - start) * 1000)
        finally:
            self.loading.discard(identity)

    async def launch(self, identity, action):
        script, _ = MANAGED_MODELS[identity]
        if not (ROOT / script).is_file():
            raise ValueError(
                "Start the model server separately or add your provider under Models & Connections."
            )
        logs = ROOT / "12_Logs/Workbench"
        logs.mkdir(parents=True, exist_ok=True)
        name = "launch" if action == "Start" else "stop"
        result_path = logs / f"{identity}-{name}.json"
        with (
            result_path.open("wb") as output,
            (logs / f"{identity}-{name}.stderr.log").open("wb") as errors,
        ):
            process = await asyncio.create_subprocess_exec(
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ROOT / script),
                "-Action",
                action,
                "-AsJson",
                *(["-Managed"] if isinstance(self.gate, GpuScheduler) else []),
                stdout=output,
                stderr=errors,
                stdin=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            await (
                process.wait()
            )  # Each launcher's readiness and stop operations are bounded.
        if process.returncode:
            label = MANAGED_MODELS[identity][1]
            raise ValueError(
                f"{label} could not {action.lower()}. See {identity}-{name}.stderr.log in 12_Logs/Workbench."
            )
        if action == "Start":
            return json.loads(result_path.read_text(encoding="utf-8-sig"))
        return {}

    async def close(self):
        if self.keep_task:
            self.keep_task.cancel()
            await asyncio.gather(self.keep_task, return_exceptions=True)
            self.keep_task = None
        for identity, pid in list(self.started.items()):
            _, directory = MANAGED_MODELS[identity]
            path = ROOT / "12_Logs" / directory / "process.json"
            try:
                record = json.loads(path.read_text(encoding="utf-8-sig"))
            except FileNotFoundError:
                continue
            if record.get("Running") and record.get("Pid") == pid:
                # The launcher also verifies the recorded executable and creation time.
                await self.launch(identity, "Stop")
            self.started.pop(identity)
