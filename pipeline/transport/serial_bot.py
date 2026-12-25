"""Serial bot — streams 24k PCM16 to the Glyph C3 over USB serial; the C3
plays it through the MAX98357A + speaker and shows the eye state.

USB CDC has no flow control, so raw PCM loses alignment the moment a byte
drops (=> loud fuzz). We send framed packets instead:

    A5 A5 <len_lo> <len_hi> <crc8> <payload…>      (payload = 20 ms PCM16 mono)

The firmware validates CRC and resyncs on any bad frame, so a lost byte
costs one click instead of wrecking the stream. Between frames, single ASCII
chars drive the eyes ('i' idle, 'l' listening, 't' thinking, 'v' speaking …).

USB also has no playback clock, so the writer paces packets at exactly 20 ms
and keeps a small prebuffer — otherwise Gemini's bursts would either overflow
the C3's serial ring or play back faster than real time. Volume is scaled HERE
so the AEC reference matches what the room hears.
"""
from __future__ import annotations

import collections
import glob
import queue
import struct
import threading
import time

import numpy as np

from ..config import OUT_RATE  # noqa: F401  (documents the stream format)

SYNC = b"\xa5\xa5"
CHUNK = 960              # bytes of PCM per frame (480 samples = 20 ms @ 24 kHz)
FRAME_S = CHUNK / 2 / OUT_RATE
PREBUFFER_S = 0.060      # ~3 frames before playback starts

# eye state -> firmware serial command (see bench 11 handleCommand)
CMDS = {"boot": "o", "idle": "i", "listening": "l", "thinking": "t",
        "happy": "h", "sad": "d", "speaking": "v", "interrupted": "!",
        "standby": "z", "curious": "c", "surprised": "u", "sleepy": "y",
        "blink": "b"}


def crc8(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if (c & 0x80) else (c << 1) & 0xFF
    return c


def frame(payload: bytes) -> bytes:
    return SYNC + struct.pack("<H", len(payload)) + bytes((crc8(payload),)) + payload


def find_port(preferred: str | None = None) -> str:
    if preferred:
        return preferred
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    if not ports:
        raise SystemExit(
            "[serial-bot] no /dev/cu.usbmodem* port found — is the Glyph plugged in?")
    return ports[0]


class SerialBot:
    """Duck-types VirtualBot: start/stop/enqueue + stats attributes."""

    def __init__(self, aec, port: str | None = None, volume: float = 0.2,
                 on_line=None, on_send=None) -> None:
        self.aec = aec
        self.volume = max(0.0, min(1.0, volume))
        self.port = find_port(port)
        self.on_line = on_line          # every firmware line, stats included
        self.on_send = on_send          # every eye command actually written
        self.q: queue.Queue[bytes] = queue.Queue(maxsize=300)
        self.chunks_enqueued = 0
        self.underruns = 0
        self.first_play_time: float | None = None
        self.lines: collections.deque[str] = collections.deque(maxlen=100)
        self._carry = b""
        self._ser = None
        self._running = False
        self._wlock = threading.Lock()
        self._state: str | None = None
        self._last_audio_t = 0.0
        self._last_write_t = 0.0        # last PCM frame written (for `speaking`)
        self._writer: threading.Thread | None = None
        self._reader: threading.Thread | None = None

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        import serial  # pyserial

        self._ser = serial.Serial(self.port, 115200, timeout=0.1, write_timeout=5)
        try:                                  # keep the C3 out of reset
            self._ser.dtr = False
            self._ser.rts = False
        except Exception:
            pass
        self._running = True
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._writer = threading.Thread(target=self._write_loop, daemon=True)
        self._writer.start()
        time.sleep(0.35)                      # let the C3 finish booting
        self.set_state("listening")
        print(f"[serial-bot] open {self.port}  volume={self.volume:.0%}  "
              f"framed 20 ms packets, paced")

    def stop(self) -> None:
        self._running = False
        for t in (self._writer, self._reader):
            if t is not None:
                t.join(timeout=2)
        self._writer = self._reader = None
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    # ------------------------------------------------------------------- output
    def _write(self, data: bytes) -> None:
        with self._wlock:
            if self._ser is None:
                raise RuntimeError("serial port is closed")
            self._ser.write(data)

    def set_state(self, name: str) -> bool:
        """Send the eye state to the firmware (no-op if unchanged)."""
        ch = CMDS.get(name)
        if ch is None or ch == self._state:
            return ch is not None
        try:
            self._write(ch.encode())
            self._state = ch
            if self.on_send is not None:
                self.on_send(name)      # the control panel waits for the firmware's echo
            return True
        except Exception as exc:
            print(f"[serial-bot] state '{name}' failed: {exc!r}")
            return False

    def blink(self) -> None:
        """One blink now ('b' is an action, not an eye state)."""
        try:
            self._write(b"b")
            if self.on_send is not None:
                self.on_send("blink")
        except Exception as exc:
            print(f"[serial-bot] blink failed: {exc!r}")

    def flush(self) -> None:
        """Drop queued audio and tell the firmware to empty its PCM ring."""
        self._carry = b""
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
        try:
            self._write(b"x")
        except Exception:
            pass

    def end_turn(self) -> None:
        """Pad the last partial packet so the tail of the reply is played."""
        if self._carry:
            self._put_payload(self._carry + bytes(CHUNK - len(self._carry)))
            self._carry = b""

    def enqueue(self, pcm24: bytes) -> None:
        self.chunks_enqueued += 1
        self._last_audio_t = time.perf_counter()
        if self.volume < 1.0 and len(pcm24):
            x = np.frombuffer(pcm24, np.int16).astype(np.int32)
            x = (x * int(round(self.volume * 100))) // 100
            pcm24 = x.astype(np.int16).tobytes()
        self._carry += pcm24
        while len(self._carry) >= CHUNK:
            self._put_payload(self._carry[:CHUNK])
            self._carry = self._carry[CHUNK:]

    @property
    def speaking(self) -> bool:
        """True while the bot still has audio to play (queue or short tail)."""
        return not self.q.empty() or (time.perf_counter() - self._last_write_t) < 0.3

    def _put_payload(self, payload: bytes) -> None:
        try:
            self.q.put_nowait(payload)
        except queue.Full:
            self.underruns += 1

    # ------------------------------------------------------------------ threads
    def _write_loop(self) -> None:
        next_t: float | None = None
        while self._running:
            try:
                payload = self.q.get(timeout=0.05)
            except queue.Empty:
                next_t = None
                continue
            if self.q.empty():                # stream just started (or ran dry)
                time.sleep(PREBUFFER_S)
            now = time.perf_counter()
            if next_t is None or now - next_t > 0.25:
                next_t = now
            if next_t > now:
                time.sleep(next_t - now)
            try:
                self._write(frame(payload))
                self._last_write_t = time.perf_counter()
                if self.aec is not None:
                    self.aec.feed_ref(payload)
                if self.first_play_time is None:
                    peak = int(np.max(np.abs(np.frombuffer(payload, np.int16))))
                    if peak > 300:
                        self.first_play_time = time.perf_counter()
            except Exception as exc:          # port vanished / reset
                print(f"[serial-bot] write failed: {exc!r}")
                self.underruns += 1
                next_t = None
                continue
            next_t += FRAME_S

    def _read_loop(self) -> None:
        while self._running:
            try:
                line = self._ser.readline()
            except Exception:
                return
            if not line:
                continue
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            self.lines.append(text)
            if self.on_line is not None:
                self.on_line(text)            # control panel reads the stats here
            if "fps" not in text:             # keep the 3 s stat spam out
                print(f"[bot] {text}")
