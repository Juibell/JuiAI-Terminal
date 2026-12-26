"""Resolve existing local installations; never invent a replacement prefix or checkout."""
import json
from pathlib import Path

LAYOUT = {
    "openclaw": Path("node_modules/openclaw/openclaw.mjs"),
    "opencode": Path("node_modules/opencode-ai/bin/opencode.exe"),
    "hermes": Path(".venv/Scripts/python.exe"),
}


def manifest(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def target(name, executables):
    entry = Path(executables.get(name, ""))
    tail = LAYOUT[name]
    info = {"id": name, "entry": str(entry), "root": "", "valid": False}
    try:
        if not entry.is_absolute() or ".." in entry.parts or len(entry.parts) <= len(tail.parts):
            raise ValueError
        root = entry.parents[len(tail.parts) - 1]
        if root == Path(root.anchor) or root / tail != entry:
            raise ValueError
        info["root"] = str(root)
        if entry.resolve(strict=True) != root.resolve(strict=True) / tail or not entry.is_file():
            raise ValueError
        if name == "hermes":
            if not ((root / ".git").exists() and (root / "hermes_cli/main.py").is_file()
                    and (root / ".venv/pyvenv.cfg").is_file() and (root / "uv.lock").is_file()):
                raise ValueError
        else:
            package = tail.parts[1]
            pkg = root / "node_modules" / package
            spec = manifest(root / "package.json").get("dependencies", {}).get(package)
            identity = manifest(pkg / "package.json")["name"]
            official_alias = (name == "opencode" and isinstance(spec, str)
                              and spec.startswith("npm:@opencode/cli@") and identity == "@opencode/cli")
            if not spec or (identity != package and not official_alias):
                raise ValueError
        info["valid"] = True
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
        info["reason"] = "Original installation could not be verified; no alternate directory will be used."
    return info
