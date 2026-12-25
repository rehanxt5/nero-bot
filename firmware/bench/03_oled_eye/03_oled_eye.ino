// Alphecca Bot — bench 03: single left-eye OLED test (portrait, blink).
// Left eye uses SDA = IO4, SCL = IO5. SW-I2C so it binds exactly these pins.
#include <U8g2lib.h>

U8G2_SSD1306_128X64_NONAME_F_SW_I2C eye(U8G2_R1, /*clock=*/ 5, /*data=*/ 4, U8X8_PIN_NONE);

void setup() {
  Serial.begin(115200);
  eye.begin();
  Serial.println("eye test running");
}

void loop() {
  eye.clearBuffer();
  eye.drawRBox(20, 34, 24, 60, 12);   // tall pill = open eye
  eye.sendBuffer();
  delay(1400);

  eye.clearBuffer();
  eye.drawBox(20, 62, 24, 4);         // thin line = blink
  eye.sendBuffer();
  delay(220);
}
