# Nero — Alphecca Bot

Nero is a small round desktop robot: a ⌀80 mm 3D-printed yellow shell, two 0.96" OLED eyes, and a MAX98357A amplifier + speaker driven by a PCBCUPID Glyph ESP32-C3. A laptop does the heavy lifting — microphone, echo cancellation, Gemini 4 Live (speech-to-speech), live web search — and streams the reply as PCM down the USB cable to the bot.

Built by **Rehan** and **Shelly** at **Alphecca Studios**.

## Project brief

Nero is a small round desk robot made at Alphecca Studios by Rehan and Shelly. It has a ⌀80 mm 3D-printed yellow shell, two OLED eyes that blink, look around and change expression, and a small speaker that gives it a voice. The brain runs on a laptop: it listens through the microphone, cancels the echo of its own speaker, talks to Gemini 4 Live, and sends the reply down the USB cable to the bot.

The aim was a desk companion that feels good to talk to. It listens continuously and handles normal pauses in speech, shows emotion on its face, looks up current information on the web when asked, and hands longer tasks to a helper model.

How it is put together:

- **Shell:** front and back hemispheres plus a base ring, printed in yellow PLA, with eye windows, a speaker grille, a USB-C exit and printed mounts for the board, both OLEDs and the speaker. The halves clamp together with six M3 screws.
- **Firmware:** ESP32-C3 code for the eye animations and audio playback. Two SSD1306 OLEDs (128×64) show the face, and a MAX98357A I2S amp drives a 3.5 cm speaker. It takes single-letter commands for eye states and framed 24 kHz PCM for sound.
- **Pipeline and panel:** Python code for microphone capture, Speex echo cancellation, the Gemini Live session, the `set_emotion`, `search_web` and `delegate_task` tools, and a browser control panel at `127.0.0.1:8791`.

The repo has the CAD in `shell/`, firmware in `firmware/`, laptop code in `pipeline/` and `panel/`, wiring guides in `guides/`, and a short demo in `demo/nero-demo.mp4`.

## Demo

[demo/nero-demo.mp4](demo/nero-demo.mp4)

Build clips: [demo/build/nero-desk.mp4](demo/build/nero-desk.mp4) and [demo/build/nero-demo.mp4](demo/build/nero-demo.mp4).

## How it works

```
laptop mic ──► 16 kHz PCM ──► Speex AEC ──► Gemini 4 Live (speech-to-speech + tools)
                                                     │
                       tool calls ◄──────────────────┤  set_emotion · search_web · delegate_task
                                                     │  24 kHz PCM
                                                     ▼
                        framed USB serial 115200 ──► Glyph ESP32-C3
                                                            ├──► MAX98357A ──► speaker
                                                            └──► 2× SSD1306 OLED eyes
```

- **Turn-taking:** Gemini VAD set to low/low sensitivity, 700 ms silence, 300 ms prefix padding, so short pauses do not end the turn.
- **Echo:** Speex AEC (pyaec) cancels the speaker with a reference of the audio actually written to the bot; a half-duplex gate keeps the mic out of Gemini while the bot speaks unless the mic is clearly loud (deliberate barge-in, RMS ≥ 1500).
- **Tools (blocking):** the model waits for the real result before it answers, so there is no early answer or self-contradiction.
  - `set_emotion` — drives the eye state on the bot.
  - `search_web` — one SearXNG search (Yandex engine) with the model's query, results attached to a single DeepSeek helper call, short answer back.
  - `delegate_task` — a stateless helper agent on the laptop (DeepSeek on Vertex, Gemini fallback) for reasoning/writing/coding or multi-search jobs.

## Repository layout

