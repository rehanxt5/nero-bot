"""Alphecca / Nero control panel — runs the live pipeline and serves the GUI.

    ./.venv/bin/python -m panel            # then open http://127.0.0.1:8791

One process owns the bot's USB link at a time. While the pipeline is stopped
that is this server, so the emotion buttons write the firmware's command chars
straight to the bot (the job tools/eye_bridge.py used to do); Run hands the
link to the pipeline and Stop takes it back. The terminal pane gets the
pipeline's stdout line for line — what a terminal run prints — plus this
server's own [panel] lines.

Routes (same origin only):
    GET  /               the control panel (panel/index.html)
    GET  /api/status     one JSON snapshot
    GET  /events         Server-Sent Events: a snapshot, then everything live
    POST /api/run        start the pipeline (no time limit)
    POST /api/stop       stop it — SIGINT, i.e. the pipeline's own clean shutdown
    POST /api/emotion    {"name": "happy" | … | "auto"}      pin or release
    POST /api/state      {"name": "thinking" | … | "boot"}   preview a state
    POST /api/blink      one blink now
    POST /api/searxng    re-probe SearXNG now
"""
from __future__ import annotations

import argparse
import collections
import errno
import glob
import json
import os
import queue
import select
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from pipeline.config import AEC_MODE, BOT_VOLUME, MIC_DEVICE, MODEL_ID, SEARXNG_URL, SERIAL_PORT
from pipeline.main import EYE_CMD, PINNABLE, PREVIEWABLE, STATS_RE
from pipeline.transport.serial_bot import CMDS as FW_CMDS

FW_NAMES = {ch: name for name, ch in FW_CMDS.items()}

ROOT = Path(__file__).resolve().parents[1]
PAGE = Path(__file__).with_name("index.html")

EYE_STATES = set(EYE_CMD.values()) | {"boot"}
PREVIEW_HOLD_S = 6.0            # = pipeline.state.PREVIEW_HOLD
STOP_GRACE_S = 12.0             # SIGINT -> the pipeline's own cleanup gets this long
LINK_POLL_S = 1.0
BOOT_SETTLE_S = 0.3             # banner seen: setup() is still running, give it this long
BOOT_GRACE_S = 1.5              # no banner at all after an open: send anyway
CONFIRM_S = 0.6                 # the firmware echoes a command within a frame or two
STALL_S = 2.0                   # no echo, even after a resend: the link has stalled
SEARXNG_OFF = {"state": "off", "detail": "not probed", "url": "", "results": None,
               "ms": None, "mcp": "off", "mcp_detail": "", "checked": 0,
               "server": "", "server_source": ""}   # only a Panel built without the probe
MAX_BODY = 4096

# SearXNG: the local metasearch behind the bot's web_search and the host's
# `searxng` MCP server. /healthz is free, a real search is not, so the full
# probe runs at start, every FULL_EVERY_S, and on request; /healthz in between.
HEALTH_EVERY_S = 10.0
FULL_EVERY_S = 120.0
MCP_EVERY_S = 600.0
MCP_CONFIG = Path.home() / ".zcode" / "cli" / "config.json"
PROBE_QUERY = "alphecca star brightness"


class Busy(RuntimeError):
    pass


def load_mcp_server(name: str = "searxng") -> dict:
    """How the host starts the `searxng` MCP server (command, args, env).

    Only that entry is read; nothing else in the config is looked at or kept.
    Falls back to the public wrapper against the pipeline's own SearXNG URL.
    """
    try:
        servers = json.loads(MCP_CONFIG.read_text()).get("mcp", {}).get("servers", {})
    except (OSError, ValueError, AttributeError):
        servers = {}
    srv = servers.get(name) if isinstance(servers, dict) else None
    if isinstance(srv, dict) and srv.get("command"):
        return {"command": srv["command"], "args": list(srv.get("args") or []),
                "env": dict(srv.get("env") or {}), "source": "zcode config"}
    return {"command": "npx", "args": ["-y", "mcp-searxng-public"],
            "env": {"SEARXNG_BASE_URL": SEARXNG_URL.replace("127.0.0.1", "localhost"),
                    "DEFAULT_LANGUAGE": "en"},
            "source": "default"}


