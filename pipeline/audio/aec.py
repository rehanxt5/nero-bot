"""Echo cancellation front-end.

Modes:
  speex — Speex AEC via pyaec (native, ~0.7% CPU); default
  webrtc — WebRTC AudioProcessing (AEC3 + NS + AGC); needs webrtc-audio-processing
  gate   — dependency-free energy gate (last-resort fallback)
  off    — passthrough

The playback reference must be fed via feed_ref() with the samples that are
*actually played*, so the canceller sees the true echo source. SerialBot feeds
it from its paced writer (24 kHz); MicCapture runs at 16 kHz, so feed_ref
resamples 24k -> 16k on the fly.
"""
from __future__ import annotations

import collections

import numpy as np

from ..config import AEC_MODE, FRAME_MS, IN_RATE, REF_DELAY_MS

_SUB = 320  # 10 ms of int16 mono @16 kHz (160 samples * 2 bytes)


class Passthrough:
    def feed_ref(self, frame: bytes) -> None:
        pass

    def process(self, frame: bytes) -> bytes:
        return frame


class GateAec:
    """Attenuate mic frames whose energy is explained by playback."""

    def __init__(self, margin: float = 2.0, hold_frames: int = 8) -> None:
        self.margin = margin
        self.hold_frames = hold_frames
        self._hold = 0
        self.ref_rms = 0.0

    def feed_ref(self, frame: bytes) -> None:
        x = np.frombuffer(frame, np.int16).astype(np.float64)
        if len(x):
            self.ref_rms = float(np.sqrt(np.mean(x**2)))

    def process(self, frame: bytes) -> bytes:
        x = np.frombuffer(frame, np.int16)
        mic_rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2))) + 1e-6
        playing = self.ref_rms > 300
        if playing and mic_rms < self.margin * max(self.ref_rms * 0.10, 150):
            self._hold = self.hold_frames
            return (x.astype(np.float32) * 0.05).astype(np.int16).tobytes()
        if self._hold > 0:
            self._hold -= 1
            return (x.astype(np.float32) * 0.2).astype(np.int16).tobytes()
        return frame


class WebRtcAec:
    """WebRTC AudioProcessingModule wrapper (operates on 10 ms sub-frames)."""

    def __init__(self) -> None:
        import webrtc_audio_processing as wap

        self.apm = wap.AudioProcessingModule(
            high_pass_filter=True,
            echo_cancellation=True,
            noise_suppression=True,
            gain_controller1=True,
            gain_controller2=True,
            suppression_level=2,
        )
        self.apm.set_stream_delay(REF_DELAY_MS)
        self._n_sub = FRAME_MS // 10
        self._ref: collections.deque[bytes] = collections.deque(maxlen=64)

    def feed_ref(self, frame: bytes) -> None:
        # 24 kHz output -> the APM wants 16 kHz; keep the resampler shared.
        y = _resample_24k_to_16k(frame)
        for i in range(0, len(y), _SUB):
            self._ref.append(y[i : i + _SUB])

    def process(self, frame: bytes) -> bytes:
        for _ in range(self._n_sub):
            ref = self._ref.popleft() if self._ref else bytes(_SUB)
            self.apm.process_reverse_stream(ref)
        out = bytearray()
        data = bytes(frame)
        for i in range(0, len(data), _SUB):
            out += self.apm.process_stream(data[i : i + _SUB])
        return bytes(out)


def _resample_24k_to_16k(pcm24: bytes) -> bytes:
    """Exact 2/3 rate conversion (24 kHz -> 16 kHz), linear phase 0/1.5/3…

    Called with arbitrary Gemini chunk sizes, so keep the 0-2 sample remainder
    in the caller. This helper is stateless and drops it; use ReferenceResampler
    for streaming.
    """
    x = np.frombuffer(pcm24, np.int16)
    n3 = (len(x) // 3) * 3
    if not n3:
        return b""
    g = x[:n3].reshape(-1, 3).astype(np.int32)
    out = np.empty(n3 * 2 // 3, np.int16)
    out[0::2] = g[:, 0].astype(np.int16)
    out[1::2] = ((g[:, 1] + g[:, 2]) // 2).astype(np.int16)
    return out.tobytes()


class SpeexAec:
    """Speex MDF echo canceller (pyaec): strong, tiny, no build dependencies.

    The adaptive filter spans `filter_length / 16 kHz` seconds, so the USB +
    I2S + room delay (~50-150 ms) is absorbed without manual alignment.
    """

    def __init__(self, frame_samples: int = 320, filter_length: int = 4096) -> None:
        import pyaec

        self.frame_samples = frame_samples
        self.aec = pyaec.Aec(frame_samples, filter_length, IN_RATE, True)
        self._refq: collections.deque[np.ndarray] = collections.deque(maxlen=64)
        self._refbuf = np.zeros(0, np.int16)
        self._rem = np.zeros(0, np.int16)   # leftover 24k samples (0..2)

    # 24 kHz playback bytes -> 16 kHz reference frames, streaming
    def feed_ref(self, pcm24: bytes) -> None:
        if not pcm24:
            return
        x = np.frombuffer(pcm24, np.int16)
        if self._rem.size:
            x = np.concatenate((self._rem, x))
        n3 = (len(x) // 3) * 3
        if n3:
            g = x[:n3].reshape(-1, 3).astype(np.int32)
            y = np.empty(n3 * 2 // 3, np.int16)
            y[0::2] = g[:, 0].astype(np.int16)
            y[1::2] = ((g[:, 1] + g[:, 2]) // 2).astype(np.int16)
            self._refbuf = np.concatenate((self._refbuf, y))
            while len(self._refbuf) >= self.frame_samples:
                self._refq.append(self._refbuf[: self.frame_samples].copy())
                self._refbuf = self._refbuf[self.frame_samples :]
        self._rem = x[n3:].copy()

    def process(self, frame: bytes) -> bytes:
        mic = np.frombuffer(frame, np.int16)
        n = self.frame_samples
        if len(mic) != n:                      # pad/trim to one AEC frame
            mic = np.pad(mic, (0, max(0, n - len(mic))))[:n]
        ref = self._refq.popleft() if self._refq else np.zeros(n, np.int16)
        out = self.aec.cancel_echo(mic.tolist(), ref.tolist())
        return np.asarray(out, np.int16).tobytes()


def create_aec(mode: str | None = None):
    mode = (mode or AEC_MODE).lower()
    if mode == "speex":
        try:
            return SpeexAec()
        except Exception as exc:  # missing pyaec / native lib
            print(f"[aec] speex mode unavailable ({exc!r}); using gate fallback")
            return GateAec()
    if mode == "webrtc":
        try:
            return WebRtcAec()
        except Exception as exc:  # missing package or API drift
            print(f"[aec] webrtc mode unavailable ({exc!r}); using gate fallback")
            return GateAec()
    if mode == "gate":
        return GateAec()
    return Passthrough()