| Path | What it is |
|---|---|
| `shell/` | 3D-printable CAD: Shapr3D (`.sc`), `.step`, `.3mf` and `.stl`. Latest print-ready set: `shell/alphecca_v2_4_print_parts.3mf`, `shell/alphecca_v2_4_front.stl`, `shell/alphecca_v2_4_back.stl`, `shell/alphecca_v2_4_stand.stl`. Earlier iterations (v1 → v2.4) are kept for history; `shell/parts/` holds the front/back panels and stand on their own. |
| `firmware/` | ESP32-C3 firmware and bring-up sketches. `firmware/bench/11_eyes_sound/` is the firmware the bot runs (eyes + sound); `eyes.h` and `eyes_portable.js` are the eye renderer; `bench/01…12` are the earlier bench tests; `include/pins.h` is the original pin map. |
| `pipeline/` | Laptop voice pipeline (Python): mic → AEC → Gemini Live → framed USB serial PCM → bot. |
| `panel/` | Local web control panel: Run/Stop the pipeline, preview and pin eye states, blink, live terminal, SearXNG probe. |
| `guides/` | HTML wiring guides and the OLED eye simulator. |
| `bridge/` | Early day-0 voice loop test (browser ↔ WebSocket ↔ OpenAI Realtime); legacy, not used by the bot. |
| `tools/eye_bridge.py` | Tiny HTTP↔serial bridge that lets a browser page drive the eye commands. |
| `HARDWARE.md` | Original v1 hardware spec (see the note at its top). |

## Hardware and bill of materials

| Item | Qty | Notes |
|---|---|---|
| PCBCUPID Glyph ESP32-C3 dev board | 1 | USB-C for power, flashing and serial |
| 0.96" SSD1306 128×64 I2C OLED (4-pin) | 2 | One per eye, mounted portrait (`U8G2_R1`); left on hardware I2C, right on bit-banged I2C |
| SmartElex MAX98357A I2S audio breakout | 1 | VIN from 5 V; GAIN and SD left open (9 dB, always enabled) |
| ⌀35.5 mm 4 Ω 3 W speaker | 1 | Drops into the printed speaker cradle |
| M3×8 self-tapping screws | 6 | Clamp the two shell halves together |
| 3D-printed shell (PLA) | 1 set | Front shell, back shell and base ring; yellow PLA, ⌀80 mm. Print from `shell/alphecca_v2_4_print_parts.3mf` (STLs in `shell/`) |
| Dupont jumper wires | 18 | Glyph ↔ OLEDs ↔ amp, under 15 cm each (see the wiring table below and `guides/bench-wiring-guide.html`) |
| Foam pad / tape, foam gasket ring | as needed | Hold the OLEDs against the eye windows; cushion the speaker |
| USB-C cable + 5 V USB supply | 1 | Power and data to the laptop. This build is USB-C powered, no battery |

The host is a laptop with a microphone running the pipeline (optional laptop speakers with `--bot virtual`).

Wiring used by the current firmware (see the header of `firmware/bench/11_eyes_sound/11_eyes_sound.ino`):

| Function | Pins |
|---|---|
| Left eye OLED | I2C0: SDA IO4, SCL IO5 (400 kHz hardware I2C) |
| Right eye OLED | bit-banged I2C: SDA IO6, SCL IO7 |
| MAX98357A amp | BCLK IO1, LRC IO10, DIN IO0 (VIN 5 V, GAIN/SD left open) |

## Firmware

The bot runs `firmware/bench/11_eyes_sound/11_eyes_sound.ino` (keep `eye_state.h` beside it). Flash with the Arduino IDE, ESP32 Arduino core 3.x (for `ESP_I2S.h`) and the U8g2 library, target ESP32-C3 (Glyph). Serial runs at 115200.

On boot the eyes play the boot animation; sound starts off — send `s` to enable.

**Serial protocol**

- ASCII command characters: `b` blink · `o` boot animation · `i` idle · `l` listening · `t` thinking · `h` happy · `d` sad · `v` speaking · `!` interrupted · `z` standby · `c` curious · `u` surprised · `y` sleepy · `x` flush PCM · `p` chime · `s` toggle sound · `?` help.
- Audio frames: `A5 A5 <len_lo> <len_hi> <crc8> <payload>`, where `<payload>` is 20 ms of mono PCM16 at 24 kHz and `crc8` is CRC-8 (poly 0x07) over the payload.

