# Alphecca Bot — Hardware Spec (ESP32-S3, OLED face, 3-day demo)

> **Note — this is the original v1 spec, kept for history.** The robot that was actually built is different: yellow ⌀80 mm shell, ESP32-C3 (Glyph C3), two 0.96" SSD1306 OLED eyes, MAX98357A + speaker, no on-bot microphone (the laptop mic feeds the pipeline). For the current wiring, see the header of `firmware/bench/11_eyes_sound/11_eyes_sound.ino`, the `guides/` wiring pages, and the README.

A cute desk bot that listens, thinks (server-side realtime LLM), and talks back.
The blue-ball character is now a **blue 3D-printed sphere** whose face is a small
**monochrome OLED** showing glowing eyes through eye-shaped windows in the shell.

## Board

**Two options — firmware is identical, difficulty differs a lot:**

- **Glyph-S3 dev board (recommended, already have):** ESP32-S3 + USB-C (power, flash,
  serial) + 3.3 V 900 mA regulator + **LiPo charger/BMS + auto USB/battery switch +
  battery slide switch + BAT pads**. "Hold power and recharge over USB-C" is built in.
- **Bare ESP32-S3-Mini-1 module:** chip + flash only. Needs a **carrier board + 3.3 V LDO
  + USB-UART (or native USB on IO19/20) + a separate LiPo charger** to power/flash/charge.
  Same pins and firmware, but significantly more wiring — not ideal for 3 days.

> Use the Glyph board unless you specifically have only bare Mini-1 modules.

Check flash/PSRAM (`esptool.py flash_id`) once. Firmware works without PSRAM.

## Bill of materials

| # | Part | Notes |
|---|------|-------|
| 1 | ESP32-S3 board | Glyph-S3 dev board, or Mini-1 + carrier |
| 2 | Face display | **128×64 I2C OLED** — 0.96" SSD1306 (4-pin, white or blue) **or** 1.3" SH1106 |
| 3 | Microphone | INMP441 I2S MEMS mic (omnidirectional) |
| 4 | Amplifier | SmartElex MAX98357A I2S 3.2 W class-D |
| 5 | Speaker | 3 W 4 Ω 40 mm |
| 6 | Battery (opt) | 3.7 V 1000 mAh LiPo → BAT pads (Glyph only) |
| 7 | Wiring | Dupont jumpers, USB-C cable + 5 V 2 A |
| 8 | Filament | Blue PLA |

**Pick one OLED.**
- `0.96" SSD1306 128×64 I2C 4-pin` — smallest, often blue-on-black (glowing blue eyes).
- `1.3" SH1106 128×64 I2C` — bigger eyes (slightly better face read on a 10–12 cm ball).

Both are monochrome: lights are one color. The blue ball color comes from the shell,
so the shell exposes only eye (and tiny mouth) windows and the OLED stays black elsewhere.
It will not reproduce the shader gradient/blush of the HTML — acceptable trade for the demo.

## Pin map (I2C display variant)

| Function | Module pin | Glyph GPIO | Notes |
|---|---|---|---|
| OLED SDA | SDA | IO4 | I2C0 |
| OLED SCL | SCL | IO5 | I2C0 |
| OLED VCC / GND | VCC / GND | 3V3 / GND | 4-pin, no RST |
| Mic BCLK | SCK | IO16 | I2S RX |
| Mic LRCLK | WS | IO15 | I2S RX |
| Mic data | SD | IO17 | I2S RX |
| Mic L/R | L/R → GND | — | left channel |
| Amp BCLK | BCLK | IO13 | I2S TX |
| Amp LRCLK | LRC | IO14 | I2S TX |
| Amp data | DIN | IO18 | I2S TX |
| PTT button | IO6 → GND | IO6 | internal pull-up, active LOW |
| Status LED | onboard | IO21 | Glyph only |

Two I2S peripherals (RX mic + TX amp) + one I2C bus; no pin conflicts.
UART0 (IO43/44) and native USB (IO19/20) stay free for flashing.

## Wiring notes

- OLED: `VCC→3V3`, `GND→GND`, `SDA→IO4`, `SCL→IO5`. Address `0x3C` (some 1.3" are `0x3D`).
  Scan with an I2C tool if unsure. 400 kHz bus is fine.
- INMP441: `VDD→3V3`, `GND→GND`, `L/R→GND` (left), `SCK→IO16`, `WS→IO15`, `SD→IO17`.
- MAX98357A: `VIN→5V` (louder) or `3V3`, `GND→GND`, `BCLK→IO13`, `LRC→IO14`, `DIN→IO18`.
  `GAIN` float = 9 dB; `SD` float = enabled.
- Speaker across `+`/`−`.
- ESP32-S3 has no internal DAC — audio is I2S → MAX98357A.

## Audio pipeline (low latency)

```
INMP441 ─I2S RX─► ESP32-S3 ─WebSocket(binary PCM16 16k)─► FastAPI bridge
                                                              │
                                              OpenAI Realtime / Gemini Live
                                              (STT+LLM+TTS, one stream)
                                                              │
MAX98357A ◄─I2S TX─ ESP32-S3 ◄─WebSocket(binary PCM16 24k)◄──┘
```

- Device captures mono PCM16 (16 kHz), chunks ~20–30 ms, streams up.
- Energy VAD gates sending; PTT overrides.
- Bridge relays state events so the OLED face animates and the mouth opens from audio amplitude.
- Barge-in: VAD during playback → cancel response → flush local playback.

### Latency budget (target)
| Stage | Target |
|---|---|
| mic chunk + network up | ~40 ms |
| realtime STT+LLM first token | 300–600 ms |
| TTS first audio | 150–400 ms |
| network down + I2S start | ~40 ms |

Realtime speech-to-speech → end-to-end first audio ~0.6–1.0 s. Batch would be 3–6 s.

## Rendering on the OLED

- U8g2 full framebuffer (1024 bytes). 2D draw: two white pill eyes + small mouth.
- Dirty-rect updates; expect ~30–40 fps over 400 kHz I2C.
- Ports the HTML math 1:1 — gaze spring, asymmetric blink/double-blink, saccade drift,
  happy `^ ^` arc, curious widen/tilt, sleepy droop, talk mouth from audio amplitude.

## Shell (3D print)

- Blue sphere (~100 mm). **Front bezel with two eye windows** (and optional mouth slot)
  that clips the OLED behind it; **back hemisphere**; internal cradle for board + speaker
  + LiPo; **base ring** (lathe profile from the HTML `dockPoints`, scaled) to sit on a desk.
- Shell hides the black OLED margins; only the glowing eyes show through.
- STLs generated by `shell/make_shell.py` (trimesh) — parametric on ball diameter, eye
  window size/position, and base ring.
```
```
