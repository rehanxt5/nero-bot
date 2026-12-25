"""Microphone capture — 16 kHz mono int16, 20 ms frames (thread-safe queue)."""
from __future__ import annotations

import queue as queue_mod

import sounddevice as sd

from ..config import FRAME_SAMPLES, IN_RATE, MIC_DEVICE


class MicCapture:
    def __init__(self) -> None:
        self._q: queue_mod.Queue[bytes] = queue_mod.Queue(maxsize=400)
        self._stream: sd.RawInputStream | None = None
        self.dropped = 0
        self.frames_sent = 0

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            print(f"[mic] {status}")
        data = bytes(indata)
        try:
            self._q.put_nowait(data)
        except queue_mod.Full:
            self.dropped += 1

    def start(self) -> None:
        self._stream = sd.RawInputStream(
            samplerate=IN_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SAMPLES,
            device=MIC_DEVICE,
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def get_nowait(self) -> bytes | None:
        """Thread-safe drain: returns the oldest buffered frame, or None."""
        try:
            frame = self._q.get_nowait()
        except queue_mod.Empty:
            return None
        self.frames_sent += 1
        return frame
