"""One resumable, integrity-checked download at a time. No inference or remote code."""

import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import quote

import httpx

from .catalog import CATALOG, MODELS, STATE

LOCK = json.loads(Path(__file__).with_name("models.lock.json").read_text("utf-8"))
RESERVE = 10 * 1024**3
ACTIVE = {"queued", "loading", "checking", "retry", "pausing"}


class Problem(Exception):
    pass


def path_in(root, name):
    dest = root / name
    if (
        not name
        or not re.fullmatch(r"[A-Za-z0-9_./-]+", name)
        or any(not s or s.startswith(".") or s.endswith(".") for s in name.split("/"))
        or dest.is_absolute()
        and not dest.is_relative_to(root)
    ):
        raise Problem("unsafe")
    for part in (dest, *dest.parents):
        if part.is_symlink() or part.is_junction():
            raise Problem("unsafe")
        if part == root:
            break
    if not dest.resolve().is_relative_to(root.resolve()):
        raise Problem("unsafe")
    if dest.exists() and (not dest.is_file() or dest.stat().st_nlink > 1):
        raise Problem("conflict")
    return dest


def manifest(key):
    spec, pack = CATALOG[key], LOCK[key]
    if pack["repo"] != spec.repo or not re.fullmatch("[0-9a-f]{40}", pack["rev"]):
        raise Problem("manifest")
    for name, (size, digest) in pack["files"].items():
        if (
            not isinstance(size, int)
            or size < 0
            or not re.fullmatch("[0-9a-f]{40}([0-9a-f]{24})?", digest)
        ):
            raise Problem("manifest")
        yield name, size, digest


def file_hash(path, size, digest, stop):
    h = hashlib.sha256() if len(digest) == 64 else hashlib.sha1(b"blob %d\0" % size)
    with path.open("rb") as stream:
        while data := stream.read(4 * 1024**2):
            if stop.is_set():
                raise Problem("paused")
            h.update(data)
    return h.hexdigest()


def fetch(client, url, tmp, size, stop, report, token=None):
    pos = tmp.stat().st_size if tmp.exists() else 0
    if pos > size:
        raise Problem("conflict")
    if pos == size:
        if not tmp.exists():
            tmp.touch(exist_ok=False)
        return
    headers = {"Accept-Encoding": "identity"}
    if pos:
        headers["Range"] = f"bytes={pos}-{size - 1}"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # Do not send credentials to the CDN, or follow redirects outside the HF download network.
    for _ in range(7):
        if stop.is_set():
            raise Problem("paused")
        with client.stream("GET", url, headers=headers, follow_redirects=False) as resp:
            if resp.is_redirect:
                nxt = resp.url.join(resp.headers["location"])
                if (
                    nxt.scheme != "https"
                    or nxt.port not in (443, None)
                    or nxt.userinfo
                    or not (
                        nxt.host == "huggingface.co"
                        or nxt.host.endswith(
                            (".hf.co", ".huggingface.co", ".xethub.hf.co")
                        )
                    )
                ):
                    raise Problem("redirect")
                if nxt.host != "huggingface.co":
                    headers.pop("Authorization", None)
                url = str(nxt)
                continue
            if resp.status_code in (401, 403):
                raise Problem("access")
            if resp.status_code == 429 or resp.status_code >= 500:
                raise Problem("network")
            if resp.status_code == 206:
                if (
                    resp.headers.get("content-range")
                    != f"bytes {pos}-{size - 1}/{size}"
                ):
                    raise Problem("range")
            elif resp.status_code != 200:
                raise Problem("upstream")
            elif pos:
                raise Problem("range")
            if resp.headers.get("content-length", str(size - pos)) != str(size - pos):
                raise Problem("size")
            with tmp.open("ab") as out:
                for buf in resp.iter_bytes(256 * 1024):
                    if stop.is_set():
                        raise Problem("paused")
                    if pos + len(buf) > size:
                        raise Problem("size")
                    out.write(buf)
                    pos += len(buf)
                    report(pos)
            if pos != size:
                raise Problem("network")
            return
    raise Problem("redirect")


