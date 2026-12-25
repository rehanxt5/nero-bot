#pragma once

// Glyph-S3 / ESP32-S3 pin map for the Alphecca Bot (OLED face variant).
// See ../HARDWARE.md for wiring.

// ---- Face display: 128x64 I2C OLED (SSD1306 0.96" or SH1106 1.3"), 4-pin ----
#define PIN_OLED_SDA 4    // I2C0 SDA
#define PIN_OLED_SCL 5    // I2C0 SCL
#define OLED_I2C_ADDR 0x3C
#define OLED_WIDTH   128
#define OLED_HEIGHT  64

// ---- Microphone: INMP441 I2S RX ----
#define PIN_MIC_BCLK 16
#define PIN_MIC_WS   15
#define PIN_MIC_SD   17

// ---- Amplifier: SmartElex MAX98357A I2S TX ----
#define PIN_AMP_BCLK 13
#define PIN_AMP_WS   14
#define PIN_AMP_DIN  18

// ---- Controls ----
#define PIN_PTT      6   // push-to-talk, active LOW (internal pull-up)
#define PIN_STATUS   21  // onboard LED (Glyph only)

// ---- Audio format ----
#define MIC_SAMPLE_RATE     16000  // capture rate (PCM16 mono)
#define SPEAKER_SAMPLE_RATE 24000  // realtime TTS output rate (PCM16 mono)
