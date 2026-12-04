"""Stateful, CPU-only RNNoise for 20 ms playback blocks."""

import ctypes
from pathlib import Path

import numpy as np
import torch
from torchaudio.transforms import Resample


class SpeechFilter:
    def __init__(self, samples):
        dll = Path(__file__).resolve().parent / "rnnoise-runtime/pyrnnoise/rnnoise.dll"
        try:
            self.lib = ctypes.CDLL(str(dll))
        except OSError as exc:
            raise RuntimeError(
                "Speech denoising is unavailable. Turn it off or install the Seamless component."
            ) from exc
        ptr = ctypes.POINTER(ctypes.c_float)
        self.ptr = ptr
        self.lib.rnnoise_create.argtypes = [ctypes.c_void_p]
        self.lib.rnnoise_create.restype = ctypes.c_void_p
        self.lib.rnnoise_destroy.argtypes = [ctypes.c_void_p]
        self.lib.rnnoise_destroy.restype = None
        self.lib.rnnoise_process_frame.argtypes = [ctypes.c_void_p, ptr, ptr]
        self.lib.rnnoise_process_frame.restype = ctypes.c_float
        if self.lib.rnnoise_get_frame_size() != 480:
            raise RuntimeError("Unsupported RNNoise frame size.")
        self.state = self.lib.rnnoise_create(None)
        if not self.state:
            raise MemoryError("Could not initialize speech denoising.")
        self.to_48 = Resample(samples, 960) if samples != 960 else None
        self.from_48 = Resample(960, samples) if samples != 960 else None
        self.hold = 0

    def apply(self, mono):
        frame = np.asarray(mono, dtype=np.float32)
        frame = (
            self.to_48(torch.from_numpy(frame)).numpy()
            if self.to_48 is not None
            else frame.copy()
        )
        frame = np.ascontiguousarray(frame)
        if frame.size != 960:
            raise ValueError("Invalid RNNoise playback block.")
        probability = 0.0
        for half in (frame[:480], frame[480:]):
            ptr = half.ctypes.data_as(self.ptr)
            probability = max(
                probability, self.lib.rnnoise_process_frame(self.state, ptr, ptr)
            )
        self.hold = 8 if probability >= 0.22 else max(0, self.hold - 1)
        if self.from_48 is not None:
            frame = self.from_48(torch.from_numpy(frame)).numpy()
        return frame.clip(-32768, 32767), self.hold > 0

    def close(self):
        if self.state:
            self.lib.rnnoise_destroy(self.state)
            self.state = None
