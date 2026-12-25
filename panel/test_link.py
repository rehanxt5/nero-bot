#!/usr/bin/env python3
"""Does the control panel's USB link do right by the firmware? No board needed.

A fake bench 11 on a pseudo-terminal prints the same boot banner, command
echoes and 3 s stats lines as the real one. The test restarts it where the
panel's open would (the real chip reboots behind that open), can hold its
banner back, and can make it deaf — still printing, but taking no input, the
state the real board was once found in (see SerialLink in server.py).

Checked:
  boot      commands made while the chip boots reach it only once its banner
            is up and settled, never earlier, in order and without repeats
  confirm   a command counts as delivered only when the firmware echoes it;
            the pin is "pending" until then, and a boot preview is not cut
            short by the board reporting its ordinary state
  stall     a deaf board gets the command three times, then the link is
            reported stalled with the pin kept and the eyes back on what the
            board really shows; later commands are tried once, not left
            pending; it clears when the board answers, and after a replug the
            pin is re-applied and confirmed
  pipeline  the same through the pipeline's own events
  no link   a command with no port is reported as not sent

    .venv/bin/python panel/test_link.py
"""
from __future__ import annotations

import io
import os
import pty
import select
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline.transport.serial_bot import CMDS  # noqa: E402
from panel.server import BOOT_SETTLE_S, PREVIEW_HOLD_S, STALL_S, Panel  # noqa: E402

ECHO = {v.encode(): k for k, v in CMDS.items()}          # b'd' -> 'sad'
HELP = ("[bench11] o=boot i=idle l=listen t=think h=happy d=sad v=speak !=alert z=standby "
        "c=curious u=surprised y=sleepy b=blink s=sound p=chime ?=help")


class FakeBot:
    """bench 11 on a pty.

    `reset()` is what the panel's open does to the real chip. Until the banner
    comes, a byte that arrives is counted in `early` and dropped. `deaf` is
    the board with its USB input side locked up: it keeps printing stats and
    takes nothing (`taken` still records what the host sent).
    """

    ROM = ("ESP-ROM:esp32c3-api1-20210207", "Build:Feb  7 2021",
           "rst:0x15 (USB_UART_CHIP_RESET),boot:0xc (SPI_FAST_FLASH_BOOT)", "entry 0x403cbf10")

    def __init__(self, boot_s: float = 0.25, deaf: bool = False) -> None:
        self.master, self.slave = pty.openpty()
        self.port = os.ttyname(self.slave)
        self.boot_s = boot_s
        self.deaf = deaf
        self.state = "listening"
        self.rx = bytearray()          # what reached the firmware, in order
        self.taken = bytearray()       # what the host wrote, deaf or not
        self.early = 0                 # bytes that arrived before the banner
        self.first_after: float | None = None    # banner -> first byte, seconds
        self.up_at = time.monotonic()  # the last banner; it is running now
        self._boot_at = 0.0            # when the next banner is due
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def reset(self) -> None:
        self._boot_at = time.monotonic() + self.boot_s
        self.up_at = None
        self.state = "listening"
        self._say(self.ROM)

    def close(self) -> None:
        self._stop.set()
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass

    def _say(self, lines) -> None:
        os.write(self.master, ("\r\n" + "\r\n".join(lines) + "\r\n").encode())

    def _run(self) -> None:
        stats_at = time.monotonic() + 3.0
        echo, echo_at = [], 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if self._boot_at and now >= self._boot_at:      # the banner; loop() reads after setup()
                self._boot_at, self.up_at = 0.0, now
                self._say(("Alphecca bench 11 — eyes + sound   (160 MHz, bit delay 200 cycles)",
                           "[bench11] listening eyes, sound OFF (press 's' to enable)", HELP))
            if echo and now >= echo_at:
                self._say(echo)
                echo = []
            if now >= stats_at:                             # what the readouts are fed from
                stats_at = now + 3.0
                self._say((f"[eyes] 10.3 fps   send L 34.0 ms   R 61.0 ms   h=70 {self.state}"
                           "   pcm=0 B  played=0  drop=0",))
            try:
                if not select.select([self.master], [], [], 0.01)[0]:
                    continue
                data = os.read(self.master, 4096)
            except OSError:                                 # close() pulled the pty away
                break
            self.taken += data
            if self.deaf:
                continue
            if self.up_at is None or now < self.up_at:
                self.early += len(data)
                continue
            if self.first_after is None:
                self.first_after = now - self.up_at
            self.rx += data
            for b in data:
                name = ECHO.get(bytes([b]))
                if name:
                    echo.append("[eyes] boot animation (loop)" if name == "boot" else f"[eyes] {name}")
                    echo_at = now + 0.04                   # the firmware answers next loop()
                if name not in (None, "blink", "boot"):
                    self.state = name


