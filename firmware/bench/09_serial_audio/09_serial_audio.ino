// Alphecca Bot — bench 09: USB-serial audio bridge.
// The laptop pipeline streams 24 kHz PCM16 mono over USB CDC;
// the C3 plays it through the MAX98357A + speaker.
// I2S: BCLK = IO1, LRC = IO10, DIN = IO0.
#include <ESP_I2S.h>

I2SClass i2s;

void setup() {
  Serial.begin(115200);
  Serial.setRxBufferSize(8192);
  i2s.setPins(1, 10, 0, -1, -1);
  i2s.begin(I2S_MODE_STD, 24000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
  Serial.println("bench 09: serial audio ready");
}

void loop() {
  static uint8_t buf[1024];
  int avail = Serial.available();
  if (avail <= 0) return;
  if (avail > (int)sizeof(buf)) avail = sizeof(buf);
  int n = Serial.read(buf, avail);
  if (n > 0) i2s.write(buf, n);
}
