"""Alphecca laptop pipeline CLI.

Subcommands:
  models   list live-capable model ids visible to this API key
  ttfa     text-turn → first-audio latency benchmark (no mic needed)
  live     mic → AEC → Gemini Live → virtual bot (laptop speakers)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import signal
import sys
import threading
import time

import numpy as np

from .audio.aec import create_aec
from .audio.capture import MicCapture
from .config import (BARGE_RMS, BOT_MODE, BOT_VOLUME, HALF_DUPLEX, MODEL_ID,
                     SERIAL_PORT, THINKING_LEVEL, VAD_END, VAD_SILENCE_MS)
from .events import ENABLED as PANEL_MODE
from .events import emit
from .gemini.client import audio_blob, audio_from_message, flags, live_config, make_client
from .gemini.tools import EMOTIONS, handle_tool_calls
from .state import PREVIEW_HOLD, EyePolicy
from .transport.serial_bot import SerialBot
from .transport.virtual_bot import VirtualBot

# EyePolicy state -> firmware/serial eye state (bench 11 states)
EYE_CMD = {"idle": "idle", "listening": "listening", "thinking": "thinking",
           "speaking": "speaking", "happy": "happy", "sad": "sad",
           "surprised": "surprised", "curious": "curious", "sleepy": "sleepy",
           "working": "thinking", "interrupted": "interrupted",
           "standby": "standby", "linklost": "sad", "boot": "boot"}
EYES_DEBUG = bool(os.environ.get("ALPHECCA_EYES_DEBUG"))

# stdin commands (typed in a terminal run, or written by panel/server.py)
PINNABLE = tuple(e for e in EMOTIONS if e != "neutral")
PREVIEWABLE = ("idle", "listening", "thinking", "speaking", "interrupted",
               "standby", "boot")
COMMANDS_HELP = (f"{', '.join(PINNABLE)} | auto | {', '.join(PREVIEWABLE)} | blink")

# the firmware's 3 s stats line (bench 11 loop), kept out of the terminal
STATS_RE = re.compile(
    r"\[eyes\] ([\d.]+) fps\s+send L ([\d.]+) ms\s+R ([\d.]+) ms\s+"
    r"h=(-?\d+) (\S+)(.*?)\s*pcm=(\d+) B\s+played=(\d+)\s+drop=(\d+)")


def on_bot_line(text: str) -> None:
    m = STATS_RE.match(text)
    if m:
        emit("stats", fps=float(m[1]), send_l=float(m[2]), send_r=float(m[3]),
             h=int(m[4]), state=m[5], blink="(blink)" in m[6],
             pcm=int(m[7]), played=int(m[8]), drop=int(m[9]))


def on_bot_send(name: str) -> None:
    emit("sent", state=name)       # an eye command left for the firmware; its echo is awaited


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


async def cmd_models(_args) -> None:
    client = make_client()
    try:
        names = [m.name for m in client.models.list()]
    except AttributeError:
        names = [m.name async for m in client.aio.models.list()]
    live = [n for n in names if "live" in n.lower()]
    print("Live-capable models visible to this key:")
    for n in live:
        print("  ", n)
    if not live:
        print("  (none matched 'live') — full model list:")
        for n in names:
            print("  ", n)


async def cmd_ttfa(args) -> None:
    """Connect, send one text turn, measure time-to-first-audio."""
    model = args.model or MODEL_ID
    client = make_client()
    bot = VirtualBot(create_aec("off"))

    t0 = time.perf_counter()
    cm = client.aio.live.connect(model=model,
                                 config=live_config(persona=not args.bare, tools=not args.bare))
    session = await cm.__aenter__()
    connect_ms = _ms(t0)
    print(f"[ttfa] connected to {model} in {connect_ms} ms"
          + ("  (persona+tools)" if not args.bare else "  (bare)"))

    bot.start()
    stats = {"first_audio_ms": None, "first_play_ms": None, "turn_done_ms": None,
             "chunks": 0, "bytes": 0, "tools": 0, "emotion": None}
    try:
        t1 = time.perf_counter()
        await session.send_client_content(
            turns={"role": "user", "parts": [{"text": args.text}]},
            turn_complete=True,
        )
        print(f"[ttfa] request sent {_ms(t1)} ms after connect")

        async def receive_loop() -> None:
            # session.receive() ENDS at each turn boundary (incl. tool-call
            # turns) — re-enter it; the spoken continuation is a new turn.
            while True:
                handled_tool = False
                async for msg in session.receive():
                    audio = audio_from_message(msg)
                    if audio:
                        stats["chunks"] += 1
                        stats["bytes"] += len(audio)
                        if stats["first_audio_ms"] is None:
                            stats["first_audio_ms"] = _ms(t1)
                        bot.enqueue(audio)
                        if stats["first_play_ms"] is None and bot.first_play_time is not None:
                            stats["first_play_ms"] = round((bot.first_play_time - t1) * 1000)
                    calls = await handle_tool_calls(
                        session, msg,
                        on_emotion=lambda e, eye_state: stats.update(emotion=e),
                        on_task=lambda task, uw: print(f"[tools] delegated (web={uw}): {task[:100]}"))
                    if calls:
                        stats["tools"] += len(calls)
                        handled_tool = True
                        break
                    if flags(msg).get("turn_complete") and stats["chunks"] > 0:
                        stats["turn_done_ms"] = _ms(t1)
                        return
                if not handled_tool:
                    await asyncio.sleep(0.05)

        try:
            await asyncio.wait_for(receive_loop(), timeout=args.timeout)
        except asyncio.TimeoutError:
            print("[ttfa] receive timed out")
    finally:
        await cm.__aexit__(None, None, None)
        bot.stop()

    secs = stats["bytes"] / 2 / 24000
    print(f"\n=== TTFA report — {model} ===")
    print(f"connect             : {connect_ms} ms")
    print(f"time-to-first-audio : {stats['first_audio_ms']} ms (send -> first chunk)")
    print(f"time-to-first-play  : {stats['first_play_ms']} ms (send -> laptop speakers)")
    print(f"turn complete       : {stats['turn_done_ms']} ms")
    print(f"audio received      : {stats['chunks']} chunks, {stats['bytes']} B (~{secs:.2f}s @24k)")
    print(f"playback underruns  : {bot.underruns}")
    tool_line = f"tool calls          : {stats['tools']}"
    if stats["emotion"]:
        tool_line += f"  (last emotion: {stats['emotion']})"
    print(tool_line)


async def cmd_live(args) -> None:
    """Full loop: mic -> AEC -> Gemini -> virtual bot on laptop speakers."""
    model = args.model or MODEL_ID
    aec = create_aec(args.aec)
    mic = MicCapture()
    if args.bot == "serial":
        bot = SerialBot(aec, port=args.port, volume=args.volume, on_line=on_bot_line,
                        on_send=on_bot_send)
        print(f"[live] bot=serial port={bot.port} volume={args.volume:.0%}")
    else:
        bot = VirtualBot(aec)
    client = make_client()

    # Ctrl+C / SIGTERM end the session cleanly even when --secs 0 (endless).
    stop = asyncio.Event()
    try:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
    except (NotImplementedError, RuntimeError):
        pass

    duration = f"{args.secs:.0f}s" if args.secs > 0 else "until Ctrl+C"
    print(f"[live] model={model}  aec={type(aec).__name__}  duration={duration}"
          f"  thinking={THINKING_LEVEL}  vad={VAD_SILENCE_MS} ms/{VAD_END}"
          f"  duplex={'half' if HALF_DUPLEX else 'full'}")
    print("[live] TALK TO THE BOT — e.g. 'Hello Alphecca, who are you?'")
    print("[live] then try interrupting it mid-sentence.")
    print(f"[live] pin an emotion by typing it: {COMMANDS_HELP}")

    stats: dict = {"frames": 0, "audio_bytes": 0, "speech_onset": None,
                   "last_speech": None, "awaiting_reply": False,
                   "latencies": [], "interrupts": 0, "emotions": [],
                   "eye_states": []}
    policy = EyePolicy()
    policy.pin(os.environ.get("ALPHECCA_PIN"))   # a control-panel pin survives Run
    last_eye = {"state": None}

    def update_eyes() -> None:
        st = policy.eye()
        if st != last_eye["state"]:
            last_eye["state"] = st
            stats["eye_states"].append(st)
            print(f"[eyes] -> {st}")
            if EYES_DEBUG:
                print(f"[eyes-debug] active={policy._active} mood={policy._mood} "
                      f"now={time.monotonic():.2f}")
            if hasattr(bot, "set_state"):
                bot.set_state(EYE_CMD.get(st, st))
            emit("eye", state=st, pinned=policy.pin_emotion)

    def note_mic(frame: bytes) -> None:
        x = np.frombuffer(frame, np.int16)
        rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
        now = time.perf_counter()
        if rms > 800:
            if stats["speech_onset"] is None:
                print("[live] speech detected -> streaming to Gemini")
            stats["speech_onset"] = now
            stats["last_speech"] = now
            stats["awaiting_reply"] = True
            policy.event("listening")
            policy.note_activity()
            update_eyes()

    cm = client.aio.live.connect(model=model,
                                 config=live_config(persona=not args.bare, tools=not args.bare))
    session = await cm.__aenter__()
    emit("gemini", state="connected", model=model)
    try:
        mic.start()
        bot.start()
    except Exception as exc:
        await cm.__aexit__(None, None, None)
        raise SystemExit(
            f"[live] audio device error: {exc!r}\n"
            "        macOS: allow microphone access for your terminal app in System\n"
            "        Settings -> Privacy & Security -> Microphone, then retry."
        )

    batch = max(1, args.batch)
    send_ms: list[float] = []

    def send_stats() -> str:
        if not send_ms:
            return "n/a"
        return f"{sum(send_ms) / len(send_ms):.1f} ms avg over {len(send_ms)} sends"

    async def sender() -> None:
        while True:
            payload = bytearray()
            for _ in range(batch):
                frame = mic.get_nowait()
                if frame is None:
                    break
                clean = aec.process(frame)
                playing = getattr(bot, "speaking", False)
                loud = False
                if HALF_DUPLEX and playing:
                    x = np.frombuffer(clean, np.int16).astype(np.float64)
                    loud = bool(len(x)) and float(np.sqrt(np.mean(x * x))) >= BARGE_RMS
                if HALF_DUPLEX and playing and not loud:
                    # The bot's own voice is reaching the mic; Gemini would
                    # hear it as the user barging in and cut the reply. Keep
                    # the mic out of Gemini while the bot talks, unless this
                    # is clearly a person speaking over it (loud barge-in).
                    payload += bytes(len(clean))
                else:
                    note_mic(frame)
                    payload += clean
                stats["frames"] += 1
            if not payload:
                await asyncio.sleep(0.005)
                continue
            t = time.perf_counter()
            await session.send_realtime_input(audio=audio_blob(bytes(payload)))
            send_ms.append((time.perf_counter() - t) * 1000)

    def on_emotion(e, eye_state):
        stats["emotions"].append(e)
        if not policy.mood(e) and e != policy.pin_emotion:
            # the control panel pinned a feeling: the model's call is a no-op
            print(f"[eyes] pin '{policy.pin_emotion}' is holding — "
                  f"set_emotion({e}) ignored ('auto' releases)")
            emit("emotion_ignored", emotion=e, pin=policy.pin_emotion)
        update_eyes()

    def command(line: str) -> None:
        """One stdin line: an emotion to pin, 'auto', a state to preview, 'blink'.

        Runs on the loop thread (policy and bot are not thread-safe)."""
        for word in line.lower().replace(",", " ").split():
            if word in ("pin", "mood", "emotion", "set_emotion", "show", "state", "eye"):
                continue                            # optional verb: 'pin happy'
            if word in PINNABLE:
                policy.pin(word)
                print(f"[cmd] pin {word} — holds until 'auto'")
                update_eyes()
            elif word in ("auto", "neutral", "unpin", "release"):
                was = policy.pin_emotion
                policy.pin(None)
                print("[cmd] auto — the face follows the conversation" if was
                      else "[cmd] already auto")
                update_eyes()
            elif word in PREVIEWABLE:
                policy.preview(word)
                print(f"[cmd] preview {word} ({PREVIEW_HOLD:.0f} s)")
                update_eyes()
                asyncio.get_running_loop().call_later(PREVIEW_HOLD + 0.05, update_eyes)
            elif word == "blink":
                if hasattr(bot, "blink"):
                    bot.blink()
            elif word in ("help", "?"):
                print(f"[cmd] {COMMANDS_HELP}")
            else:
                print(f"[cmd] unknown '{word}' — {COMMANDS_HELP}")
            break                                   # one command per line

    def read_commands() -> None:
        """Daemon thread: blocking readline, so a terminal's stdin stays as-is
        (an asyncio pipe reader would set O_NONBLOCK on the shell's tty)."""
        while True:
            try:
                line = sys.stdin.readline()
            except (ValueError, OSError):          # stdin closed under us
                return
            if not line:
                if PANEL_MODE:                   # the control panel went away:
                    try:                         # never run on alone with the mic open
                        loop.call_soon_threadsafe(stop.set)
                    except RuntimeError:
                        pass
                return
            try:
                loop.call_soon_threadsafe(command, line.strip())
            except RuntimeError:                   # loop already closed
                return

    def on_task(task, uw):
        policy.event("working")
        update_eyes()
        print(f"[live] delegating (web={uw}): {task[:80]}")

    async def receiver() -> None:
        # receive() ends per turn — re-enter for the next turn (blocked wait
        # between turns is fine; no busy spin observed)
        while True:
            turn_audio = False
            async for msg in session.receive():
                audio = audio_from_message(msg)
                if audio:
                    stats["audio_bytes"] += len(audio)
                    turn_audio = True
                    policy.event("speaking")
                    policy.note_activity()
                    update_eyes()
                    bot.enqueue(audio)
                    last = stats["last_speech"]
                    if stats["awaiting_reply"] and last is not None:
                        since = round((time.perf_counter() - last) * 1000)
                        if since < 2500:
                            stats["latencies"].append(since)
                            print(f"[live] reply started {since} ms after you stopped talking")
                        stats["awaiting_reply"] = False
                calls = await handle_tool_calls(session, msg,
                                                on_emotion=on_emotion, on_task=on_task)
                if calls:
                    names = [n for n, _ in calls]
                    print(f"[live] tool calls handled: {', '.join(names)}")
                    if "delegate_task" in names:
                        # The helper is done. Without this, >working< keeps its
                        # 30 s hold and masks every later emotion/speaking state.
                        policy.clear("working")
                        update_eyes()
                    break
                if flags(msg).get("interrupted"):
                    stats["interrupts"] += 1
                    policy.event("interrupted")
                    update_eyes()
                    bot.flush()               # drop audio the model just cancelled
                    print("[live] INTERRUPTED — bot stops, listening...")
                if flags(msg).get("turn_complete"):
                    if EYES_DEBUG:
                        print(f"[eyes-debug] turn_complete audio={turn_audio} "
                              f"mood_before={policy._mood}")
                    bot.end_turn()            # play the reply's last partial packet
                    if turn_audio:
                        # model's spoken turn finished: let the feeling fade
                        policy.end_turn()
                    else:
                        # user's turn ended, model hasn't spoken yet -> Nero thinks
                        policy.event("thinking")
                    update_eyes()

    run_t0 = time.perf_counter()
    tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
    if sys.stdin is not None:
        threading.Thread(target=read_commands, daemon=True).start()
    emit("hello", pid=os.getpid(), model=model, aec=type(aec).__name__,
         port=getattr(bot, "port", None), volume=getattr(bot, "volume", None))
    try:
        if args.secs > 0:
            try:
                await asyncio.wait_for(stop.wait(), timeout=args.secs)
            except asyncio.TimeoutError:
                pass
        else:
            print("[live] running with no time limit — press Ctrl+C to stop")
            await stop.wait()
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        mic.stop()
        if hasattr(bot, "set_state"):
            bot.set_state("listening")   # leave the bot awake, not stuck mid-reply
        bot.stop()
        await cm.__aexit__(None, None, None)

    elapsed = max(0.001, time.perf_counter() - run_t0)
    print("\n=== live session report ===")
    print(f"session length      : {elapsed:.1f}s")
    print(f"mic frames sent     : {stats['frames']} (~{stats['frames'] / elapsed:.0f}/s)")
    print(f"ws send time        : {send_stats()}")
    print(f"mic frames dropped  : {mic.dropped}")
    print(f"audio received      : {stats['audio_bytes']} B (~{stats['audio_bytes'] / 2 / 24000:.1f}s @24k)")
    print(f"playback underruns  : {bot.underruns}")
    print(f"reply latencies (ms): {stats['latencies']}")
    print(f"interruptions seen  : {stats['interrupts']}")
    print(f"emotions shown      : {', '.join(stats['emotions']) if stats['emotions'] else 'none'}")
    print(f"eye states seen     : {' -> '.join(stats['eye_states']) if stats['eye_states'] else 'none'}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pipeline", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("models").set_defaults(func=cmd_models)

    t = sub.add_parser("ttfa", help="text turn -> first-audio latency")
    t.add_argument("text", nargs="?",
                   default="Say hello and introduce yourself in one short sentence.")
    t.add_argument("--model", default=None)
    t.add_argument("--bare", action="store_true", help="no persona, no tools (pure latency)")
    t.add_argument("--timeout", type=float, default=45.0)
    t.set_defaults(func=cmd_ttfa)

    l = sub.add_parser("live", help="mic -> AEC -> Gemini -> speakers")
    l.add_argument("--model", default=None)
    l.add_argument("--aec", default=None, help="webrtc | gate | off")
    l.add_argument("--secs", type=float, default=20.0,
                   help="seconds to run; 0 = until Ctrl+C")
    l.add_argument("--batch", type=int, default=2,
                   help="mic frames per websocket send (each frame is 20 ms)")
    l.add_argument("--bare", action="store_true", help="no persona, no tools")
    l.add_argument("--bot", default=BOT_MODE, help="virtual (laptop speakers) | serial (Glyph speaker)")
    l.add_argument("--port", default=SERIAL_PORT, help="serial device for --bot serial")
    l.add_argument("--volume", type=float, default=BOT_VOLUME, help="serial-bot volume 0..1")
    l.set_defaults(func=cmd_live)

    return p


def main() -> None:
    args = build_parser().parse_args()
    try:
        asyncio.run(args.func(args))
    except KeyboardInterrupt:                 # systems without loop signal handlers
        print("\n[live] stopped")


if __name__ == "__main__":
    main()
