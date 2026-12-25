"""Virtual bot — plays 24k PCM through laptop speakers and mirrors the
actually-played samples into the AEC reference. Stands in for the real bot."""
from __future__ import annotations

import queue
import time

import numpy as np
import sounddevice as sd

from ..config import OUT_RATE, SPK_DEVICE


class VirtualBot:
    def __init__(self, aec) -> None:
        self.aec = aec
        self.q: queue.Queue[bytes] = queue.Queue(maxsize=200)
        self._buf = bytearray()
        self.stream: sd.RawOutputStream | None = None
        self.chunks_enqueued = 0
        self.underruns = 0
        self.first_play_time: float | None = None

    def _callback(self, outdata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            self.underruns += 1
        need = frames * 2
        while len(self._buf) < need:
            try:
                self._buf += self.q.get_nowait()
            except queue.Empty:
                break
        have = min(need, len(self._buf))
        played = bytes(self._buf[:have])
        chunk = played + bytes(need - have)  # zero-pad underruns
        outdata[:] = chunk
        del self._buf[:have]
        if played:
            self.aec.feed_ref(played)
            if self.first_play_time is None:
                x = np.frombuffer(played, np.int16)
                if int(np.max(np.abs(x.astype(np.int32)))) > 300:
                    self.first_play_time = time.perf_counter()

    def start(self) -> None:
        self.stream = sd.RawOutputStream(
            samplerate=OUT_RATE,
            channels=1,
            dtype="int16",
            blocksize=480,  # 20 ms @24 kHz
            device=SPK_DEVICE,
            callback=self._callback,
        )
        self.stream.start()

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def enqueue(self, pcm24: bytes) -> None:
        self.chunks_enqueued += 1
        try:
            self.q.put_nowait(pcm24)
        except queue.Full:
            self.underruns += 1

    @property
    def speaking(self) -> bool:
        """True while laptop speakers still have samples to play."""
        return not self.q.empty() or len(self._buf) > 0

    def flush(self) -> None:
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        self._buf.clear()

    def end_turn(self) -> None:
        pass
