#!/usr/bin/env python3
"""Eye bridge — lets eye-oled-simulator.html drive the bot over USB serial.

The simulator page (in the app browser) does a plain GET on this local server;
the server writes one command character to the Glyph C3. Bound to 127.0.0.1.

    GET /state?name=boot|idle|listening|blink|chime   -> sends o|i|l|b|p
    GET /log                                          -> last serial lines
    GET /ping                                         -> {"ok": true}

Run:  .venv/bin/python tools/eye_bridge.py [--port /dev/cu.usbmodemXXXX]
"""
import argparse
import glob
import json
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import serial

CMDS = {"boot": "o", "idle": "i", "listening": "l", "thinking": "t", "happy": "h",
        "sad": "d", "speaking": "v", "interrupted": "!", "standby": "z",
        "curious": "c", "surprised": "u", "sleepy": "y", "blink": "b", "chime": "p"}


class Bot:
    def __init__(self, port=None):
        self.port = port
        self.ser = None
        self.lines = deque(maxlen=120)
        self.lock = threading.Lock()
        self._reader = None

    def _open(self):
        if self.ser and self.ser.is_open:
            return self.ser
        port = self.port
        if not port:
            ports = sorted(glob.glob("/dev/cu.usbmodem*"))
            if not ports:
                raise RuntimeError("no /dev/cu.usbmodem* port found — is the bot plugged in?")
            port = ports[0]
            self.port = port
        ser = serial.Serial(port, 115200, timeout=0.2, write_timeout=2)
        try:                                  # keep the C3 out of reset
            ser.dtr = False
            ser.rts = False
        except Exception:
            pass
        self.ser = ser
        self._start_reader()
        return ser

    def _start_reader(self):
        if self._reader and self._reader.is_alive():
            return

        def run():
            while True:
                ser = self.ser
                if not ser or not ser.is_open:
                    return
                try:
                    line = ser.readline()
                except Exception:
                    return
                if not line:
                    continue
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self.lines.append(text)

        self._reader = threading.Thread(target=run, daemon=True)
        self._reader.start()

    def send(self, name):
        ch = CMDS[name]
        with self.lock:
            ser = self._open()
            try:
                ser.write(ch.encode())
                ser.flush()
            except Exception:                 # port vanished / reset: reopen once
                try:
                    ser.close()
                except Exception:
                    pass
                self.ser = None
                self._reader = None
                ser = self._open()
                ser.write(ch.encode())
                ser.flush()
        return ch


class Handler(BaseHTTPRequestHandler):
    bot = None

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/ping":
            return self.reply(200, {"ok": True})
        if u.path == "/log":
            return self.reply(200, {"lines": list(self.bot.lines), "port": self.bot.port})
        if u.path == "/state":
            name = (parse_qs(u.query).get("name", [""])[0]).lower()
            try:
                ch = self.bot.send(name)
            except KeyError:
                msg = f"unknown state {name!r} — firmware has: {', '.join(sorted(CMDS))}"
                print(f"[eye-bridge] {msg}")
                return self.reply(400, {"ok": False, "error": msg})
            except Exception as exc:
                print(f"[eye-bridge] {name}: {exc}")
                return self.reply(503, {"ok": False, "error": str(exc)})
            print(f"[eye-bridge] {name} -> {ch!r}")
            return self.reply(200, {"ok": True, "state": name, "sent": ch})
        return self.reply(404, {"ok": False, "error": "unknown path"})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", default=None, help="serial port (default: first /dev/cu.usbmodem*)")
    ap.add_argument("--http-port", type=int, default=8790)
    args = ap.parse_args()

    Handler.bot = bot = Bot(args.port)
    try:
        bot._open()
        print(f"[eye-bridge] serial {bot.port} open")
    except Exception as exc:
        print(f"[eye-bridge] serial not open yet: {exc}")

    srv = ThreadingHTTPServer(("127.0.0.1", args.http_port), Handler)
    print(f"[eye-bridge] listening on http://127.0.0.1:{args.http_port}  (GET /state?name=idle)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
