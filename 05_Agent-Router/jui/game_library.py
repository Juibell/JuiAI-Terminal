"""Locally enrolled installations, independent of Lumine's supported profiles."""

import hashlib
import os
import stat
import struct
from pathlib import Path

from .lumine_window import GAMES, path_key

KIND = "lumine-install"


def local_exe(raw):
    path = Path(raw)

    def local(p):
        if not p.is_absolute() or p.suffix.casefold() != ".exe":
            return False
        if os.name == "nt":
            import win32file

            return (
                len(p.drive) == 2
                and p.drive[1] == ":"
                and ":" not in str(p)[2:]
                and win32file.GetDriveType(p.anchor) in (2, 3)
            )
        return True

    if not local(path):
        raise ValueError("Select an executable on a local drive")
    try:
        path = path.resolve(strict=True)
        if not local(path) or not path.is_file():
            raise ValueError("Select a local executable file")
    except (OSError, RuntimeError) as exc:
        raise ValueError("Game executable is unavailable") from exc
    return path


def stamp(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]


def inspect(raw):
    path = local_exe(raw)
    with path.open("rb") as f:
        before = os.fstat(f.fileno())
        header = f.read(64)
        if not stat.S_ISREG(before.st_mode) or len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("Not a Windows executable")
        offset = struct.unpack_from("<I", header, 60)[0]
        if not 64 <= offset <= before.st_size - 26:
            raise ValueError("Not a Windows executable")
        f.seek(offset)
        if f.read(4) != b"PE\0\0":
            raise ValueError("Not a Windows executable")
        coff = f.read(20)
        flags = int.from_bytes(coff[18:20], "little")
        if (
            not flags & 2
            or flags & 0x2000
            or f.read(2) not in (b"\x0b\x01", b"\x0b\x02")
        ):
            raise ValueError("Select an executable, not a library")
        f.seek(0)
        digest = hashlib.file_digest(f, "sha256").hexdigest()
        if stamp(before) != stamp(os.fstat(f.fileno())) or stamp(before) != stamp(
            path.stat()
        ):
            raise ValueError("Game executable changed while checking it")
    return {
        "id": hashlib.sha256(path_key(path).encode()).hexdigest(),
        "path": str(path),
        "name": path.stem,
        "stamp": stamp(before),
        "sha256": digest,
    }


def status(entry):
    try:
        path = Path(entry["path"])
        if (
            path_key(path.resolve(strict=True)) != path_key(path)
            or stamp(path.stat()) != entry["stamp"]
        ):
            return "changed"
    except (OSError, RuntimeError):
        return "missing"
    return "adapted" if path.name.lower() in GAMES else "unverified"


def catalog(entries, windows):
    library = [{**e, "status": status(e)} for e in entries]
    by_path = {path_key(e["path"]): e for e in library}
    ready, candidates = [], []
    for window in windows:
        entry = by_path.get(path_key(window["path"]))
        if entry and entry["status"] == "adapted":
            ready.append({**window, "install_id": entry["id"]})
        else:
            candidates.append(window)
    return {"library": library, "items": ready, "candidates": candidates}


def verify(entry):
    current = inspect(entry["path"])
    if any(current[k] != entry[k] for k in ("id", "sha256", "stamp")):
        raise ValueError(
            "Game executable changed. Register the updated file and confirm again."
        )
