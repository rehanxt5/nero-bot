// Alphecca Bot — bench 12: right-panel probe (no U8g2 needed).
// 1) bit-bang bus (SDA IO6 / SCL IO7): ACK-test SSD1306 addresses 0x3C / 0x3D,
//    then again with SDA/SCL SWAPPED to catch a wire plugged into the wrong pin
// 2) if the panel ACKs, send the raw init + "entire display ON" (0xA5) so the
//    panel goes fully white if it is alive
// 3) hardware bus (SDA IO4 / SCL IO5): I2C scan for the left panel
#include <Arduino.h>
#include <Wire.h>
#include <soc/soc.h>
#include <soc/gpio_reg.h>
#include <esp_cpu.h>

static uint32_t sdaBit = 1u << 6, sclBit = 1u << 7;   // right panel: SDA IO6, SCL IO7
static uint32_t bitCycles = 200;                      // 1.25 us at 160 MHz

static void rI2cInit() { pinMode(6, INPUT_PULLUP); pinMode(7, INPUT_PULLUP); }
static inline void sdaHi() { REG_WRITE(GPIO_ENABLE_W1TC_REG, sdaBit); }
static inline void sdaLo() { REG_WRITE(GPIO_OUT_W1TC_REG, sdaBit); REG_WRITE(GPIO_ENABLE_W1TS_REG, sdaBit); }
static inline void sclHi() { REG_WRITE(GPIO_ENABLE_W1TC_REG, sclBit); }
static inline void sclLo() { REG_WRITE(GPIO_OUT_W1TC_REG, sclBit); REG_WRITE(GPIO_ENABLE_W1TS_REG, sclBit); }
static inline int  sdaRead() {
  return (int)((REG_READ(GPIO_IN_REG) >> (sdaBit == (1u << 6) ? 6 : 7)) & 1u);
}
static inline void bitDelay() {
  const uint32_t t0 = esp_cpu_get_cycle_count();
  while ((esp_cpu_get_cycle_count() - t0) < bitCycles) { }
}
static void rI2cStart() { sdaHi(); sclHi(); bitDelay(); sdaLo(); bitDelay(); sclLo(); }
static void rI2cStop()  { sdaLo(); bitDelay(); sclHi(); bitDelay(); sdaHi(); bitDelay(); }
static bool rI2cWriteAck(uint8_t b) {           // true when the device ACKs
  for (int i = 0; i < 8; i++) {
    if (b & 0x80) sdaHi(); else sdaLo();
    b <<= 1;
    bitDelay();
    sclHi(); bitDelay();
    sclLo();
  }
  sdaHi(); bitDelay();                          // ACK slot
  sclHi(); bitDelay();
  const bool ack = sdaRead() == 0;
  sclLo();
  return ack;
}

static bool sendCmd(uint8_t cmd) {              // control byte 0x00 = command
  rI2cStart();
  const bool ok = rI2cWriteAck(0x78) && rI2cWriteAck(0x00) && rI2cWriteAck(cmd);
  rI2cStop();
  return ok;
}

static void panelInit() {                       // classic SSD1306 bring-up
  sendCmd(0xAE);                                // display off
  sendCmd(0xD5); sendCmd(0x80);                 // clock divide
  sendCmd(0xA8); sendCmd(0x3F);                 // multiplex 64
  sendCmd(0xD3); sendCmd(0x00);                 // display offset
  sendCmd(0x40);                                // start line 0
  sendCmd(0x8D); sendCmd(0x14);                 // charge pump ON
  sendCmd(0x20); sendCmd(0x00);                 // horizontal addressing
  sendCmd(0xA1);                                // segment remap
  sendCmd(0xC8);                                // COM scan direction
  sendCmd(0xDA); sendCmd(0x12);                 // COM pins
  sendCmd(0x81); sendCmd(0xCF);                 // contrast
  sendCmd(0xD9); sendCmd(0xF1);                 // precharge
  sendCmd(0xDB); sendCmd(0x40);                 // VCOM detect
  sendCmd(0xA4);                                // show RAM
  sendCmd(0xA6);                                // normal (not inverted)
}

void setup() {
  Serial.begin(115200);
  delay(200);
  const uint32_t mhz = getCpuFrequencyMhz();
  bitCycles = (mhz * 5) / 4;
  Serial.printf("\nbench 12 right-panel probe (%u MHz, bit delay %u cycles)\n",
                (unsigned)mhz, (unsigned)bitCycles);

  rI2cInit();

  bool found = false;
  for (int swapped = 0; swapped < 2 && !found; swapped++) {
    if (swapped) { sdaBit = 1u << 7; sclBit = 1u << 6; }
    else         { sdaBit = 1u << 6; sclBit = 1u << 7; }
    Serial.printf("[probe] bus SDA=IO%lu SCL=IO%lu\n",
                  (unsigned long)(sdaBit == (1u << 6) ? 6 : 7),
                  (unsigned long)(sclBit == (1u << 6) ? 6 : 7));
    for (uint8_t a : {(uint8_t)0x3C, (uint8_t)0x3D}) {
      rI2cStart();
      const bool ack = rI2cWriteAck(a << 1);
      rI2cStop();
      Serial.printf("[probe]   addr 0x%02X: %s\n", a, ack ? "ACK" : "no ack");
      if (ack && a == 0x3C) found = true;
    }
  }

  sdaBit = 1u << 6; sclBit = 1u << 7;           // back to the normal wiring
  if (found) {
    panelInit();
    const bool allOn = sendCmd(0xA5);           // entire display ON: full white
    Serial.printf("[probe] init + all-pixels-on sent (%s) — panel should be LIT\n",
                  allOn ? "ok" : "send failed");
  } else {
    Serial.println("[probe] no ACK in either wiring — panel not answering");
  }

  Wire.begin(/*sda=*/4, /*scl=*/5);
  Wire.setClock(400000);
  Serial.print("[probe] HW bus scan (left panel):");
  for (uint8_t a = 1; a < 127; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) Serial.printf(" 0x%02X", a);
  }
  Serial.println();
}

void loop() {
  static uint32_t t0 = 0;
  if (millis() - t0 > 3000) { t0 = millis(); Serial.println("[probe] alive"); }
}
