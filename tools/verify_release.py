"""Fail the release gate on private app state, build paths or likely credentials."""

import argparse
import hashlib
import os
import re
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

TOKEN = re.compile(rb"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,}|sk-(?:proj-)?[A-Za-z0-9_-]{32,}|AIza[A-Za-z0-9_-]{35}|AKIA[A-Z0-9]{16}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)")
REQUIRED = {"JuiAI-Terminal.exe","05_Agent-Router/bundled-python.txt","05_Agent-Router/python/python.exe",
            "05_Agent-Router/python/python312._pth","05_Agent-Router/python/LICENSE.txt","15_Control-Center/App/JuiAI.ControlCenter.exe"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("zip", type=Path)
    parser.add_argument("--build-path", action="append", default=[])
    args = parser.parse_args()
    roots = [str(Path.home()), str(Path(__file__).resolve().parents[1]), *args.build_path]
    needles = {v.encode(enc).lower() for root in roots if len(root) > 4 for v in
               (root, root.replace("\\","/"),root.replace("\\","\\\\")) for enc in ("utf-8","utf-16le")}
    seen, failures = set(), []
    with ZipFile(args.zip) as z:
        for entry in z.infolist():
            path = PurePosixPath(entry.filename.replace("\\","/"))
            if not path.parts or path.parts[0] != "JuiAI-Terminal" or ".." in path.parts or ":" in str(path):
                raise ValueError("Invalid ZIP path")
            rel = path.relative_to("JuiAI-Terminal").as_posix()
            seen.add(rel)
            if any(p.lower() in {".git",".runtime",".env",".venv","12_logs","14_workspace","secrets.json","desktop-auth.bin"} for p in path.parts) or path.suffix in {".sqlite",".sqlite3",".gguf",".safetensors"}:
                failures.append((rel,"private state or model"))
            payload=z.read(entry)
            lower=payload.lower()
            if any(n in lower for n in needles):
                failures.append((rel,"build-machine path"))
            # Third-party runtimes have upstream test vectors; never allow them in application inputs.
            if not rel.startswith(("05_Agent-Router/python/","15_Control-Center/App/")) and TOKEN.search(payload):
                failures.append((rel,"possible credential"))
    missing=REQUIRED-seen
    if failures or missing:
        raise SystemExit(f"Archive audit failed (names only): {failures[:25]}, missing={missing}")
    with args.zip.open("rb") as f:
        print(f"{len(seen)} entries checked; SHA256 {hashlib.file_digest(f,'sha256').hexdigest()}")


if __name__=="__main__":
    main()
