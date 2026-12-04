"""Local Windows playback captions. Audio and captions stay in RAM."""

import os
import queue
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from caption_times import agrees, has_clock, spoken_hours

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [
    str(HERE / "deps"),
    str(ROOT / "02_Models/Runtimes/LocalStudio/seamless-deps"),
]
os.environ.update(
    HF_HUB_OFFLINE="1",
    TRANSFORMERS_OFFLINE="1",
    HF_HUB_DISABLE_TELEMETRY="1",
    HF_HUB_DISABLE_PROGRESS_BARS="1",
    TRANSFORMERS_VERBOSITY="error",
)


@dataclass(frozen=True)
class Clip:
    segment: int
    draft: bool
    raw: bytes
    last_voice: float
    untreated: bytes | None = None


class CaptionQueue:
    """A slow decoder may skip superseded previews; previews never evict finals."""

    def __init__(self):
        self.finals = deque(maxlen=2)
        self.draft = None
        self.condition = threading.Condition()

    def put(self, clip):
        with self.condition:
            dropped = False
            if clip.draft:
                self.draft = clip
            else:
                self.draft = None
                dropped = len(self.finals) == self.finals.maxlen
                self.finals.append(clip)
            self.condition.notify()
            return dropped

    def forget_draft(self):
        with self.condition:
            self.draft = None

    def final_waiting(self, segment):
        with self.condition:
            return bool(self.finals and self.finals[-1].segment >= segment)

    def get(self, timeout):
        with self.condition:
            if not self.condition.wait_for(lambda: self.finals or self.draft, timeout):
                raise queue.Empty
            if self.finals:
                return self.finals.popleft()
            item, self.draft = self.draft, None
            return item


class DraftDisplay:
    """Decide whether to repaint a provisional pair. Finals always pass unchanged."""

    # Only used when an English transcript was already requested for display.
    OPEN_ENDINGS = frozenset(
        [
            "a",
            "an",
            "the",
            "at",
            "before",
            "after",
            "between",
            "from",
            "in",
            "into",
            "on",
            "than",
            "to",
            "until",
            "not",
        ]
    )

    def __init__(self):
        self.key = self.last = None
        self.deferred = False
        self.last_final = float("-inf")

    @staticmethod
    def normal(text):
        return "".join(c for c in text.casefold() if c.isalnum())

    def accept(self, clip, target, source, text, original, now, final_waiting=False):
        if not clip.draft:
            self.last_final = now
            self.key = self.last = None
            self.deferred = False
            return True
        key = (clip.segment, target, source)
        if self.key != key:
            self.key, self.last, self.deferred = key, None, False
        if now - self.last_final < 0.45 or (self.last and final_waiting):
            return False
        pair = (self.normal(text), self.normal(original))
        if not pair[0] or pair == self.last:
            return False
        words = original.casefold().rstrip(" .,;:!?").split()
        unfinished = (
            source == "eng"
            and target != source
            and words
            and words[-1] in self.OPEN_ENDINGS
        )
        shortened = (
            self.last and self.last[0] != pair[0] and self.last[0].startswith(pair[0])
        )
        if (unfinished or shortened) and not self.deferred:
            self.deferred = True
            return False
        self.last, self.deferred = pair, False
        return True


class Segmenter:
    """Frames are 20 ms. Keep a short lead-in and avoid sending silence to the model."""

    def __init__(self):
        self.segment = 0
        self.reset()

    def reset(self):
        self.segment += 1
        self.lead = deque(maxlen=10)
        self.frames = []
        self.untreated = []
        self.has_filtered = False
        self.voice = self.quiet = 0
        self.last_voice = 0.0
        self.next_draft = 36

    def finish(self):
        item = (
            Clip(
                self.segment,
                False,
                b"".join(self.frames),
                self.last_voice,
                b"".join(self.untreated) if self.has_filtered else None,
            )
            if self.voice >= 9
            else None
        )
        self.reset()
        return item

    def feed(self, frame, voiced, when, live=False, untreated=None):
        if not self.frames and not voiced:
            self.lead.append((frame, untreated))
            return None
        if not self.frames:
            self.frames.extend(f for f, _ in self.lead)
            self.untreated.extend(u if u is not None else f for f, u in self.lead)
            self.has_filtered = any(u is not None for _, u in self.lead)
            self.next_draft += len(self.lead)
        self.frames.append(frame)
        self.untreated.append(untreated if untreated is not None else frame)
        self.has_filtered |= untreated is not None
        if voiced:
            self.last_voice = when
            self.voice += 1
            self.quiet = 0
        else:
            self.quiet += 1
        if (
            self.quiet >= (10 if len(self.frames) >= 225 else 18)
            or len(self.frames) >= 290
        ):
            return self.finish()
        # Near a preview deadline, prefer a small gap over sampling mid-word.
        due = voiced and len(self.frames) >= self.next_draft
        at_gap = self.quiet == 2 and len(self.frames) >= self.next_draft - 5
        if live and self.voice >= 16 and (due or at_gap):
            self.next_draft = len(self.frames) + 42
            return Clip(self.segment, True, b"".join(self.frames), self.last_voice)
        return None