def mcp_handshake(server: dict, timeout: float = 25.0) -> tuple[bool, str]:
    """Start the MCP server the way its host does and complete `initialize`."""
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "alphecca-panel", "version": "1"}}}
    env = {**os.environ, **server["env"]}
    try:
        proc = subprocess.Popen([server["command"], *server["args"]], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env, start_new_session=True)
    except OSError as exc:
        return False, f"cannot start {server['command']}: {exc.strerror}"
    try:
        proc.stdin.write(json.dumps(init).encode() + b"\n")
        proc.stdin.flush()
        deadline = time.monotonic() + timeout
        fd = proc.stdout.fileno()
        buf = b""
        while True:
            for line in buf.split(b"\n"):
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == 1 and "result" in msg:
                    info = (msg["result"] or {}).get("serverInfo") or {}
                    return True, info.get("name") or "server answered initialize"
            buf = b""
            left = deadline - time.monotonic()
            if left <= 0:
                return False, f"no answer to initialize in {timeout:.0f} s"
            if not select.select([fd], [], [], left)[0]:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                return False, "server exited before answering"
            buf += chunk
    finally:
        try:
            proc.stdin.close()                 # MCP stdio servers exit on EOF
        except OSError:
            pass
        for sig, grace in ((signal.SIGTERM, 1.5), (signal.SIGKILL, 2.0)):
            try:
                os.killpg(proc.pid, sig)      # npx runs node as a grandchild
            except OSError:
                break
            try:
                proc.wait(timeout=grace)
                break
            except subprocess.TimeoutExpired:
                continue


class Hub:
    """Fan-out of events to the open event streams."""

    def __init__(self, maxlen: int = 2000) -> None:
        self._subs: set[queue.Queue] = set()
        self.lock = threading.Lock()
        self._maxlen = maxlen

    def subscribe(self) -> queue.Queue:
        """Call with `lock` held, next to whatever the new page is given first."""
        q: queue.Queue = queue.Queue(maxsize=self._maxlen)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            self._subs.discard(q)

    def pub(self, event: str, **data) -> None:
        with self.lock:
            self.pub_locked(event, data)

    def pub_locked(self, event: str, data: dict) -> None:
        """Publish with `lock` held (see Panel.say)."""
        item = (event, data)
        for q in list(self._subs):             # a stalled browser must not grow the queue
            try:
                q.put_nowait(item)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass


class Terminal:
    """The terminal pane's lines; a page that opens late gets the backlog."""

    def __init__(self, maxlen: int = 800) -> None:
        self.lines: collections.deque[tuple[str, str]] = collections.deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def add(self, kind: str, text: str) -> None:
        with self._lock:
            self.lines.append((kind, text))


def first_usb_port() -> str | None:
    ports = sorted(glob.glob("/dev/cu.usbmodem*"))
    return ports[0] if ports else None


