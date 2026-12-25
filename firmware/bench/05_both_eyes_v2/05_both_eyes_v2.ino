// Alphecca Bot — bench 05: both eyes, synchronized smooth blink.
// Left eye:  hardware I2C on SDA = IO4, SCL = IO5, 400 kHz (fast refresh).
// Right eye: software I2C on SDA = IO6, SCL = IO7 (the two panels share address 0x3C).
#include <Wire.h>
#include <U8g2lib.h>

U8G2_SSD1306_128X64_NONAME_F_HW_I2C leftEye (U8G2_R1, U8X8_PIN_NONE, /*clock=*/ 5, /*data=*/ 4);
U8G2_SSD1306_128X64_NONAME_F_SW_I2C rightEye(U8G2_R1, /*clock=*/ 7, /*data=*/ 6, U8X8_PIN_NONE);

void compose(U8G2 &d, int h) {          // h = eye opening height, px
  d.clearBuffer();
  if (h < 6) {
    d.drawBox(20, 62, 24, 4);           // eyelid closed
  } else {
    int y = 64 - h / 2;                 // shrink/grow around the centre line
    d.drawRBox(20, y, 24, h, h / 4);
  }
}

void show(int h) {                      // draw both, then push back-to-back
  compose(leftEye, h);
  compose(rightEye, h);
  leftEye.sendBuffer();
  rightEye.sendBuffer();
}

void setup() {
  Serial.begin(115200);
  leftEye.setBusClock(400000);
  leftEye.begin();
  rightEye.begin();
  leftEye.setContrast(255);             // max brightness
  rightEye.setContrast(255);
  Serial.println("bench 05 both eyes v2");

  for (int i = 0; i < 3; i++) {         // diagnostics: both panels flood white
    leftEye.clearBuffer();
    leftEye.drawBox(0, 0, 64, 128);
    leftEye.sendBuffer();
    rightEye.clearBuffer();
    rightEye.drawBox(0, 0, 64, 128);
    rightEye.sendBuffer();
    delay(300);
    leftEye.clearBuffer();
    leftEye.sendBuffer();
    rightEye.clearBuffer();
    rightEye.sendBuffer();
    delay(300);
  }
}

void loop() {
  show(60); delay(1000);                // open
  show(42); delay(45);                  // eyelid starts to close (up-down)
  show(26); delay(45);
  show(12); delay(45);
  show(4);  delay(160);                 // closed
  show(12); delay(45);                  // opens again
  show(26); delay(45);
  show(42); delay(45);
}
