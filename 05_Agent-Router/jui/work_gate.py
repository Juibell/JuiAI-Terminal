"""Windows share modes coordinate desktop work, maintenance and graceful exit."""

from pathlib import Path


def work_handle(directory: Path, *, exclusive: bool = False):
    import win32con
    import win32file

    share = 0 if exclusive else win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE
    return win32file.CreateFile(
        str(directory / "desktop-work.lock"), win32con.GENERIC_READ | win32con.GENERIC_WRITE,
        share, None, win32con.OPEN_ALWAYS, win32con.FILE_ATTRIBUTE_NORMAL, None,
    )