def wait(cond, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def preview_boot(p: Panel) -> bool:
    """The firmware reports its ordinary state while the boot animation plays,
    so the board's own report must not end the preview early."""
    p.emotion("happy")
    wait(lambda: p.snapshot()["pending"] is None and p.eye == "happy", 3)
    p.state("boot")
    time.sleep(PREVIEW_HOLD_S - 1.5)               # a stats line or two
    kept = p.eye == "boot"
    wait(lambda: p.eye != "boot", 3)
    return kept and p.eye == "happy"


def main() -> int:
    failures = 0

    def check(name: str, ok: bool, detail: str = "") -> None:
        nonlocal failures
        failures += not ok
        print(f"[link] {'ok  ' if ok else 'FAIL'} {name}{' — ' + detail if detail and not ok else ''}",
              flush=True)

    bots = []

    def start(bot: FakeBot) -> Panel:
        bots.append(bot)
        p = Panel(bot.port, [], probe_searxng=False)
        p.link.hold()
        wait(lambda: p.link.mode == "direct", 4)
        return p

    def said(p: Panel, text: str) -> bool:
        return any(text in line for _, line in p.term.lines)

    # ------------------------------------------------------------------ boot
    bot = FakeBot()
    p = start(bot)
    check("boot: the panel opens the port", p.link.mode == "direct", p.link.detail)
    bot.reset()                                   # the open restarted the chip
    for name in ("happy", "sad", "sad", "curious"):   # the second 'sad' is what a resend looks like
        p.emotion(name)
    check("boot: nothing is confirmed while the chip is still booting",
          p.snapshot()["pending"] is not None)
    wait(lambda: p.snapshot()["pending"] is None, 4)
    s = p.snapshot()
    check("boot: the firmware echoes the last command and that is what shows",
          s["eye"] == s["pin"] == "curious", f"eye={s['eye']} pin={s['pin']}")
    check("boot: nothing reached the chip before its banner", bot.early == 0, f"{bot.early} byte(s)")
    check(f"boot: the first write waited for the banner plus {BOOT_SETTLE_S:.1f} s",
          bot.first_after is not None and bot.first_after >= BOOT_SETTLE_S - 0.05,
          f"first byte {bot.first_after} s after the banner")
    check("boot: the commands came out once each, in order",
          bytes(bot.rx) == b"hdc", f"got {bytes(bot.rx)!r}")
    check("boot: link not stalled", s["link"]["stalled"] is False)
    p.emotion("auto")
    wait(lambda: p.snapshot()["pending"] is None and p.eye == "idle", 3)
    check("boot: Auto rests the face on idle", p.pin is None and p.eye == "idle")
    check("boot: a boot preview outlives the board's ordinary-state report, then the pin returns",
          preview_boot(p))

    # ----------------------------------------------------------------- stall
    bot = FakeBot(deaf=True)
    p = start(bot)
    bot.reset()
    time.sleep(0.9)
    p.emotion("curious")
    check("stall: the pin is pending until the firmware answers",
          p.snapshot()["pending"] == "curious")
    check("stall: a board that takes nothing is reported stalled",
          wait(lambda: p.stalled, STALL_S + 2))
    time.sleep(0.2)
    s = p.snapshot()
    check("stall: the pin is kept, nothing left pending", s["pin"] == "curious" and s["pending"] is None)
    check("stall: the link carries the flag for the page", s["link"]["stalled"] is True)
    check("stall: sent once, then twice more", bytes(bot.taken) == b"ccc", f"host wrote {bytes(bot.taken)!r}")
    check("stall: the terminal says what to do", said(p, "USB link stalled") and said(p, "replug"))
    check("stall: stats still arrive from a deaf board", wait(lambda: p.stats is not None, 4))
    check("stall: the eyes go back to what the board really shows",
          p.eye == "listening", f"eye={p.eye}")
    p.emotion("sad")                           # the link is known stalled: tried once, not left pending
    check("stall: a pin is still pending while it is tried", p.snapshot()["pending"] == "sad")
    check("stall: …and dropped from pending when nothing answers, the link staying stalled",
          wait(lambda: p.snapshot()["pending"] is None, STALL_S + 2) and p.stalled and p.pin == "sad")
    check("stall: a stalled link is not told twice", sum("USB link stalled" in l for _, l in p.term.lines) == 1)
    p.pin = None                               # as if Auto had been pressed before the link stalled

    bot.deaf = False                               # it starts answering again
    p.blink()
    check("stall: any echo clears it", wait(lambda: not p.stalled and p.snapshot()["pending"] is None, 3)
          and said(p, "takes commands again"))

    bot.deaf = True
    p.emotion("sad")
    wait(lambda: p.stalled, STALL_S + 2)
    p.link.release("unplugged")                    # a replug: the port goes and comes back
    bot.deaf = False
    p.link.hold()
    bot.reset()
    check("stall: after a replug the link is back and the pin is re-applied and confirmed",
          wait(lambda: p.link.mode == "direct" and not p.stalled
               and p.snapshot()["pending"] is None and p.eye == "sad", 5),
          f"mode={p.link.mode} stalled={p.stalled} pending={p.snapshot()['pending']} eye={p.eye}")
    check("stall: the re-applied pin reached the chip once", bytes(bot.rx) == b"bd", f"{bytes(bot.rx)!r}")

    # -------------------------------------------------------------- pipeline
    p.link.release("the pipeline has the port")
    wait(lambda: p.link.mode == "closed", 3)
    p.pipe.state = "running"                       # stand-in for a live pipeline
    p.on_event({"kind": "sent", "state": "happy"})  # SerialBot wrote 'h'
    check("pipeline: a written command is pending until the firmware echoes it",
          p.snapshot()["pending"] == "happy")
    p.pipe._pump(io.BytesIO(b"[eyes] -> happy\n[bot] [eyes] happy\n"), "out")   # its stdout
    check("pipeline: the echo on the pipeline's output confirms it",
          p.snapshot()["pending"] is None and not p.stalled)
    p.on_event({"kind": "sent", "state": "sad"})
    check("pipeline: no echo there is a stalled link too",
          wait(lambda: p.stalled, STALL_S + 2) and said(p, "Run again"))
    p.pipe.state = "stopped"

    # --------------------------------------------------------------- no link
    p.emotion("happy")
    check("no link: the command is reported as not sent",
          said(p, "not sent — no link to the bot") and p.pin == "happy")

    p.shutdown()
    for b in bots:
        b.close()
    time.sleep(0.05)
    print("[link] PASS — boot gating, confirmed delivery and stall detection hold"
          if not failures else f"[link] FAIL — {failures} check(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
