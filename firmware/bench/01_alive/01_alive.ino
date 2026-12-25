// Nero bench 01 — "board alive"
// Glyph ESP32-C3 · USB-C (USB-Serial/JTAG)
// Prints a heartbeat every 3 s and scans the hardware I2C bus
// (Glyph silkscreen SDA=IO4, SCL=IO5) so the OLED shows up the
// moment it's wired: expect exactly one device @ 0x3C.
#include <Wire.h>

void setup() {
  Serial.begin(115200);
  delay(1200);
  Serial.println("\n[nero-bench] Glyph C3 alive - USB CDC ok");
  Serial.println("[nero-bench] scanning HW I2C every 3 s; wire the LEFT eye:");
  Serial.println("             VCC->3V3  GND->GND  SDA->SDA  SCK->SCL");
  Wire.begin();           // IO4/IO5 per Glyph pinout
  Wire.setClock(400000);
  pinMode(21, OUTPUT);    // LED candidate (Glyph family convention)
}

void loop() {
  static uint32_t n = 0;
  digitalWrite(21, (n & 1) ? LOW : HIGH);
  Serial.printf("[beat %lu] scan:", ++n);
  byte found = 0;
  for (uint8_t a = 1; a < 127; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) { Serial.printf(" 0x%02X", a); found++; }
  }
  if (!found) Serial.println("  (nothing yet)");
  else       Serial.printf("  <- %d device(s)\n", found);
  delay(3000);
}