def port_owner(port: str) -> str | None:
    """'pid 1234 (python)' for whoever holds the port, if lsof knows."""
    try:
        out = subprocess.run(["lsof", "-t", "--", port], capture_output=True, text=True,
                             timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    pid = out[0]
    try:
        with open(f"/proc/{pid}/comm") as f:      # Linux
            name = f.read().strip()
    except OSError:
        try:
            name = subprocess.run(["ps", "-o", "comm=", "-p", pid], capture_output=True,
                                  text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            name = ""
    return f"pid {pid} ({os.path.basename(name) or 'process'})"


class SerialLink:
    """The bot's USB serial port while the pipeline is stopped.

    Opening the port resets the C3 (USB_UART_CHIP_RESET): the DTR/RTS handshake
    on the way in is the board's own auto-reset pattern. The chip reboots behind
    an enumeration macOS never notices, so the link is opened once and kept, and
    a keeper thread re-opens it after a replug. macOS refuses a second open of
    a cu device, which is how a port held by another process shows up (mode
    "busy").

    Nothing is written until the firmware's boot banner says it is up. A byte
    that lands in a resetting chip is the likely cause of a lock-up seen once,
    where the board kept printing but took no input until it was replugged
    (the panel then shows the link as stalled; see Panel._stall).
    """

    def __init__(self, port: str | None, on_line, on_mode, on_send=None) -> None:
        self.preferred = port
        self.port: str | None = None
        self.mode = "closed"
        self.detail = ""
        self._ser = None
        self._wanted = False
        self._opening = False
        self._ready = False              # has the firmware finished booting since the open?
        self._pending: list[str] = []    # commands sent while it was still booting
        self._wlock = threading.Lock()
        self._on_line = on_line
        self._on_mode = on_mode
        self._on_send = on_send          # a command as it goes out on the wire
        self._stop = threading.Event()
        threading.Thread(target=self._keeper, daemon=True).start()

    # ---------------------------------------------------------------- lifecycle
    def hold(self) -> None:
        """Take the port for the panel (retried until it works)."""
        self._wanted = True
        threading.Thread(target=self._try_open, daemon=True).start()

    def release(self, detail: str) -> None:
        """Give the port up (the pipeline is about to take it)."""
        self._wanted = False
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        self._set("closed", detail)

    def _keeper(self) -> None:
        while not self._stop.wait(LINK_POLL_S):
            if self._wanted and self._ser is None:
                self._try_open()

    def _try_open(self) -> None:
        if self._opening or self._ser is not None or not self._wanted:
            return
        self._opening = True
        try:
            self._open()
        finally:
            self._opening = False

    def _open(self) -> None:
        import serial  # pyserial

        port = self.preferred or first_usb_port()
        if not port:
            self._set("absent", "no /dev/cu.usbmodem* — is the bot plugged in?")
            return
        try:
            ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=2)
        except OSError as exc:
            if exc.errno == errno.EBUSY:
                self._set("busy", f"{port} is held by {port_owner(port) or 'another process'}")
            else:
                self._set("absent", f"{port}: {exc.strerror or exc}")
            return
        try:                                  # keep the C3 out of reset after the open
            ser.dtr = False
            ser.rts = False
        except Exception:
            pass
        self.port = port
        self._ser = ser
        self._ready = False
        self._pending = []
        self._set("direct", port)
        threading.Thread(target=self._reader, args=(ser,), daemon=True).start()
        # A firmware that prints no banner must not keep commands waiting forever.
        threading.Timer(BOOT_GRACE_S, self._flush).start()

    def _reader(self, ser) -> None:
        while ser is self._ser:
            try:
                raw = ser.readline()
            except Exception:
                break
            if not raw:
                continue
            text = raw.decode("utf-8", "replace").strip()
            if not text:
                continue
            if text.startswith("Alphecca bench") and not self._ready:
                # The boot banner. setup() runs on after printing it and only
                # loop() reads serial, so let it finish before the first write.
                threading.Timer(BOOT_SETTLE_S, self._flush).start()
            self._on_line(text)
        self._gone(ser)

    def _flush(self) -> None:
        """The firmware is up: send what was queued while it booted."""
        with self._wlock:
            ser = self._ser
            if self._ready or ser is None:
                return
            self._ready = True
            waiting, self._pending = self._pending, []
            last = None
            try:
                for ch in waiting:
                    ser.write(ch.encode())
                    last = ch
                ser.flush()
            except OSError:
                pass
        if last is not None:
            self._sent(last)                           # the last one is what the echoes must end on

    def _gone(self, ser) -> None:
        """The port went away (unplugged, or a write failed). A handle given up
        on purpose (release) is only closed; otherwise the keeper re-opens it."""
        ours = ser is self._ser
        if ours:
            self._ser = None
            self._ready = False
            self._pending = []
        try:
            ser.close()
        except Exception:
            pass
        if ours:
            self._set("absent", f"{self.port} went away — waiting for the bot")

    # -------------------------------------------------------------------- output
    def send(self, name: str) -> bool:
        """Queue one firmware command ('happy' -> 'h'). False: no link, or not
        a command. It goes out once the firmware has booted (the open resets
        it); `on_send` tells when it does."""
        ch = FW_CMDS.get(name, name)
        if len(ch) != 1:
            return False
        wrote = False
        with self._wlock:
            ser = self._ser
            if ser is None:
                return False
            if not self._ready:
                # Not up yet: hold it. Twice the same character in a row is
                # one command (a resend), not two blinks.
                if not self._pending or self._pending[-1] != ch:
                    self._pending.append(ch)
                return True
            try:
                ser.write(ch.encode())
                ser.flush()
                wrote = True
            except OSError:
                pass
        if wrote:
            self._sent(ch)
            return True
        self._gone(ser)
        return False

    def _sent(self, ch: str) -> None:
        if self._on_send is not None:
            self._on_send(FW_NAMES.get(ch, ch))

    def _set(self, mode: str, detail: str) -> None:
        if (mode, detail) != (self.mode, self.detail):
            self.mode, self.detail = mode, detail
            self._on_mode(mode, detail)


class Pipeline:
    """The live pipeline as a child process: stdout -> terminal, stderr -> events."""

    def __init__(self, panel: "Panel", extra_args: list[str]) -> None:
        self.panel = panel
        self.cmd = [sys.executable, "-u", "-m", "pipeline.main", "live", "--bot", "serial",
                    "--secs", "0", *extra_args]
        self.proc: subprocess.Popen | None = None
        self.state = "stopped"
        self.since = 0.0
        self.exit: dict | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self.state != "stopped":
                raise Busy(f"the pipeline is already {self.state}")
            self.state, self.since, self.exit = "starting", time.time(), None
        self.panel.pipeline_will_start()         # releases the USB link first
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        proc = self.proc
        with self._lock:
            if proc is None or self.state not in ("running", "starting"):
                return
            self.state = "stopping"
        self.panel.publish_pipeline()
        try:
            proc.send_signal(signal.SIGINT)
        except OSError:
            return
        threading.Thread(target=self._watch_stop, args=(proc,), daemon=True).start()

    def send(self, line: str) -> bool:
        """One command line to the pipeline's stdin (see main.py `command`)."""
        proc = self.proc
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(line.encode() + b"\n")
            proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    # ------------------------------------------------------------------- threads
    def _run(self) -> None:
        env = {**os.environ, "ALPHECCA_PANEL": "1"}
        if self.panel.pin:
            env["ALPHECCA_PIN"] = self.panel.pin       # a pinned emotion survives Run
        try:
            proc = subprocess.Popen(self.cmd, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    start_new_session=True)
        except OSError as exc:
            self._finish(None, f"could not start: {exc.strerror or exc}")
            return
        self.proc = proc
        threading.Thread(target=self._pump, args=(proc.stdout, "out"), daemon=True).start()
        threading.Thread(target=self._pump_err, args=(proc.stderr,), daemon=True).start()
        code = proc.wait()
        self._finish(proc, None if code == 0 else f"exit code {code}")

    def _finish(self, proc, error: str | None) -> None:
        with self._lock:
            self.proc = None
            self.state = "stopped"
            self.exit = {"code": proc.returncode if proc else None,
                         "ran": round(time.time() - self.since, 1), "error": error}
        self.panel.pipeline_did_stop(self.exit)

    def _watch_stop(self, proc) -> None:
        """SIGINT asks politely; a pipeline that will not die gets TERM, then KILL."""
        for sig, grace in ((signal.SIGTERM, STOP_GRACE_S), (signal.SIGKILL, 3.0)):
            try:
                proc.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                pass
            self.panel.say("panel", f"still running after {grace:.0f} s — sending {sig.name}")
            try:
                proc.send_signal(sig)
            except OSError:
                return

    def _pump(self, stream, kind: str) -> None:
        with stream:
            for raw in iter(stream.readline, b""):      # the terminal, verbatim
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                if text:
                    if text.startswith("[bot] "):       # SerialBot's copy of a firmware line
                        self.panel._firmware_echo(text[6:])
                    self.panel.say(kind, text)

    def _pump_err(self, stream) -> None:
        with stream:
            for raw in iter(stream.readline, b""):
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not text:
                    continue
                msg = _json_line(text)
                if msg is not None:
                    self.panel.on_event(msg)            # pipeline.events.emit
                else:
                    self.panel.say("err", text)          # tracebacks, library noise


def _json_line(text: str):
    if not (text.startswith("{") and text.endswith("}")):
        return None
    try:
        msg = json.loads(text)
    except ValueError:
        return None
    return msg if isinstance(msg, dict) and isinstance(msg.get("kind"), str) else None


def _why(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        hint = " — allow json in SearXNG search.formats" if exc.code == 403 else ""
        return f"HTTP {exc.code}{hint}"
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, OSError):
        return exc.reason.strerror or str(exc.reason)
    return str(exc) or exc.__class__.__name__


class Searxng:
    """Is the bot's web search — and the host's `searxng` MCP server — usable?"""

    def __init__(self, url: str, publish) -> None:
        self.url = url.rstrip("/")
        self._publish = publish
        self.state = "checking"
        self.detail = "probing…"
        self.results: int | None = None
        self.ms: int | None = None
        self.mcp = "checking"
        self.mcp_detail = "starting the MCP server…"
        self.checked = time.time()
        self.server = load_mcp_server()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._last_full = 0.0
        self._last_mcp = 0.0
        self._force = True
        threading.Thread(target=self._loop, daemon=True).start()

    def check_now(self) -> None:
        self._force = True
        self._wake.set()

    def snapshot(self) -> dict:
        srv = self.server
        return {"state": self.state, "detail": self.detail, "url": self.url,
                "results": self.results, "ms": self.ms, "mcp": self.mcp,
                "mcp_detail": self.mcp_detail, "checked": self.checked,
                "server": f"{srv['command']} {' '.join(srv['args'])}".strip(),
                "server_source": srv["source"]}

    def _set(self, **fields) -> None:
        for k, v in fields.items():
            setattr(self, k, v)
        self.checked = time.time()
        self._publish(self.snapshot())

    def _loop(self) -> None:
        while not self._stop.is_set():
            full = self._force or time.monotonic() - self._last_full >= FULL_EVERY_S
            self._force = False
            self._probe(full)
            self._wake.wait(HEALTH_EVERY_S)
            self._wake.clear()

    def _probe(self, full: bool) -> None:
        try:
            self._get("/healthz", timeout=3)
        except Exception as exc:
            self._set(state="down", detail=f"unreachable — {_why(exc)}", results=None, ms=None)
            return
        if not full:
            if self.state != "ok":              # it came back (or degraded): look closer
                self._force = True
                self._wake.set()
            return
        t0 = time.perf_counter()
        try:
            query = urllib.parse.urlencode({"q": PROBE_QUERY, "format": "json"})
            data = self._get(f"/search?{query}", timeout=12)
            n, ms = len(data.get("results") or []), round((time.perf_counter() - t0) * 1000)
        except Exception as exc:
            self._set(state="degraded", detail=f"up, but search failed — {_why(exc)}",
                      results=None, ms=None)
        else:
            self._set(state="ok", detail="", results=n, ms=ms)
        self._last_full = time.monotonic()
        if time.monotonic() - self._last_mcp >= MCP_EVERY_S:
            self._last_mcp = time.monotonic()
            self._set(mcp="checking", mcp_detail="starting the MCP server…")
            ok, why = mcp_handshake(self.server)
            self._set(mcp="ok" if ok else "fail", mcp_detail=why)

    def _get(self, path: str, timeout: float):
        req = urllib.request.Request(self.url + path, headers={"User-Agent": "Alphecca-panel"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
        return json.loads(body) if body[:1] in (b"{", b"[") else body


class Panel:
    """Everything the page shows, and the actions behind its buttons."""

    def __init__(self, serial_port: str | None, extra_args: list[str],
                 probe_searxng: bool = True) -> None:
        self.hub = Hub()
        self.term = Terminal()
        self.lock = threading.RLock()
        self.eye = "listening"       # what the bot shows: the policy, or the firmware's echo
        self.pin: str | None = None  # operator-pinned emotion, kept across Run/Stop
        self._preview_timer: threading.Timer | None = None
        self.stats: dict | None = None
        self.gemini = "idle"
        self._searx_seen: tuple = ()
        self.stalled = False         # the board takes no commands (its USB input side locked up)
        # [state awaited, when it went on the wire (None: still queued)] until
        # the firmware echoes it
        self._pending: list | None = None
        self._resends = 0
        self.link = SerialLink(serial_port, on_line=self._bot_line, on_mode=self._link_mode,
                               on_send=self._wrote)
        self.pipe = Pipeline(self, extra_args)
        self.searx = Searxng(SEARXNG_URL, self._searxng) if probe_searxng else None
        threading.Thread(target=self._confirm_loop, daemon=True).start()

    # ------------------------------------------------------------------ plumbing
    def say(self, kind: str, text: str) -> None:
        """One terminal line: 'out'/'err' from the pipeline, 'bot' firmware echo,
        'panel' this server's own messages."""
        with self.hub.lock:                    # backlog and live stream stay in step
            self.term.add(kind, text)
            self.hub.pub_locked("line", {"kind": kind, "text": text})

    def on_event(self, msg: dict) -> None:
        """One structured event from the pipeline (pipeline/events.py)."""
        kind = msg.pop("kind")
        with self.lock:
            if kind == "eye":
                self.eye, self.pin = msg.get("state"), msg.get("pinned")
            elif kind == "stats":
                self.stats = msg
                if msg.get("state") in EYE_STATES:
                    self.eye = msg["state"]
            elif kind == "gemini":
                self.gemini = msg.get("state", "idle")
            elif kind == "sent":                # the pipeline wrote an eye command
                self._pending, self._resends = [msg.get("state"), time.monotonic()], 0
            elif kind == "hello":
                self.pipe.state, self.pipe.since = "running", time.time()
        if kind == "sent":
            self.hub.pub("pending", name=msg.get("state"))
        if kind == "hello":
            self.publish_pipeline()
        self.hub.pub(kind, **msg)

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "pipeline": {"state": self.pipe.state, "since": self.pipe.since,
                             "pid": self.pipe.proc.pid if self.pipe.proc else None,
                             "exit": self.pipe.exit},
                "link": self._link(),
                "eye": self.eye, "pin": self.pin,
                "pending": self._pending[0] if self._pending else None,
                "stats": self.stats, "gemini": self.gemini,
                "searxng": self.searx.snapshot() if self.searx else SEARXNG_OFF,
                "config": {"model": MODEL_ID, "aec": AEC_MODE, "volume": BOT_VOLUME,
                           "mic": MIC_DEVICE or "system default",
                           "pinnable": PINNABLE, "previewable": PREVIEWABLE},
                "lines": list(self.term.lines),
            }

    def publish_pipeline(self) -> None:
        self.hub.pub("pipeline", **self.snapshot()["pipeline"])

    def _searxng(self, data: dict) -> None:
        """SearXNG probe result -> event, plus a terminal line when it changes."""
        seen = (data["state"], data["mcp"])
        if seen != self._searx_seen and "checking" not in seen:
            self._searx_seen = seen
            self.say("panel", f"SearXNG MCP: {_searx_text(data)}")
        self.hub.pub("searxng", **data)

    # ---------------------------------------------------------------------- link
    def _link(self) -> dict:
        return {"mode": self.link.mode, "port": self.link.port or self.link.preferred,
                "detail": self.link.detail, "stalled": self.stalled}

    def _show(self, state: str) -> None:
        """What the eyes panel should draw from now on, until the firmware's
        echo or the board's own report corrects it."""
        with self.lock:
            self.eye = state
        self.hub.pub("eye", state=state, pinned=self.pin)

    def _expect(self, name: str) -> bool:
        """Direct mode: ask the firmware for `name` and wait for its echo
        `[eyes] <name>`. False: there was no link to send it on."""
        with self.lock:
            self._pending, self._resends = [name, None], 0
        self.hub.pub("pending", name=name)
        if self.link.send(name):
            return True
        with self.lock:                      # nothing is queued or sent, so nothing is awaited
            if self._pending is not None and self._pending[1] is None:
                self._pending = None
        self.hub.pub("pending", name=None)
        return False

    def _wrote(self, name: str) -> None:
        """The link put a command on the wire. Being sent again is not a new
        command: a resend does not restart its own wait."""
        with self.lock:
            if self._pending is None or self._pending[0] != name:
                self._pending, self._resends = [name, time.monotonic()], 0
            elif self._pending[1] is None:
                self._pending[1] = time.monotonic()
        self.hub.pub("pending", name=name)

    def _firmware_echo(self, text: str) -> str | None:
        """One firmware line, from the link or from the pipeline's output.
        Returns the state it announces (`[eyes] sad`), else None."""
        if not text.startswith("[eyes] ") or STATS_RE.match(text):
            return None
        name = text[7:].split(" ")[0]
        with self.lock:
            self._last_echo = time.monotonic()
            reopened, self.stalled = self.stalled, False
            done = self._pending is not None and self._pending[0] in (None, name)
            if done:
                self._pending = None
        if reopened:
            self.say("panel", "USB link: the board takes commands again")
            self.hub.pub("link", **self._link())
        if done:
            self.hub.pub("pending", name=None)
        return name

    def _confirm_loop(self) -> None:
        """The firmware echoes a command within a frame or two. One the panel
        wrote itself is sent twice more when it is not; still nothing after
        STALL_S means the board is not taking input (it keeps printing, so
        only the missing echo tells) — see SerialLink. From then on a command
        is tried once: the board may have come back, and one echo would prove it.
        """
        while True:
            time.sleep(0.05)
            with self.lock:
                pend = self._pending
                if pend is None or pend[1] is None:
                    continue                # nothing awaited, or not on the wire yet
                direct = self._direct()
                if not (direct or self.pipe.state in ("running", "starting")):
                    continue
                age = time.monotonic() - pend[1]
                newly = stalled = False
                if age >= STALL_S:
                    newly, stalled = not self.stalled, True
                    self._pending, self.stalled = None, True
                    truth = (self.stats or {}).get("state")   # the board's last word on its own eyes
                elif not self.stalled and direct and self._resends < 2 \
                        and age >= CONFIRM_S * (self._resends + 1):
                    self._resends += 1
                    self.link.send(pend[0])
            if stalled:
                if newly:
                    self.say("panel", "USB link stalled: the board is not taking commands. Unplug and "
                                      + ("replug the bot — the panel reconnects by itself." if direct
                                         else "replug the bot, then Run again."))
                    if truth in EYE_STATES:
                        self._show(truth)    # not what was asked for: what the board really shows
                self.hub.pub("pending", name=None)
                self.hub.pub("link", **self._link())

    def _direct(self) -> bool:
        return self.pipe.state == "stopped" and self.link.mode == "direct"

    def _link_mode(self, mode: str, detail: str) -> None:
        self.hub.pub("link", **self._link())
        if mode == "direct":
            self.say("panel", f"USB link: the panel drives the bot on {detail}")
            with self.lock:
                self.eye, self.stats = "listening", None   # the open reset the C3
                self.stalled, self._pending = False, None
            self.hub.pub("eye", state=self.eye, pinned=self.pin)
            if self.pin:
                self._expect(self.pin)                     # held until the firmware has booted
        else:
            dropped = False
            with self.lock:                # what was only queued for the old port is not coming
                if self._pending is not None and self._pending[1] is None:
                    self._pending = None
                    dropped = True
            if dropped:
                self.hub.pub("pending", name=None)
            if mode == "busy":
                self.say("panel", f"USB link busy: {detail} — stop it to let the panel drive the bot")
            elif mode == "absent" and self.pipe.state == "stopped":
                self.say("panel", f"USB link: {detail}")

    def _bot_line(self, text: str) -> None:
        """A firmware line in direct mode: the 3 s stats feed the readouts, the
        rest goes to the terminal the way the pipeline prints it."""
        m = STATS_RE.match(text)
        if m:
            stats = {"fps": float(m[1]), "send_l": float(m[2]), "send_r": float(m[3]),
                     "h": int(m[4]), "state": m[5], "blink": "(blink)" in m[6],
                     "pcm": int(m[7]), "played": int(m[8]), "drop": int(m[9])}
            corrected = False
            with self.lock:
                self.stats = stats
                # The board's own word on what it shows corrects the eyes — say a
                # pin never reached it. Not while a command is still unconfirmed,
                # and not a boot preview, which the firmware reports as its
                # ordinary state.
                truth = stats["state"] in EYE_STATES and stats["state"] != self.eye
                boot_preview = self._preview_timer is not None and self.eye == "boot"
                if truth and self._pending is None and not boot_preview:
                    self.eye = stats["state"]
                    corrected = True
            self.hub.pub("stats", **stats)
            if corrected:
                self.hub.pub("eye", state=self.eye, pinned=self.pin)
            return
        name = self._firmware_echo(text)
        if name in EYE_STATES:
            with self.lock:
                self.eye = name
            self.hub.pub("eye", state=name, pinned=self.pin)
        self.say("bot", f"[bot] {text}")

    # ------------------------------------------------------------------- actions
    def emotion(self, name: str) -> dict:
        """Pin an emotion on the bot, or 'auto' to let the conversation decide."""
        name = (name or "").lower()
        if name not in (*PINNABLE, "auto", "neutral"):
            raise ValueError(f"unknown emotion {name!r}")
        pin = None if name in ("auto", "neutral") else name
        with self.lock:
            self.pin = pin
            self._cancel_preview()
        if self.pipe.state in ("running", "starting"):
            sent = self.pipe.send(pin or "auto")   # the pipeline's policy does the rest
            note = f"pin {pin} — holds until Auto" if pin else "auto — the face follows the conversation"
        elif self.pipe.state == "stopped":
            rest = pin or "idle"                   # the firmware holds it until the next char
            sent = self._expect(rest)
            if not self.stalled:                   # a stalled link proves nothing: wait for the echo
                self._show(rest)
            if sent:
                note = f"pin {pin} — holds until Auto" if pin else "auto — resting face"
            else:
                note = f"not sent — no link to the bot ({self.link.mode})"
        else:
            note = "the pipeline is stopping — try again in a moment"
        self.hub.pub("pin", pin=pin)
        self.say("panel", note)
        return {"pin": pin}

    def state(self, name: str) -> dict:
        """Preview a pipeline state for a few seconds (thinking, boot, …)."""
        name = (name or "").lower()
        if name not in PREVIEWABLE:
            raise ValueError(f"unknown state {name!r}")
        if self.pipe.state in ("running", "starting"):
            sent = self.pipe.send(name)             # policy.preview + its own timer
            self.hub.pub("eye", state=name)
        elif self.pipe.state == "stopped":
            sent = self._expect(name)
            if not self.stalled:
                self._show(name)
            with self.lock:
                self._cancel_preview()
                t = threading.Timer(PREVIEW_HOLD_S, self._preview_over)
                t.daemon = True
                self._preview_timer = t
                t.start()
        else:
            raise Busy("the pipeline is stopping — try again in a moment")
        self.say("panel", f"preview {name} for {PREVIEW_HOLD_S:.0f} s" if sent
                 else f"preview {name} not sent — no link to the bot ({self.link.mode})")
        return {"state": name}

    def _preview_over(self) -> None:
        """Direct mode: back to the pin, or the resting face."""
        with self.lock:
            self._preview_timer = None
            rest = self.pin or "idle"
        self._expect(rest)
        self._show(rest)

    def _cancel_preview(self) -> None:
        t, self._preview_timer = self._preview_timer, None
        if t is not None:
            t.cancel()

    def blink(self) -> dict:
        running = self.pipe.state in ("running", "starting")
        ok = self.pipe.send("blink") if running else self._expect("blink")
        if not ok:
            self.say("panel", "blink not sent — no link to the bot")
        return {"sent": ok}

    # ------------------------------------------------------------------ pipeline
    def pipeline_will_start(self) -> None:
        self.link.release("the pipeline has the port")
        with self.lock:
            self.gemini, self.stats = "connecting", None
            self.stalled, self._pending = False, None   # the pipeline opens the port afresh
            self._cancel_preview()
        self.hub.pub("gemini", state="connecting")
        self.say("panel", "run: " + " ".join(["python", *self.pipe.cmd[2:]]))

    def pipeline_did_stop(self, exit: dict) -> None:
        with self.lock:
            self.gemini = "idle"
            self._cancel_preview()
        self.hub.pub("gemini", state="idle")
        how = f" ({exit['error']})" if exit.get("error") else ""
        self.say("panel", f"pipeline stopped after {exit['ran']} s{how}")
        self.publish_pipeline()
        self.link.hold()                          # take the port back, re-apply the pin

    def run(self) -> dict:
        if self.stalled:
            self.say("panel", "warning: the board is not taking commands — replug it, or its "
                              "eyes and speaker will not follow the conversation")
        self.pipe.start()
        return {"pipeline": self.pipe.state}

    def stop(self) -> dict:
        self.pipe.stop()
        return {"pipeline": self.pipe.state}

    def shutdown(self) -> None:
        """Quit: never leave a pipeline (mic + Gemini session) running behind us."""
        if self.searx:
            self.searx._stop.set()
        self.link._stop.set()
        proc = self.pipe.proc
        if proc is not None:
            self.say("panel", "quitting — stopping the pipeline first")
            self.pipe.stop()
            try:
                proc.wait(timeout=STOP_GRACE_S + 5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        self.link.release("panel closed")


def _searx_text(s: dict) -> str:
    head = {"ok": "connected", "degraded": "degraded", "down": "offline"}[s["state"]]
    if s["state"] == "ok" and s["ms"] is not None:
        head += f" · {s['results']} results in {s['ms'] / 1000:.2f} s"
    elif s["detail"]:
        head += f" · {s['detail']}"
    mcp = {"ok": "MCP server answers", "fail": f"MCP server: {s['mcp_detail']}"}.get(s["mcp"])
    return f"{head} · {mcp}" if mcp else head


class Handler(BaseHTTPRequestHandler):
    server_version = "AlpheccaPanel/1.0"
    timeout = 60                       # per socket op; the event stream never idles that long
    panel: Panel
    hosts: set[str] = set()          # Host headers we answer to
    origins: set[str] = set()        # Origins allowed to POST

    def log_message(self, fmt, *args) -> None:
        pass

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, "application/json; charset=utf-8", json.dumps(obj).encode())

    def _local_request(self) -> bool:
        """Same-origin only: no cross-origin page may run the bot (or DNS-rebind us)."""
        origin = self.headers.get("Origin")
        return (self.headers.get("Host", "") in self.hosts
                and (origin is None or origin in self.origins))

    # ---------------------------------------------------------------------- GET
    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if not self._local_request():
            return self._json(403, {"ok": False, "error": "local requests only"})
        if path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())
        elif path == "/eyes.js":
            self._send(200, "text/javascript; charset=utf-8",
                       PAGE.with_name("eyes.js").read_bytes())
        elif path == "/api/status":
            self._json(200, self.panel.snapshot())
        elif path == "/events":
            self._events()
        else:
            self._json(404, {"ok": False, "error": "unknown path"})

    def _events(self) -> None:
        """Server-Sent Events: a snapshot first, then every live event."""
        with self.panel.hub.lock:              # nothing lands between these two
            q = self.panel.hub.subscribe()
            snap = self.panel.snapshot()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self._event("snapshot", snap)
            while True:
                try:
                    kind, data = q.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    continue
                self._event(kind, data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                   # the tab closed or reloaded
        finally:
            self.panel.hub.unsubscribe(q)

    def _event(self, kind: str, data) -> None:
        payload = json.dumps(data, separators=(",", ":"), default=str)
        self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())

    # --------------------------------------------------------------------- POST
    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not self._local_request():
            return self._json(403, {"ok": False, "error": "local requests only"})
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._json(415, {"ok": False, "error": "send JSON"})
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            size = -1
        if size < 0 or size > MAX_BODY:
            return self._json(413, {"ok": False, "error": "body too large"})
        try:
            req = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            req = {}
        if not isinstance(req, dict):
            req = {}
        try:
            if path == "/api/run":
                out = self.panel.run()
            elif path == "/api/stop":
                out = self.panel.stop()
            elif path == "/api/emotion":
                out = self.panel.emotion(str(req.get("name", "")))
            elif path == "/api/state":
                out = self.panel.state(str(req.get("name", "")))
            elif path == "/api/blink":
                out = self.panel.blink()
            elif path == "/api/searxng":
                self.panel.searx.check_now()
                out = {"checking": True}
            else:
                return self._json(404, {"ok": False, "error": "unknown path"})
        except Busy as exc:
            return self._json(409, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            return self._json(400, {"ok": False, "error": str(exc)})
        self._json(200, {"ok": True, **out})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> None:
    ap = argparse.ArgumentParser(prog="panel", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default: local only)")
    ap.add_argument("--port", type=int, default=8791, help="HTTP port for the page")
    ap.add_argument("--serial-port", default=SERIAL_PORT, help="bot's serial device")
    ap.add_argument("--volume", type=float, default=BOT_VOLUME, help="bot speaker volume 0..1")
    ap.add_argument("--no-open", action="store_true", help="do not open the page in a browser")
    args = ap.parse_args()

    shown_host = "127.0.0.1" if args.host in ("", "0.0.0.0") else args.host
    shown = f"http://{shown_host}:{args.port}"
    Handler.hosts = {f"{h}:{args.port}" for h in ("127.0.0.1", "localhost", shown_host)}
    Handler.origins = {f"http://{host}" for host in Handler.hosts}
    Handler.panel = panel = Panel(args.serial_port, ["--volume", str(args.volume)])
    srv = Server((args.host, args.port), Handler)
    print(f"[panel] Alphecca control panel on {shown}   (Ctrl+C quits)")
    panel.say("panel", f"control panel on {shown}")
    panel.link.hold()
    if not args.no_open:
        webbrowser.open(shown)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        panel.shutdown()
        srv.server_close()
        print("[panel] closed")


if __name__ == "__main__":
    main()