def run(
    target,
    stop,
    emit,
    source_for_caption=lambda: None,
    live_enabled=lambda: True,
    audio_host=None,
    denoise_enabled=lambda: False,
):
    import numpy as np
    import pyaudiowpatch as pa
    import torch
    import webrtcvad
    from torchaudio.transforms import Resample
    from transformers import AutoProcessor, SeamlessM4Tv2ForSpeechToText
    from transformers.generation.stopping_criteria import StoppingCriteria
    from transformers.modeling_outputs import BaseModelOutput

    started = time.monotonic()
    model_dir = ROOT / "02_Models/SeamlessM4T-v2-Large"
    if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] < 5 * 1024**3:
        raise RuntimeError(
            "CUDA needs at least 5 GiB free. Finish other model tasks first."
        )
    if target not in ("cmn", "eng"):
        raise ValueError("Unsupported caption language")
    torch.set_num_threads(2)
    processor = AutoProcessor.from_pretrained(model_dir, local_files_only=True)
    model = (
        SeamlessM4Tv2ForSpeechToText.from_pretrained(
            model_dir, dtype=torch.float16, local_files_only=True
        )
        .to("cuda")
        .eval()
    )

    class Superseded(StoppingCriteria):
        def __init__(self, check):
            self.check = check

        def __call__(self, input_ids, scores, **kwargs):
            return self.check()

    def translate(audio, source=None, draft=False, cancel_if=None):
        with torch.inference_mode():
            data = processor(audio=audio, sampling_rate=16000, return_tensors="pt")
            data = {
                k: v.to("cuda", dtype=torch.float16)
                if v.is_floating_point()
                else v.to("cuda")
                for k, v in data.items()
            }
            langs = [target, source] if source and source != target else [target]
            alternatives = not draft and target == "cmn" and source == "eng"
            extra = {"stopping_criteria": [Superseded(cancel_if)]} if cancel_if else {}
            if len(langs) == 1:
                ids = model.generate(
                    **data,
                    tgt_lang=target,
                    max_new_tokens=96,
                    num_beams=1 if draft else 2,
                    **extra,
                )
            else:
                # Encode this utterance once. Two decoder prefixes request the
                # translation and the same-language transcript from that audio.
                hidden = model.get_encoder()(**data, return_dict=True).last_hidden_state
                prefixes = model.generation_config.text_decoder_lang_to_code_id
                ids = model.generate(
                    **{k: v.expand(2, *v.shape[1:]) for k, v in data.items()},
                    encoder_outputs=BaseModelOutput(
                        last_hidden_state=hidden.expand(2, -1, -1)
                    ),
                    decoder_input_ids=torch.tensor(
                        [[prefixes[l]] for l in langs], device=hidden.device
                    ),
                    max_new_tokens=96,
                    num_beams=1 if draft else 2,
                    num_return_sequences=2 if alternatives else 1,
                    **extra,
                )
            lines = [
                processor.decode(i.tolist(), skip_special_tokens=True).strip()
                for i in ids
            ]
            if alternatives:
                original = lines[2]
                hours = spoken_hours(original)
                if hours and not has_clock(lines[0]):
                    if hours == spoken_hours(lines[3]) and agrees(
                        lines[1], hours, original
                    ):
                        return lines[1], original, set()
                    return lines[0], original, hours
                return lines[0], original, set()
            return lines[0], (lines[-1] if source else ""), set()

    if stop.is_set():
        return
    translate(np.zeros(16000, dtype=np.float32))
    if stop.is_set():
        return
    with (audio_host or pa.PyAudio)() as api:
        device = api.get_default_wasapi_loopback()
        if not device or not device.get("isLoopbackDevice"):
            raise RuntimeError(
                "No Windows playback loopback endpoint. Microphone fallback is disabled."
            )
        rate, channels = (
            int(device["defaultSampleRate"]),
            int(device["maxInputChannels"]),
        )
        samples = rate // 50
        resample = Resample(rate, 16000)

        def samples16(raw):
            audio = torch.from_numpy(
                np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            )
            return resample(audio).numpy()

        source_grid, vad_grid = np.arange(samples), np.arange(320) * samples / 320
        display = DraftDisplay()
        block = samples * channels * 2
        packets = queue.Queue(maxsize=72)
        clips = CaptionQueue()
        errors = queue.Queue()
        drops = [0]
        capture_stop = threading.Event()

        def receive(raw, frame_count, timing, flags):
            try:
                packets.put_nowait(
                    (raw, time.monotonic(), drops[0], bool(flags & pa.paInputOverflow))
                )
            except queue.Full:
                drops[0] += 1
            return None, pa.paComplete if capture_stop.is_set() else pa.paContinue

        def segment():
            from speech_filter import SpeechFilter

            vad = webrtcvad.Vad(2)
            enhancer = None
            seg = Segmenter()
            tail = b""
            generation = 0
            last_packet = 0.0

            def put(item):
                if item is not None and clips.put(item):
                    emit("overload", {})

            try:
                while not capture_stop.is_set() and not stop.is_set():
                    try:
                        raw, when, gen, lost = packets.get(timeout=0.08)
                    except queue.Empty:
                        if seg.frames and time.monotonic() - last_packet > 0.36:
                            put(seg.finish())
                        continue
                    if enhancer and (
                        lost or generation != gen or when - last_packet > 1.0
                    ):
                        enhancer.close()
                        enhancer = None
                    if lost or generation != gen:
                        seg.reset()
                        clips.forget_draft()
                        tail = b""
                        emit("overload", {})
                    generation, last_packet = gen, when
                    tail += raw
                    while len(tail) >= block:
                        frame, tail = tail[:block], tail[block:]
                        mono = (
                            np.frombuffer(frame, dtype="<i2")
                            .reshape(samples, channels)
                            .mean(axis=1)
                        )
                        speech_likely = True
                        untreated = None
                        if denoise_enabled():
                            untreated = mono.astype("<i2").tobytes()
                            if enhancer is None:
                                enhancer = SpeechFilter(samples)
                            mono, speech_likely = enhancer.apply(mono)
                        elif enhancer:
                            enhancer.close()
                            enhancer = None
                        short = np.interp(vad_grid, source_grid, mono).astype("<i2")
                        voiced = np.max(np.abs(mono)) > 70 and vad.is_speech(
                            short.tobytes(), 16000
                        )
                        put(
                            seg.feed(
                                mono.astype("<i2").tobytes(),
                                voiced and speech_likely,
                                when,
                                live_enabled(),
                                untreated,
                            )
                        )
            except Exception as exc:  # noqa: BLE001 - forward capture thread failures.
                errors.put(exc)
            finally:
                if enhancer:
                    enhancer.close()

        thread = threading.Thread(target=segment, daemon=True)
        stream = api.open(
            format=pa.paInt16,
            channels=channels,
            rate=rate,
            input=True,
            input_device_index=device["index"],
            frames_per_buffer=samples,
            stream_callback=receive,
            start=False,
        )
        try:
            thread.start()
            stream.start_stream()
            emit(
                "ready",
                {
                    "device": device["name"],
                    "rate": rate,
                    "channels": channels,
                    "warmup_s": round(time.monotonic() - started, 2),
                },
            )
            while not stop.is_set():
                if not errors.empty():
                    raise errors.get()
                if not stream.is_active():
                    raise RuntimeError(
                        "Playback endpoint disconnected. Stop and restart after selecting an output."
                    )
                try:
                    clip = clips.get(timeout=0.12)
                except queue.Empty:
                    continue
                t = time.monotonic()
                if clip.draft and (not live_enabled() or t - clip.last_voice > 1.0):
                    continue
                source = source_for_caption()

                def obsolete(segment=clip.segment, lang=source):
                    return (
                        stop.is_set()
                        or not live_enabled()
                        or lang != source_for_caption()
                        or (
                            display.key == (segment, target, lang)
                            and display.last is not None
                            and clips.final_waiting(segment)
                        )
                    )

                if clip.draft and obsolete():
                    continue
                line, original, missing = translate(
                    samples16(clip.raw),
                    source,
                    clip.draft,
                    obsolete if clip.draft else None,
                )
                if clip.draft and obsolete():
                    continue  # Never publish an intentionally abbreviated decoding.
                if (
                    missing
                    and clip.untreated is not None
                    and not stop.is_set()
                    and not clips.final_waiting(clip.segment)
                ):
                    retry, transcript, _ = translate(samples16(clip.untreated), source)
                    if spoken_hours(transcript) == missing and agrees(
                        retry, missing, original
                    ):
                        line = retry
                if line and not stop.is_set():
                    now = time.monotonic()
                    if clip.draft and (
                        not live_enabled() or source != source_for_caption()
                    ):
                        continue
                    if not display.accept(
                        clip,
                        target,
                        source,
                        line,
                        original,
                        now,
                        clips.final_waiting(clip.segment),
                    ):
                        continue
                    emit(
                        "caption",
                        {
                            "text": line,
                            "original": original,
                            "source": source,
                            "draft": clip.draft,
                            "segment": clip.segment,
                            "duration_s": round(len(clip.raw) / 2 / rate, 2),
                            "inference_s": round(now - t, 2),
                            "after_voice_s": round(now - clip.last_voice, 2),
                        },
                    )
        finally:
            capture_stop.set()
            stream.close()
            if thread.is_alive():
                thread.join(2)
