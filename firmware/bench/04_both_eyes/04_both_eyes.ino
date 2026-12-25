// Alphecca Bot — bench 04: both eyes blink together.
// Left eye:  SDA = IO4, SCL = IO5.
// Right eye: SDA = IO6, SCL = IO7  (separate pair: both modules answer at 0x3C).
#include <U8g2lib.h>

U8G2_SSD1306_128X64_NONAME_F_SW_I2C leftEye (U8G2_R1, /*clock=*/ 5, /*data=*/ 4, U8X8_PIN_NONE);
U8G2_SSD1306_128X64_NONAME_F_SW_I2C rightEye(U8G2_R1, /*clock=*/ 7, /*data=*/ 6, U8X8_PIN_NONE);

void setup() {
  Serial.begin(115200);
  leftEye.begin();
  rightEye.begin();
  Serial.println("both eyes test running");
}

void loop() {
  leftEye.clearBuffer();
  leftEye.drawRBox(20, 34, 24, 60, 12);   // open
  leftEye.sendBuffer();
  rightEye.clearBuffer();
  rightEye.drawRBox(20, 34, 24, 60, 12);  // open
  rightEye.sendBuffer();
  delay(1200);

  leftEye.clearBuffer();
  leftEye.drawBox(20, 62, 24, 4);         // blink
  leftEye.sendBuffer();
  rightEye.clearBuffer();
  rightEye.drawBox(20, 62, 24, 4);        // blink
  rightEye.sendBuffer();
  delay(200);
}
