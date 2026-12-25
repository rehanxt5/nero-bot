// Alphecca Bot — bench 07: short melody, high amplitude.
// I2S: BCLK = IO1, LRC = IO10, DIN = IO0.  Loudness also depends on amp VIN (5V = full power).
#include <ESP_I2S.h>

I2SClass i2s;

const float MELODY[] = {523.25, 659.25, 783.99, 1046.50, 783.99, 659.25, 523.25, 0};
const int   N_NOTES  = 8;
const float AMP      = 18000.0;   // 0..32767 — ~55 % of full scale

void playNote(float freq, int ms, float amp) {
  long n = (long)16000 * ms / 1000;
  int16_t buf[256];
  float ph = 0.0, step = 2.0 * PI * freq / 16000.0;
  while (n > 0) {
    int chunk = n > 256 ? 256 : (int)n;
    for (int i = 0; i < chunk; i++) {
      buf[i] = (int16_t)(amp * sin(ph));
      ph += step;
      if (ph > 2.0 * PI) ph -= 2.0 * PI;
    }
    i2s.write((uint8_t *)buf, chunk * 2);
    n -= chunk;
  }
}

void setup() {
  Serial.begin(115200);
  i2s.setPins(1, 10, 0, -1, -1);
  i2s.begin(I2S_MODE_STD, 16000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
  Serial.println("bench 07: melody");
}

void loop() {
  for (int i = 0; i < N_NOTES; i++) {
    if (MELODY[i] > 0) playNote(MELODY[i], 170, AMP);
    playNote(1.0, 40, 0.0);          // short gap
  }
  delay(600);
}