## Laptop pipeline

Requires Python 3.11+ (developed on 3.14, macOS arm64) and a microphone.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r pipeline/requirements.txt
cp .env.example .env        # then fill in the keys
```

`pyaec` ships as a macOS arm64 wheel. On another platform where it does not install, run with `--aec gate` or `--aec off` instead of `speex`.

**Environment (`.env`):**

| Variable | Purpose |
|---|---|
| `GOOGLE_AI_STUDIO_KEY` | **Required.** Gemini API key — Gemini 4 Live and the fallback text helper. |
| `ALPHECCA_VERTEX_CREDS` | Optional. Absolute path to a Google Cloud service-account JSON for the Vertex-hosted DeepSeek helper. |
| `ALPHECCA_VERTEX_URL` | Vertex OpenAI-compatible chat-completions endpoint for your project. |
| `ALPHECCA_SEARXNG_URL` | SearXNG instance used by `search_web` (default `http://127.0.0.1:34567`, JSON API enabled). |
| `ALPHECCA_BOT` | `virtual` (laptop speakers) or `serial` (Glyph speaker). |
| `ALPHECCA_SERIAL_PORT` | Serial device for `--bot serial` (auto-detects `/dev/cu.usbmodem*` if unset). |

Everything else (VAD timing, thinking level, half-duplex/barge threshold, search engines, AEC mode, volume) is optional and documented in `.env.example` and `pipeline/config.py`. **Never commit `.env`** — the repo's `.gitignore` excludes it.

**Run:**

```bash
./.venv/bin/python -m pipeline.main live --bot virtual             # talk through laptop speakers
./.venv/bin/python -m pipeline.main live --bot serial --port /dev/cu.usbmodemXXXX
```

Other subcommands:

```bash
./.venv/bin/python -m pipeline.main models    # list live-capable models for the key
./.venv/bin/python -m pipeline.main ttfa      # text turn → first-audio latency benchmark
```

**Web search:** `search_web` and the helper's web lookups expect a local SearXNG instance with the JSON API enabled. Start one (e.g. the Docker `searxng` container) and point `ALPHECCA_SEARXNG_URL` at it. Without it, `search_web` returns an error and the model answers from its own knowledge.

## Control panel

```bash
./.venv/bin/python -m panel
```

Serves the panel at <http://127.0.0.1:8791> (opens a browser; `--no-open` to skip, `--port` to change). From there: Run/Stop the pipeline, preview or pin eye states, blink, watch the pipeline's terminal output live, and probe SearXNG.

## Guides

Open any of the HTML files in a browser:

- `guides/bench-wiring-guide.html` — C3 + 2× OLED + MAX98357A wiring
- `guides/amp-pin-map.html`, `guides/amp-to-glyph-wiring.html`, `guides/oled-left-wiring.html` — per-part wiring
- `guides/shell-v22-inside-guide.html` — what is inside the shell and how it opens
- `guides/eye-oled-simulator.html`, `guides/bot-code/eye-oled-simulator-v2.html` — OLED eye simulators (can be driven over serial via `tools/eye_bridge.py`)

## Legacy bridge (`bridge/`)

The first voice-loop harness: browser mic → WebSocket → OpenAI Realtime → browser speakers, using the browser's own echo cancellation. Independent of the current pipeline.

```bash
cd bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill OPENAI_API_KEY
uvicorn server:app --port 8787
# open http://localhost:8787
```

## Notes

- `HARDWARE.md` is the original v1 plan (blue ESP32-S3 sphere, one OLED, on-bot INMP441 mic). The built robot differs: yellow ⌀80 mm shell, ESP32-C3, two OLEDs, MAX98357A, mic on the laptop. Use the pin table above.
- No API keys or credentials live in this repository; `pipeline/config.py` reads them from `.env`.
- The persona system prompt for Gemini 4 Live is in `pipeline/gemini/prompts.py`.
