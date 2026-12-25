// Alphecca Bot — bench 06: 440 Hz tone through the MAX98357A.
// Glyph C3 I2S: BCLK = IO1, LRC = IO10, DIN = IO0.  Amp: VIN on 5V, SD/GAIN empty.
#include <ESP_I2S.h>

I2SClass i2s;

void setup() {
  Serial.begin(115200);
  i2s.setPins(1, 10, 0, -1, -1);   // bclk, ws, dout
  i2s.begin(I2S_MODE_STD, 16000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
  Serial.println("bench 06: 440 Hz tone");
}

void loop() {
  static int phase = 0;
  int16_t buf[160];
  for (int i = 0; i < 160; i++) {
    buf[i] = (int16_t)(4000.0 * sin(2.0 * PI * 440.0 * (double)phase / 16000.0));
    phase = (phase + 1) % 16000;
  }
  i2s.write((uint8_t *)buf, sizeof(buf));
}
