// Alphecca Bot — bench 10: framed USB-serial audio → I2S (24 kHz PCM16 mono).
// Frame: A5 A5 len_lo len_hi crc8 payload
// Why framing: HWCDC has no flow control; if a byte is ever lost, raw PCM
// shifts permanently into loud fuzz. With frames + CRC we resync every 20 ms
// and a lost byte costs one click, not the whole stream.
#include <ESP_I2S.h>

I2SClass i2s;

static uint8_t frame[2048];
static size_t frame_len = 0, frame_fill = 0;
static uint8_t state = 0;            // 0-1 sync, 2-3 len, 4 crc, 5 payload
static uint8_t expect_crc = 0;
static unsigned long last_byte_ms = 0;

static uint8_t crc8(const uint8_t *d, size_t n) {
  uint8_t c = 0;
  for (size_t i = 0; i < n; i++) {
    c ^= d[i];
    for (uint8_t b = 0; b < 8; b++)
      c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x07) : (uint8_t)(c << 1);
  }
  return c;
}

void setup() {
  Serial.setRxBufferSize(16384);     // must be BEFORE begin(): HWCDC presets 256 B otherwise
  Serial.begin(115200);
  i2s.setPins(1, 10, 0, -1, -1);
  i2s.begin(I2S_MODE_STD, 24000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
}

void loop() {
  if (state != 0 && millis() - last_byte_ms > 250) state = 0;   // stalled frame -> resync

  while (Serial.available() > 0) {
    uint8_t b = (uint8_t)Serial.read();
    last_byte_ms = millis();
    switch (state) {
      case 0: if (b == 0xA5) state = 1; break;
      case 1: state = (b == 0xA5) ? 2 : 0; break;
      case 2: frame_len = b; state = 3; break;
      case 3:
        frame_len |= (uint16_t)b << 8;
        if (frame_len == 0 || frame_len > sizeof(frame)) {
          state = 0;
        } else {
          frame_fill = 0;
          state = 4;
        }
        break;
      case 4: expect_crc = b; state = 5; break;
      case 5:
        frame[frame_fill++] = b;
        if (frame_fill >= frame_len) {
          if (crc8(frame, frame_len) == expect_crc) {
            i2s.write(frame, frame_len);
          }
          state = 0;
        }
        break;
    }
  }
}
