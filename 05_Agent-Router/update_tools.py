"""Official tool updates, only when the workbench and unrelated tools are idle."""

import argparse
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
from filelock import FileLock, Timeout

from jui.config import ROOT, STATE, load_settings
from jui.logs import bounded_log
from jui.work_gate import work_handle
from jui.update_targets import LAYOUT, target


def command(args, *, env=None, cwd=None, timeout=1800, logfile=None):
    if logfile:
        # Let the installer write while it runs; do not hold a long install's log until exit.
        with logfile.open("ab") as output:
            result = subprocess.run(args, cwd=cwd or ROOT, env=env, stdout=output,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError(f"Update command failed ({result.returncode}); inspect the update log")
        return ""
    result = subprocess.run(
        args,
        cwd=cwd or ROOT,
        env=env or os.environ.copy(),
        stdout=subprocess.PIPE,
        check=False,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    text = result.stdout.decode("utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(
            f"Update command failed ({result.returncode}); inspect the update log"
        )
    return text.strip()


def release(client, repo):
    response = client.get(f"https://api.github.com/repos/{repo}/releases/latest")
    if response.status_code in (403, 429):
        # GitHub's unauthenticated API can be rate limited. Its official
        # latest-release redirect needs no token and still excludes prereleases.
        response = client.get(
            f"https://github.com/{repo}/releases/latest", follow_redirects=True
        )
        response.raise_for_status()
        url = urlparse(str(response.url))
        prefix = f"/{repo}/releases/tag/"
        if url.hostname != "github.com" or not url.path.startswith(prefix):
            raise ValueError("Unverified official release redirect")
        version = url.path.removeprefix(prefix).removeprefix("v")
    else:
        response.raise_for_status()
        value = response.json()
        if value.get("prerelease") or value.get("draft"):
            raise ValueError("Refusing an unstable release")
        version = value["tag_name"].removeprefix("v")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Unexpected official version")
    return version


def version_file(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))["version"]


def installed_versions(settings=None, *, git_timeout=15):
    settings = settings or load_settings()
    exe = settings["executables"]
    result = {}
    for name, path in (
        ("openclaw", Path(exe["openclaw"]).parent / "package.json"),
        ("opencode", Path(exe["opencode"]).parents[1] / "package.json"),
    ):
        try:
            result[name] = version_file(path)
        except (OSError, ValueError, KeyError):
            result[name] = "unknown"
    try:
        result["hermes_commit"] = command(
            [
                "git",
                "-C",
                str(Path(exe["hermes"]).parents[2]),
                "rev-parse",
                "--short",
                "HEAD",
            ],
            timeout=git_timeout,
        )
        result["hermes"] = command(
            [
                "git",
                "-C",
                str(Path(exe["hermes"]).parents[2]),
                "describe",
                "--tags",
                "--always",
            ],
            timeout=git_timeout,
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        result["hermes"] = "unknown"
    return result


def install(name, dest, executable, version, logfile, step):
    if not dest["valid"] or target(name, executable) != dest:
        raise ValueError("Original installation changed; update refused.")
    root, entry = Path(dest["root"]), dest["entry"]
    env = os.environ.copy()
    if name != "hermes":
        package = LAYOUT[name].parts[1]
        node = Path(executable["node"])
        cli = node.parent / "node_modules/npm/bin/npm-cli.js"
        if not cli.is_file():
            npm = shutil.which("npm.cmd")
            if not npm:
                raise ValueError("npm CLI not found.")
            cli = Path(npm).parent / "node_modules/npm/bin/npm-cli.js"
        if not cli.is_file():
            raise ValueError("npm CLI not found.")
        env["PATH"] = str(node.parent) + os.pathsep + env.get("PATH", "")
        # Keep the old install slot and launchers; the official v2 package was renamed.
        spec = (f"{package}@npm:@opencode/cli@{version}"
                if name == "opencode" and int(version.split(".")[0]) >= 2 else f"{package}@{version}")
        step("Installing in original directory")
        command([str(node), str(cli), "install", "--global=false", "--workspaces=false",
                 "--prefix", str(root), "--ignore-scripts", spec],
                cwd=root, env=env, logfile=logfile)
        if name == "opencode":
            step("Preparing executable")
            script = Path(entry).parents[1] / "postinstall.mjs"
            if script.resolve(strict=True) != root.resolve() / "node_modules/opencode-ai/postinstall.mjs":
                raise ValueError("Unexpected OpenCode installer location.")
            command([str(node), str(script)], env=env, cwd=root, logfile=logfile)
        probe = [str(node), entry, "--version"] if name == "openclaw" else [entry, "--version"]
    else:
        git = ["git", "-C", str(root)]
        if Path(command([*git, "rev-parse", "--show-toplevel"])).resolve() != root.resolve():
            raise ValueError("Unexpected Hermes checkout.")
        origin = command([*git, "remote", "get-url", "origin"]).lower().removesuffix(".git").rstrip("/")
        if origin not in {"https://github.com/nousresearch/hermes-agent", "git@github.com:nousresearch/hermes-agent"}:
            raise ValueError("Hermes origin is not the configured official source.")
        if command([*git, "status", "--porcelain"]):
            return "Hermes has local modifications; no changes were stashed or discarded."
        env.update(PYTHONPATH=str(root), HERMES_HOME=str(STATE / "control-agents/hermes"),
                   VIRTUAL_ENV=str(Path(entry).parents[1]), UV_PROJECT_ENVIRONMENT=str(Path(entry).parents[1]),
                   PYTHONUNBUFFERED="1")
        step("Fetching official stable tag")
        ref = f"refs/tags/v{version}"
        command([*git, "fetch", "--no-tags", "origin", f"{ref}:{ref}"], cwd=root, env=env, logfile=logfile)
        head = command([*git, "rev-parse", "HEAD"])
        if command([*git, "merge-base", "HEAD", ref]) != head or command([*git, "status", "--porcelain"]):
            return "Hermes checkout cannot fast-forward cleanly; no local changes were discarded."
        step("Installing in original directory")
        command([*git, "merge", "--ff-only", ref], cwd=root, env=env, logfile=logfile)
        step("Syncing existing environment")
        command(["uv", "sync", "--project", str(root), "--python", entry, "--frozen",
                 "--no-dev", "--extra", "mcp", "--extra", "sms", "--extra", "acp"],
                cwd=root, env=env, logfile=logfile)
        probe = [entry, "-m", "hermes_cli.main", "--version"]
    step("Verifying executable and version")
    if target(name, executable) != dest:
        raise ValueError("Installed executable no longer matches the original location.")
    if name != "hermes" and version_file(root / "node_modules" / package / "package.json") != version:
        raise ValueError("Unexpected package version in the original installation.")
    if name == "hermes" and command([*git, "rev-parse", "HEAD"]) != command([*git, "rev-parse", ref + "^{commit}"]):
        raise ValueError("The original Hermes checkout is not at the requested release.")
    output = command(probe, cwd=root, env=env, timeout=60)
    if not re.search(r"(?<![\d.])" + re.escape(version) + r"(?![\d.])", output):
        raise ValueError("The original executable did not report the requested version.")
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--events", action="store_true")
    args = parser.parse_args()
    logs = ROOT / "12_Logs/Workbench"
    logs.mkdir(parents=True, exist_ok=True)
    logfile = bounded_log(logs / "updates.log")
    settings = load_settings()
    executable = settings["executables"]
    targets = {name: target(name, executable) for name in LAYOUT}
    rows = {name: {**dest, "phase": "Waiting"} for name, dest in targets.items()}
    result = {"at": datetime.now(UTC).isoformat(), "automatic": args.apply, "updated": [],
              "deferred": [], "failed": [], "latest_releases": {}, "targets": targets}

    def publish(kind, value):
        if args.events:
            print(json.dumps({"kind": kind, "data": value}, ensure_ascii=True), flush=True)

    def step(name, phase, **changes):
        rows[name].update(phase=phase, since=datetime.now(UTC).isoformat(), **changes)
        with logfile.open("a", encoding="utf-8") as log:
            log.write(f"\n[{datetime.now(UTC).isoformat()}] {name}: {phase}\n")
        publish("progress", rows)

    def defer(name, reason):
        result["deferred"].append(reason)
        step(name, "Deferred", detail=reason)

    publish("progress", rows)
    result["installed"] = installed_versions(settings)
    latest = result["latest_releases"]
    with httpx.Client(timeout=30, headers={"User-Agent": "Jui-Maintenance"}) as client:
        for name, repo in (("openclaw", "openclaw/openclaw"), ("opencode", "anomalyco/opencode"),
                           ("hermes", "NousResearch/hermes-agent")):
            installed = result["installed"].get(name, "unknown")
            step(name, "Checking official release", installed=installed)
            try:
                latest[name] = release(client, repo)
                current = installed.removeprefix("v") == latest[name]
                step(name, "Up to date" if current else ("Awaiting installation" if args.apply else "Update available"),
                     latest=latest[name])
            except (httpx.HTTPError, ValueError, KeyError) as error:
                reason = type(error).__name__ + ": official release check failed"
                result["failed"].append({"tool": name, "error": reason})
                step(name, "Failed", detail=reason)
    if args.apply:
        blocker = None
        if result["failed"]:
            blocker = "An official release check failed. No installations were started."
        else:
            owners = command(["powershell.exe", "-NoProfile", "-Command",
                "$processes=Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('node.exe','opencode.exe','hermes.exe','python.exe') -and $_.CommandLine -match 'OpenClaw|Hermes|OpenCode|opencode-ai|hermes_cli' }; @($processes | Select-Object ProcessId,Name) | ConvertTo-Json -Compress"])
            if owners and json.loads(owners):
                blocker = "Agent runtimes are running. Close them before updating; no process was stopped."
        for name, dest in targets.items():
            if rows[name]["phase"] == "Failed":
                continue
            if blocker:
                defer(name, blocker)
            elif not dest["valid"]:
                defer(name, dest["reason"])
            elif rows[name]["phase"] != "Up to date":
                try:
                    reason = install(name, dest, executable, latest[name], logfile,
                                     lambda phase: step(name, phase))
                    if reason:
                        defer(name, reason)
                    else:
                        result["updated"].append(name)
                        step(name, "Updated", installed=latest[name])
                except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                    result["failed"].append({"tool": name, "error": str(error)})
                    step(name, "Failed", detail=str(error))
    result["installed_after"] = installed_versions(settings)
    result["deferred"] = list(dict.fromkeys(result["deferred"]))
    result["tools"] = rows
    (logs / "updates.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.events:
        publish("result", result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    import pywintypes

    try:
        with FileLock(str(STATE / "agent-update.lock"), timeout=0):
            try:
                activity = work_handle(STATE)
            except pywintypes.error as error:
                if error.winerror != 32:
                    raise
                print("The controller is shutting down. Update deferred.")
                raise SystemExit(2) from None
            try:
                main()
            finally:
                activity.Close()
    except Timeout:
        print("An Agent update/check is already running. No work was repeated.")
        raise SystemExit(2)
