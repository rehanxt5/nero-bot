"""
Alphecca Bot — realtime voice bridge (Day-0 test harness).

Browser (or the ESP32 firmware later) streams microphone PCM16 up this WebSocket;
this bridge relays it to an OpenAI Realtime speech-to-speech session and streams
the spoken reply's PCM16 back down, plus small JSON state events so the face can
animate (idle / listening / thinking / speaking) and lip-sync.

Run:
    pip install -r requirements.txt
    cp .env.example .env        # fill OPENAI_API_KEY
    uvicorn server:app --port 8787
    open http://localhost:8787

Protocol on /ws (identical to what the firmware will speak):
    client -> server : binary  = raw PCM16 mono, 24000 Hz, little-endian
    server -> client : binary  = raw PCM16 mono, 24000 Hz (bot voice)
    server -> client : text    = {"type":"state","value":"idle|listening|thinking|speaking"}
                                 {"type":"transcript","role":"user|bot","value":"..."}
                                 {"type":"ready"} / {"type":"error","value":"..."}

Note: Realtime event names track OpenAI's API. If a field is rejected on your
account's current API version, the bridge logs the error event verbatim so it is
a one-line fix.
"""

import asyncio
import base64
import json
import os

import aiohttp
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

load_dotenv()

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
REALTIME_MODEL = os.getenv("REALTIME_MODEL", "gpt-4o-realtime-preview")
REALTIME_VOICE = os.getenv("REALTIME_VOICE", "shimmer")
BOT_INSTRUCTIONS = os.getenv(
    "BOT_INSTRUCTIONS",
    "You are Alphecca, a cute, friendly little blue desk robot. Keep replies "
    "short, warm and playful. You are speaking out loud through a small speaker.",
)

app = FastAPI()

_HERE = os.path.dirname(os.path.abspath(__file__))


@app.get("/")
async def index():
    return FileResponse(os.path.join(_HERE, "static", "index.html"))


def _realtime_url() -> str:
    return f"wss://api.openai.com/v1/realtime?model={REALTIME_MODEL}"


def _headers() -> dict:
    h = {"Authorization": f"Bearer {OPENAI_API_KEY}"}
    if "preview" in REALTIME_MODEL:
        h["OpenAI-Beta"] = "realtime=v1"
    return h


def _session_update() -> dict:
    return {
        "type": "session.update",
        "session": {
            "modalities": ["audio", "text"],
            "instructions": BOT_INSTRUCTIONS,
            "voice": REALTIME_VOICE,
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm16",
            "input_audio_transcription": {"model": "whisper-1"},
            "turn_detection": {
                "type": "server_vad",
                "threshold": 0.5,
                "prefix_padding_ms": 300,
                "silence_duration_ms": 500,
            },
        },
    }


async def _send_state(browser: WebSocket, value: str):
    try:
        await browser.send_json({"type": "state", "value": value})
    except Exception:
        pass


async def _pump_browser_to_openai(browser: WebSocket, oa: aiohttp.ClientWebSocketResponse):
    """Browser mic PCM16 -> realtime input_audio_buffer.append."""
    while True:
        msg = await browser.receive()
        if msg.get("type") == "websocket.disconnect":
            break
        data = msg.get("bytes")
        text = msg.get("text")
        if data:
            await oa.send_json(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(data).decode("ascii"),
                }
            )
        elif text:
            try:
                ctl = json.loads(text)
            except Exception:
                continue
            # Allow the client to interrupt the current reply (barge-in).
            if ctl.get("type") == "cancel":
                await oa.send_json({"type": "response.cancel"})


async def _pump_openai_to_browser(browser: WebSocket, oa: aiohttp.ClientWebSocketResponse):
    """Realtime audio + events -> browser."""
    async for raw in oa:
        if raw.type == aiohttp.WSMsgType.TEXT:
            evt = json.loads(raw.data)
        elif raw.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
            break
        else:
            continue

        t = evt.get("type")
        if t == "response.audio.delta":
            await browser.send_bytes(base64.b64decode(evt["delta"]))
        elif t == "input_audio_buffer.speech_started":
            await _send_state(browser, "listening")
        elif t == "input_audio_buffer.speech_stopped":
            await _send_state(browser, "thinking")
        elif t == "response.audio.delta.first":
            await _send_state(browser, "speaking")
        elif t in ("response.audio.done", "response.done"):
            await _send_state(browser, "idle")
        elif t == "response.audio_transcript.delta":
            frag = evt.get("delta", "")
            if frag:
                await browser.send_json({"type": "transcript", "role": "bot", "value": frag})
        elif t == "conversation.item.input_audio_transcription.completed":
            txt = evt.get("transcript", "")
            if txt:
                await browser.send_json({"type": "transcript", "role": "user", "value": txt})
        elif t == "error":
            print("OPENAI ERROR:", json.dumps(evt))
            err = evt.get("error", {})
            await browser.send_json(
                {"type": "error", "value": f"{err.get('type', '')}: {err.get('message', '')}"}
            )


@app.websocket("/ws")
async def ws(browser: WebSocket):
    await browser.accept()

    if not OPENAI_API_KEY:
        await browser.send_json({"type": "error", "value": "OPENAI_API_KEY not set"})
        await browser.close()
        return

    timeout = aiohttp.ClientTimeout(total=None)
    session = aiohttp.ClientSession(timeout=timeout)
    try:
        oa = await session.ws_connect(_realtime_url(), headers=_headers(), max_msg_size=0)
    except Exception as e:
        await browser.send_json({"type": "error", "value": f"connect failed: {e}"})
        await session.close()
        await browser.close()
        return

    try:
        await oa.send_json(_session_update())
        await browser.send_json({"type": "ready"})
        await _send_state(browser, "idle")

        up = asyncio.create_task(_pump_browser_to_openai(browser, oa))
        down = asyncio.create_task(_pump_openai_to_browser(browser, oa))
        done, pending = await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
        for p in pending:
            p.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        try:
            await oa.close()
        except Exception:
            pass
        await session.close()
        try:
            await browser.close()
        except Exception:
            pass
