// Alphecca Bot — bench 02: I2C scanner for the left-eye OLED.
// Expect "FOUND: 0x3C" repeating in the Serial Monitor.
#include <Wire.h>

void setup() {
  Serial.begin(115200);
  Wire.begin(4, 5);   // SDA = IO4, SCL = IO5 (Glyph C3)
  delay(500);
}

void loop() {
  Serial.println("scanning...");
  for (byte a = 8; a < 120; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) {
      Serial.print("FOUND: 0x");
      Serial.println(a, HEX);
    }
  }
  delay(3000);
}
