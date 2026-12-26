"""Bounded, user-confirmed, window-only Lumine2 sessions."""

import asyncio
import io
import re
import shutil
import subprocess
import time
import wave


from . import lumine_bridge as bridge
from . import whisper_cpu
from .lumine_window import GameWindow, stop_pressed


def voice_command(s):
    s = s.strip().strip("[]()").strip()
    match = re.match(
        r"^(?:游戏指令|遊戲指令|game command\b)[\s,:，：。.!！-]*(.+)$",
        s,
        re.IGNORECASE,
    )
    if not match:
        return None
    text = match[1].strip()[:4000]
    if not any(c.isalnum() for c in text):
        return None
    stop = text.strip(" ,，。.!！").casefold() in {
        "停止",
        "停止游玩",
        "停止遊玩",
        "stop",
        "stop playing",
    }
    return ("stop" if stop else "goal", text)


def check_local_headroom():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return
    try:
        result = subprocess.run(
            [exe, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        amounts = [int(x) for x in result.stdout.split()]
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    # The tested single-GPU 32K setup peaks near 15.5 GiB including the desktop.
    if len(amounts) == 1 and amounts[0] < 14336:
        raise ValueError(
            f"Only {amounts[0]} MiB GPU memory is free. Local FP8 game control needs at least 14 GiB free to attempt startup. Use the dedicated SSH tunnel or free GPU memory."
        )


async def listen(session, window):
    import numpy as np
    from collections import deque
    from queue import Empty, Full, Queue

    import sounddevice as sd

    q = Queue(maxsize=30)

    def callback(raw, _frames, _timing, status):
        try:
            q.put_nowait((time.monotonic(), bytes(raw), bool(status)))
        except Full:
            pass

    pre = deque(maxlen=3)
    clip = []
    silence = 0
    start_revision = None
    with sd.RawInputStream(
        samplerate=16000, channels=1, dtype="int16", blocksize=1600, callback=callback
    ):
        while True:
            try:
                timestamp, b, overflow = q.get_nowait()
            except Empty:
                await asyncio.sleep(0.04)
                continue
            if overflow or not window.focused() or time.monotonic() - timestamp > 1:
                pre.clear()
                clip = []
                silence = 0
                continue
            voiced = (
                np.mean(np.frombuffer(b, dtype="<i2").astype(np.float32) ** 2) > 350**2
            )
            if not clip:
                pre.append(b)
                if not voiced:
                    continue
                clip = list(pre)
                pre.clear()
                start_revision = session.revision
                silence = 0
            else:
                clip.append(b)
            silence = 0 if voiced else silence + 1
            if silence < 7 and len(clip) < 120:
                continue
            data = b"".join(clip)
            clip = []
            silence = 0
            if len(data) < 32000:
                continue
            wav = io.BytesIO()
            with wave.open(wav, "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                out.writeframes(data)
            text = await whisper_cpu.recognize(
                wav.getvalue(), sample_count=len(data) // 2
            )
            cmd = voice_command(text)
            if cmd and cmd[0] == "stop":
                session.stop("voice")
            elif cmd and window.focused() and start_revision == session.revision:
                session.redirect(cmd[1])


class Session:
    def __init__(self, goal, update):
        self.goal = goal
        self.update = update
        self.revision = 1
        self.reason = None
        self.owner = None

    def redirect(self, goal):
        self.goal = goal.strip()
        self.revision += 1
        self.update(goal=self.goal, goal_revision=self.revision)

    def stop(self, reason):
        self.reason = reason
        if self.owner:
            self.owner.cancel()

    async def run(self, body, expected_path):
        window = GameWindow(body.game_window, expected_path)
        self.owner = asyncio.current_task()
        focus_epoch = 0

        async def guard():
            nonlocal focus_epoch
            focused = window.focused()
            while True:
                if stop_pressed() or not window.alive():
                    self.stop("F8" if window.alive() else "window closed")
                    return
                new = window.focused()
                if focused and not new:
                    focus_epoch += 1
                    window.release()
                focused = new
                await asyncio.sleep(0.05)

        async def protected_guard():
            try:
                await guard()
            except Exception:  # noqa: BLE001
                # Unexpected Win32 errors must terminate control, never leave it unguarded.
                self.stop("Game window unavailable")

        guard_task = asyncio.create_task(protected_guard())
        mic = None
        steps = 0

        def stage(s):
            if s != jobstate[0]:
                jobstate[0] = s
                self.update(stage=s)

        jobstate = [None]

        async def voice():
            import sounddevice as sd

            try:
                await listen(self, window)
            except (sd.PortAudioError, RuntimeError, OSError, ValueError) as exc:
                self.update(voice_error=str(exc)[:180])

        try:
            async with (
                asyncio.timeout(1800),
                bridge.worker(
                    {
                        "mode": "game-play",
                        "profile": window.info["profile"],
                        "forwarded": body.forwarded,
                    }
                ) as proc,
            ):
                while True:
                    event = await bridge.message(proc)
                    if event.get("stage") == "predicting":
                        break
                    if s := event.get("stage"):
                        stage(s)
                if body.game_voice:
                    mic = asyncio.create_task(voice())
                self.update(goal=self.goal, goal_revision=self.revision)
                previous = None
                repeats = 0
                rejected = 0
                while steps < 900:
                    if stop_pressed():
                        return "F8"
                    if not window.focused():
                        stage("waiting-focus")
                        await asyncio.sleep(0.2)
                        continue
                    stage("playing")
                    epoch, rev = focus_epoch, self.revision
                    when = time.monotonic()
                    frame = await asyncio.to_thread(window.capture)
                    if (
                        not frame
                        or epoch != focus_epoch
                        or rev != self.revision
                        or not window.focused()
                    ):
                        continue
                    repeats = repeats + 1 if previous == (hash(frame), rev) else 0
                    if repeats >= 15:
                        raise ValueError(
                            "Game image did not change. Session stopped; the game may not accept window input."
                        )
                    previous = hash(frame), rev
                    await bridge.write(
                        proc, {"image": frame, "goal": self.goal, "revision": rev}
                    )
                    pred = (await bridge.message(proc))["prediction"]

                    def valid(rev=rev, epoch=epoch, when=when):
                        return (
                            not self.reason
                            and rev == self.revision
                            and epoch == focus_epoch
                            and time.monotonic() - when < 6
                            and not stop_pressed()
                        )

                    if valid() and window.focused():
                        ok = await window.apply(pred, valid)
                        rejected = 0 if ok else rejected + 1
                    else:
                        continue
                    if rejected >= 5:
                        raise ValueError("Repeated unsupported game input; stopped.")
                    steps += 1
                    self.update(steps=steps)
            return "Step limit reached"
        except asyncio.CancelledError:
            if self.reason:
                return self.reason
            raise
        except TimeoutError:
            return "Session time limit reached"
        finally:
            try:
                window.release()
            finally:
                guard_task.cancel()
                if mic:
                    mic.cancel()
                await asyncio.gather(
                    *([guard_task, mic] if mic else [guard_task]),
                    return_exceptions=True,
                )
                self.owner = None
