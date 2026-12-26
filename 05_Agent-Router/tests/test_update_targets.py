import json
from pathlib import Path

import pytest

import update_tools as updater
from jui.update_targets import LAYOUT, target


def put(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize("name", ["opencode", "openclaw"])
def test_only_update_original_prefix(tmp_path, monkeypatch, name):
    root = tmp_path / "existing install"
    tail = LAYOUT[name]
    package = tail.parts[1]
    exe = {"node": str(put(tmp_path / "node/node.exe")), name: str(put(root / tail))}
    put(tmp_path / "node/node_modules/npm/bin/npm-cli.js")
    put(root / "package.json", json.dumps({"dependencies": {package: "1.0.0"}}))
    pkg = root / "node_modules" / package
    put(pkg / "package.json", json.dumps({"name": package, "version": "1.2.3"}))
    put(pkg / "postinstall.mjs")
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return "v1.2.3"
    monkeypatch.setattr(updater, "command", run)
    dest = target(name, exe)
    stages = []
    assert updater.install(name, dest, exe, "1.2.3", tmp_path / "log", stages.append) is None
    cmd = calls[0][0]
    assert cmd[cmd.index("--prefix") + 1] == str(root) and "--global=false" in cmd
    assert all(kw["cwd"] == root for _, kw in calls)
    assert exe[name] in calls[-1][0] and stages[-1] == "Verifying executable and version"
    (root / "package.json").unlink()
    assert not target(name, exe)["valid"]
    with pytest.raises(ValueError):
        updater.install(name, dest, exe, "1.2.3", tmp_path / "log", stages.append)


def test_missing_install_never_creates_directory(tmp_path):
    path = tmp_path / "absent"
    for name, tail in LAYOUT.items():
        assert not target(name, {name: str(path / tail)})["valid"]
    assert not path.exists()


def test_opencode_v2_migrates_to_official_alias_in_same_slot(tmp_path, monkeypatch):
    root = tmp_path / "existing OpenCode"
    slot = root / "node_modules/opencode-ai"
    package = root / "package.json"
    put(package, json.dumps({"dependencies": {"opencode-ai": "^1.19.6"}}))
    put(slot / "package.json", json.dumps({"name": "opencode-ai", "version": "1.19.6"}))
    put(slot / "postinstall.mjs")
    exe = {"node": str(put(tmp_path / "node/node.exe")), "opencode": str(put(root / LAYOUT["opencode"]))}
    put(tmp_path / "node/node_modules/npm/bin/npm-cli.js")
    original = target("opencode", exe)
    def command(args, **kwargs):
        assert kwargs["cwd"] == root
        if "install" in args:
            assert args[-1] == "opencode-ai@npm:@opencode/cli@2.4.5"
            put(package, json.dumps({"dependencies": {"opencode-ai": "npm:@opencode/cli@^2.4.5"}}))
            put(slot / "package.json", json.dumps({"name": "@opencode/cli", "version": "2.4.5"}))
        return "opencode v2.4.5"
    monkeypatch.setattr(updater, "command", command)
    assert updater.install("opencode", original, exe, "2.4.5", tmp_path / "log", lambda stage: None) is None
    assert target("opencode", exe) == original
    put(package, json.dumps({"dependencies": {"opencode-ai": "npm:@other/cli@2.4.5"}}))
    assert not target("opencode", exe)["valid"]


def test_hermes_updates_same_checkout_and_venv(tmp_path, monkeypatch):
    root = tmp_path / "original hermes"
    exe = {"hermes": str(put(root / LAYOUT["hermes"]))}
    for f in (".git/HEAD", "hermes_cli/main.py", ".venv/pyvenv.cfg", "uv.lock"):
        put(root / f)
    calls = []
    dirty = False
    def run(args, **kwargs):
        calls.append((args, kwargs))
        if "--show-toplevel" in args: return str(root)
        if "get-url" in args: return "https://github.com/NousResearch/hermes-agent.git"
        if "status" in args: return " M mine" if dirty else ""
        if "rev-parse" in args or "merge-base" in args: return "abc"
        return "Hermes 1.2.3"
    monkeypatch.setattr(updater, "command", run)
    def install():
        return updater.install("hermes", target("hermes", exe), exe, "1.2.3", tmp_path / "log", lambda _: None)
    assert install() is None
    uvargs, opts = next(c for c in calls if c[0][0] == "uv")
    assert opts["cwd"] == root and opts["env"]["UV_PROJECT_ENVIRONMENT"] == str(root / ".venv")
    assert uvargs[uvargs.index("--python") + 1] == exe["hermes"]
    assert any("--ff-only" in args for args, _ in calls)
    calls.clear()
    dirty = True
    assert "local modifications" in install()
    assert not any("fetch" in args or "merge" in args or "sync" in args for args, _ in calls)