class Downloader:
    def __init__(self, root=MODELS, state=STATE, transport=None):
        self.root = root
        self.record = state / "model-downloads.json"
        self.cv = threading.Condition()
        self.stop = threading.Event()
        self.exiting = False
        self.current = None
        self.pending = []
        self.transport = transport
        self.jobs = {}
        self.worker = threading.Thread(target=self.loop, daemon=True)
        try:
            old = json.loads(self.record.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            old = {}
        for key in CATALOG:
            job = self.jobs[key] = {
                "state": "new",
                "done": 0,
                "speed": 0,
                "error": "",
                "file": "",
                "stamps": {},
                "total": sum(size for _, size, _ in manifest(key)),
            }
            saved = old.get(key, {})
            if saved.get("rev") == LOCK[key]["rev"]:
                job["stamps"] = saved.get("stamps", {})
            self.scan(key)
            if (
                saved
                and job["state"] == "new"
                and saved.get("state") in ACTIVE | {"paused", "failed"}
            ):
                job["state"] = "paused"

    def paths(self, key, name):
        relative = CATALOG[key].target + "/" + name
        return path_in(self.root, relative), path_in(self.root, relative + ".jui-part")

    def scan(self, key):
        job = self.jobs[key]
        done, complete, exact = 0, True, True
        try:
            for name, size, _ in manifest(key):
                dest, tmp = self.paths(key, name)
                final = dest.is_file()
                actual = (
                    (dest if final else tmp).stat() if final or tmp.exists() else None
                )
                if actual and (
                    actual.st_size > size or (final and actual.st_size != size)
                ):
                    raise Problem("conflict")
                complete &= final
                exact &= final and job["stamps"].get(name) == actual.st_mtime_ns
                done += actual.st_size if actual else 0
        except (Problem, OSError):
            job.update(state="failed", error="conflict")
            return
        job.update(
            done=done,
            error="",
            state="ready"
            if exact
            else "verify"
            if complete
            else "paused"
            if done
            else "new",
        )

    def persist(self):
        temp = self.record.with_suffix(".tmp")
        temp.write_text(
            json.dumps(
                {
                    k: {
                        "rev": LOCK[k]["rev"],
                        "stamps": v["stamps"],
                        "state": v["state"],
                    }
                    for k, v in self.jobs.items()
                    if v["state"] != "new"
                }
            ),
            encoding="utf-8",
        )
        os.replace(temp, self.record)

    def status(self):
        with self.cv:
            return {
                k: {
                    **{a: b for a, b in v.items() if a != "stamps"},
                    "position": self.pending.index(k) + 1 if k in self.pending else 0,
                }
                for k, v in self.jobs.items()
            }

    def act(self, keys, action):
        keys = list(dict.fromkeys(keys))
        if not keys or not set(keys) <= self.jobs.keys():
            raise Problem("unknown")
        with self.cv:
            if self.exiting:
                raise Problem("session")
            if action == "start":
                for k in keys:
                    if self.jobs[k]["state"] not in ACTIVE:
                        self.scan(k)
                new = [
                    k for k in keys if self.jobs[k]["state"] not in ACTIVE | {"ready"}
                ]
                if any(self.jobs[k]["error"] for k in new):
                    raise Problem("conflict")
                needed = sum(
                    j["total"] - j["done"]
                    for k, j in self.jobs.items()
                    if k in new or j["state"] in ACTIVE
                )
                if needed + RESERVE > shutil.disk_usage(self.root).free:
                    raise Problem("disk")
                for key in new:
                    self.pending.append(key)
                    self.jobs[key].update(state="queued", error="", speed=0)
            elif action == "pause":
                for key in keys:
                    if self.current == key:
                        self.stop.set()
                        self.jobs[key]["state"] = "pausing"
                    elif key in self.pending:
                        self.pending.remove(key)
                        self.jobs[key]["state"] = "paused"
            elif action == "scan":
                for key in keys:
                    if self.jobs[key]["state"] not in ACTIVE:
                        self.scan(key)
            else:
                raise Problem("unknown")
            self.persist()
            self.cv.notify_all()

    def shutdown(self):
        with self.cv:
            self.exiting = True
            self.stop.set()
            self.cv.notify_all()
        if self.worker.is_alive():
            self.worker.join(3)

    def loop(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.pending or self.exiting)
                if self.exiting:
                    return
                key = self.current = self.pending.pop(0)
                self.stop.clear()
                job = self.jobs[key]
                job["state"] = "checking"
            error = ""
            try:
                self.download(key, job)
            except Problem as e:
                error = str(e)
            except OSError:
                error = "io"
            except Exception:  # noqa: BLE001 - isolate each job; never log a signed URL or token
                error = "network"
            with self.cv:
                self.current = None
                if error:
                    self.scan(key)
                    job.update(
                        state="paused" if error == "paused" else "failed",
                        error="" if error == "paused" else error,
                    )
                else:
                    job.update(state="ready", file="", done=job["total"])
                job["speed"] = 0
                try:
                    self.persist()
                except OSError:
                    job.update(state="failed", error="io")

    def download(self, key, job):
        spec, info = CATALOG[key], LOCK[key]
        token = None
        if info["gated"]:
            from huggingface_hub import get_token

            token = get_token()
            if not token:
                raise Problem("access")
        with httpx.Client(
            transport=self.transport, timeout=httpx.Timeout(32, connect=12)
        ) as client:
            for name, size, digest in manifest(key):
                if self.stop.is_set():
                    raise Problem("paused")
                dest, part = self.paths(key, name)
                dest.parent.mkdir(exist_ok=True, parents=True)
                if (
                    dest.is_file()
                    and dest.stat().st_size == size
                    and job["stamps"].get(name) == dest.stat().st_mtime_ns
                ):
                    continue
                with self.cv:
                    job.update(file=name, state="checking", speed=0)
                if not dest.exists():
                    partial = part.stat().st_size if part.exists() else 0
                    base = job["done"] - partial
                    if shutil.disk_usage(self.root).free < RESERVE + size - partial:
                        raise Problem("disk")
                    url = f"https://huggingface.co/{spec.repo}/resolve/{info['rev']}/{quote(name)}"
                    last, at = partial, time.monotonic()

                    def report(n, base=base):
                        nonlocal last, at
                        now = time.monotonic()
                        if (
                            now - at >= 0.5
                            and shutil.disk_usage(self.root).free < RESERVE
                        ):
                            raise Problem("disk")
                        with self.cv:
                            job.update(done=base + n)
                            if now - at >= 0.5:
                                job.update(speed=int((n - last) / (now - at)))
                                at, last = now, n

                    for attempt in range(4):
                        with self.cv:
                            job.update(state="loading")
                        try:
                            fetch(client, url, part, size, self.stop, report, token)
                            break
                        except (httpx.HTTPError, Problem) as e:
                            if isinstance(e, Problem) and str(e) != "network":
                                raise
                            if attempt == 3:
                                raise Problem("network") from e
                            with self.cv:
                                job.update(state="retry", speed=0)
                            if self.stop.wait(2**attempt):
                                raise Problem("paused")
                    with self.cv:
                        job.update(state="checking", speed=0, done=base + size)
                    if (
                        part.stat().st_size != size
                        or file_hash(part, size, digest, self.stop) != digest
                    ):
                        # Keep the bad partial for inspection, never overwrite an existing target.
                        part.rename(
                            part.with_name(part.name + ".bad-" + str(time.time_ns()))
                        )
                        raise Problem("hash")
                    if dest.exists():
                        raise Problem("conflict")
                    part.rename(dest)
                elif (
                    dest.stat().st_size != size
                    or file_hash(dest, size, digest, self.stop) != digest
                ):
                    raise Problem("conflict")
                with self.cv:
                    job["stamps"][name] = dest.stat().st_mtime_ns
                    self.persist()
