// Alphecca Bot — bench 11: eyes + sound together.
//
// Eyes: left  = hardware I2C (SDA IO4, SCL IO5, 400 kHz).
//       right = fast bit-banged I2C on SDA IO6 / SCL IO7, driven straight from
//               the C3's GPIO registers. u8g2's own Arduino SW-I2C managed only
//               ~9 kHz here (873 ms per frame: pinMode churn + 5 µs delays per
//               bit), which is why the eyes never blinked in sync. This
//               transport runs at ~400 kHz like the hardware bus.
//       Both panels sit portrait (U8G2_R1 -> 64x128 canvas), one eye per panel.
//       One clock drives both frames, so the eyes blink together, vertically.
//
// Sound: MAX98357A on I2S BCLK IO1 / LRC IO10 / DIN IO0 (amp VIN 5V, SD/GAIN
//        empty). A FreeRTOS task keeps the I2S stream fed — silence between
//        notes — so a slow display refresh can never starve the DMA.
//
// Serial (USB CDC 115200):  'b' blink now   'p' chime   '?' help
//   plus streamed audio from the laptop, frame = A5 A5 len_lo len_hi crc8 payload
//   (payload = 20 ms PCM16 mono @ 24 kHz). Frames land in a 32 KB ring that the
//   audio task drains, so a slow display refresh can never starve I2S.

#include <Arduino.h>
#include <ESP_I2S.h>
#include <U8g2lib.h>
#include <Wire.h>
#include <soc/soc.h>
#include <soc/gpio_reg.h>
#include <esp_cpu.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include <math.h>
#include <string.h>

#include "eye_state.h"

// ------------------------------------------------------------------ displays
U8G2_SSD1306_128X64_NONAME_F_HW_I2C leftEye (U8G2_R1, U8X8_PIN_NONE, /*clock=*/5, /*data=*/4);
U8G2 rightEye;                              // set up in setup() with the fast transport

// --- fast open-drain I2C on IO6 (SDA) / IO7 (SCL), for the right panel only
static const uint32_t SDA_BIT = 1u << 6, SCL_BIT = 1u << 7;

static void rI2cInit() {
  pinMode(6, INPUT_PULLUP);                 // IO_MUX -> GPIO, pull-up on
  pinMode(7, INPUT_PULLUP);
}
static inline void sdaHi() { REG_WRITE(GPIO_ENABLE_W1TC_REG, SDA_BIT); }             // release
static inline void sdaLo() { REG_WRITE(GPIO_OUT_W1TC_REG, SDA_BIT); REG_WRITE(GPIO_ENABLE_W1TS_REG, SDA_BIT); }
static inline void sclHi() { REG_WRITE(GPIO_ENABLE_W1TC_REG, SCL_BIT); }
static inline void sclLo() { REG_WRITE(GPIO_OUT_W1TC_REG, SCL_BIT); REG_WRITE(GPIO_ENABLE_W1TS_REG, SCL_BIT); }
static inline int  sdaRead() { return (REG_READ(GPIO_IN_REG) >> 6) & 1u; }
static uint32_t bitCycles = 200;             // 1.25 us at 160 MHz -> ~350 kHz bus
static inline void bitDelay() {
  const uint32_t t0 = esp_cpu_get_cycle_count();
  while ((esp_cpu_get_cycle_count() - t0) < bitCycles) { }
}

static void rI2cStart() {
  sdaHi(); sclHi(); bitDelay();
  sdaLo(); bitDelay();
  sclLo();
}
static void rI2cStop() {
  sdaLo(); bitDelay();
  sclHi(); bitDelay();
  sdaHi(); bitDelay();
}
static void rI2cWrite(uint8_t b) {
  for (int i = 0; i < 8; i++) {
    if (b & 0x80) sdaHi(); else sdaLo();
    b <<= 1;
    bitDelay();
    sclHi(); bitDelay();
    sclLo();
  }
  sdaHi();                                  // release SDA for the ACK slot
  bitDelay();
  sclHi(); bitDelay();
  (void)sdaRead();                          // ACK is ignored (like u8g2's SW bus)
  sclLo();
}

static uint8_t rEyeByteCb(u8x8_t *u8x8, uint8_t msg, uint8_t arg_int, void *arg_ptr) {
  switch (msg) {
    case U8X8_MSG_BYTE_INIT:
      rI2cInit();
      break;
    case U8X8_MSG_BYTE_START_TRANSFER:
      rI2cStart();
      rI2cWrite(u8x8_GetI2CAddress(u8x8));  // 0x78 = 0x3C << 1
      break;
    case U8X8_MSG_BYTE_SEND: {
      const uint8_t *p = (const uint8_t *)arg_ptr;
      while (arg_int--) rI2cWrite(*p++);
      break;
    }
    case U8X8_MSG_BYTE_END_TRANSFER:
      rI2cStop();
      break;
    default:
      return 0;
  }
  return 1;
}

static uint8_t rEyeGpioCb(u8x8_t *u8x8, uint8_t msg, uint8_t arg_int, void *arg_ptr) {
  switch (msg) {
    case U8X8_MSG_GPIO_AND_DELAY_INIT:
      rI2cInit();
      break;
    case U8X8_MSG_DELAY_MILLI:
      delay(arg_int);
      break;
    case U8X8_MSG_DELAY_10MICRO:
    case U8X8_MSG_DELAY_100NANO:
    case U8X8_MSG_DELAY_NANO:
      break;                                // bit timing lives in the transport
    default:
      return 0;
  }
  return 1;
}

static void composeEye(U8G2 &d, int h, int w, int cy, int glint, int lid, int look, int style) {
  d.clearBuffer();
  const int x0 = 32 - w / 2 + look, y0 = cy - h / 2;
  if (h <= 6) { d.drawBox(x0, cy - 2, w, 4); return; }      // closed lid
  int r = h / 2;
  const int rmax = w / 2;
  if (r > rmax) r = rmax;   // MUST be <= w/2: u8g2's DrawRBox does unsigned
                            // math on w-2r, so a bigger r turns the eye into a "C"
  d.drawRBox(x0, y0, w, h, r);
  if (style == 1) {                                         // happy crescent: top arc
    const int rc = (w * 2) / 3;                             // scoop radius (36 -> 24)
    const int a  = (h * 2) / 7;                             // arc thickness (28 -> 8)
    d.setDrawColor(0);
    d.drawDisc(x0 + w / 2, y0 + a + rc, rc);
    d.setDrawColor(1);
  }
  if (lid > 0) {                                            // upper lid
    d.setDrawColor(0);
    d.drawBox(x0 - 1, y0 - 1, w + 2, lid + 1);
    d.setDrawColor(1);
  }
  if (glint > 0) {                                          // catchlight
    d.setDrawColor(0);
    d.drawBox(x0 + w / 4, y0 + r / 2 + 2, glint, glint);
    d.setDrawColor(1);
  }
  if (style == 4) {                                         // sleepy: a little Z
    d.drawLine(46, 16, 58, 16);
    d.drawLine(58, 16, 46, 28);
    d.drawLine(46, 28, 58, 28);
  }
}

// --------------------------------------------------------------------- audio
I2SClass i2s;
const int SR = 24000;

struct Tone { float hz; uint16_t ms; uint16_t amp; };   // hz 0 = silence
QueueHandle_t toneQ = nullptr;
static bool soundOn = false;               // silent by default; 's' toggles

// --- streamed PCM from USB serial (protocol shared with pipeline/transport)
static const size_t PCM_RING = 32768;      // 32 KB = ~0.68 s @ 24 kHz mono
static uint8_t  pcmRing[PCM_RING];
static uint32_t pcmHead = 0, pcmTail = 0;  // free-running byte counters
static volatile uint32_t pcmPlayed = 0;    // bytes handed to I2S
static volatile uint32_t pcmDropped = 0;   // frames lost because the ring was full
static portMUX_TYPE pcmMux = portMUX_INITIALIZER_UNLOCKED;

static size_t pcmAvailable() {
  portENTER_CRITICAL(&pcmMux);
  const size_t n = pcmHead - pcmTail;
  portEXIT_CRITICAL(&pcmMux);
  return n;
}

static bool pcmPush(const uint8_t *d, size_t n) {
  bool ok = false;
  portENTER_CRITICAL(&pcmMux);
  if (PCM_RING - (pcmHead - pcmTail) >= n) {
    const size_t head = pcmHead & (PCM_RING - 1);
    const size_t first = (n < PCM_RING - head) ? n : (PCM_RING - head);
    memcpy(pcmRing + head, d, first);
    if (n > first) memcpy(pcmRing, d + first, n - first);
    pcmHead += n;
    ok = true;
  }
  portEXIT_CRITICAL(&pcmMux);
  if (!ok) pcmDropped++;
  return ok;
}

static size_t pcmPop(uint8_t *d, size_t n) {
  portENTER_CRITICAL(&pcmMux);
  const size_t avail = pcmHead - pcmTail;
  if (n > avail) n = avail;
  const size_t tail = pcmTail & (PCM_RING - 1);
  const size_t first = (n < PCM_RING - tail) ? n : (PCM_RING - tail);
  memcpy(d, pcmRing + tail, first);
  if (n > first) memcpy(d + first, pcmRing, n - first);
  pcmTail += n;
  portEXIT_CRITICAL(&pcmMux);
  return n;
}

static void pcmFlush() {
  portENTER_CRITICAL(&pcmMux);
  pcmTail = pcmHead;
  portEXIT_CRITICAL(&pcmMux);
}

static void queueTone(float hz, uint16_t ms, uint16_t amp) {
  Tone t = {hz, ms, amp};
  xQueueSend(toneQ, &t, 0);
}

// One note: sine with a 6 ms attack and 14 ms release so there is no click.
// (Scalar args, not a struct ref: the .ino preprocessor inserts prototypes
// above the struct, so a `const Tone &` prototype would not compile.)
static void playTone(float hz, uint16_t ms, uint16_t amp) {
  int16_t buf[480];                               // 20 ms @ 24 kHz
  if (hz <= 0 || amp == 0) {                      // gap
    memset(buf, 0, sizeof(buf));
    for (int done = 0; done < SR * ms / 1000; done += 480)
      i2s.write((uint8_t *)buf, sizeof(buf));
    return;
  }
  const int n = SR * ms / 1000;
  const int atk = SR * 6 / 1000, rel = SR * 14 / 1000;
  const float step = 2.0f * PI * hz / SR;
  float ph = 0;
  for (int done = 0; done < n; ) {
    int chunk = n - done; if (chunk > 480) chunk = 480;
    for (int i = 0; i < chunk; i++) {
      const int k = done + i;
      float env = 1.0f;
      if (k < atk)           env = (float)k / atk;
      else if (k >= n - rel) env = (float)(n - k) / rel;
      buf[i] = (int16_t)(amp * env * sinf(ph));
      ph += step;
      if (ph >= 2.0f * PI) ph -= 2.0f * PI;
    }
    i2s.write((uint8_t *)buf, chunk * 2);
    done += chunk;
    if (!soundOn) return;                     // 's' off mid-note: stop within one 20 ms chunk
  }
}

static void audioTask(void *) {
  static int16_t silence[480] = {0};
  static uint8_t pcm[960];                          // 480 samples = 20 ms @ 24 kHz
  for (;;) {
    if (pcmAvailable() >= sizeof(pcm)) {            // streamed speech wins
      pcmPop(pcm, sizeof(pcm));
      i2s.write(pcm, sizeof(pcm));
      pcmPlayed += sizeof(pcm);
      continue;
    }
    Tone t;
    if (xQueueReceive(toneQ, &t, 0) == pdTRUE) playTone(t.hz, t.ms, t.amp);
    else i2s.write((uint8_t *)silence, sizeof(silence));   // keeps amp + DMA alive
  }
}

static void chime() {                       // boot / 'p': C5 E5 G5 C6
  queueTone(523.25f, 120, 13000);
  queueTone(659.25f, 120, 13000);
  queueTone(783.99f, 120, 13000);
  queueTone(1046.50f, 240, 12000);
}

static void ping() {                        // idle sonar
  queueTone(1318.51f,  90, 9000);
  queueTone(0,         40, 0);
  queueTone(1975.53f, 150, 8000);
}

// ---------------------------------------------------------------------- eyes
// One eye per portrait panel. States follow the approved simulator
// (firmware/eyes_portable.js): targets in px, eased with 1-exp(-dt*ease).
// Types (EyeState, EyeTarget) live in eye_state.h.

static EyeState eyeState = ST_LISTENING;  // boots into listening; 'i' = idle
static float eyeW = 24.0f, eyeH = 60.0f, eyeCy = 64.0f, eyeLook = 0.0f;   // eased
static uint32_t lastFrameMs = 0;

static uint32_t nextBlink = 0, blinkT0 = 0;
static bool blinking = false;
static bool bootMode = false;             // idle eyes; 'o' = boot animation loop
static const uint32_t BOOT_MS = 900;
static uint32_t bootT0 = 0;

static EyeTarget targetsFor(EyeState s, float t) {
  switch (s) {
    case ST_LISTENING:
      // sim: w 46, h 54 + sin(2t), cy 31, glint 3, ease 12 (idle is 36 x 46)
      return {30.0f, 70.0f + 1.0f * sinf(t * 2.0f), 63.0f, 3, 12.0f, 0.0f, 0.0f, true, 0};
    case ST_THINKING:
      // Pensive, not sleepy: both eyes look up while the right one squints
      // (style 2), and the gaze scans slowly left/right. No lid — the old
      // half-lid made thinking look identical to sad.
      return {24.0f, 40.0f, 55.0f + 2.0f * sinf(t * 0.5f), 0, 7.0f,
              0.0f, 5.0f * sinf(t * 1.2f), false, 2};
    case ST_HAPPY:
      // sim: crescent 46 x 40 (wider + shorter than idle), cy 32 + sin(3t), no blink.
      // Portrait port: the eye flattens into a wide shallow arc (scoop in composeEye).
      return {36.0f, 28.0f, 64.0f + 1.0f * sinf(t * 3.0f), 0, 10.0f, 0.0f, 0.0f, false, 1};
    case ST_SAD:
      // Low, heavy-lidded droop with a slow sigh. Deliberately smaller, lower
      // and more lidded than thinking so the two never read the same.
      return {24.0f, 44.0f, 69.0f + 1.5f * sinf(t * 0.6f), 0, 5.0f,
              0.42f, 0.0f, false, 0};
    case ST_SPEAKING: {
      // sim: fake VU v, w 44+4v, h 50-8v, cy 32-2v, glint 2, ease 25, no blink.
      // Portrait port: squash SYMMETRIC around the centre (cy fixed) so the eye
      // compresses from both top and bottom — with the sim's cy drift it only
      // moved at its bottom edge and read as bouncing, not talking.
      const float v = powf(fmaxf(0, sinf(t * 7.3f) * 0.5f + 0.5f), 1.5f) * 0.7f
                    + fmaxf(0, sinf(t * 2.9f + 1.0f)) * 0.3f;
      return {28.0f + 5.0f * v, 64.0f - 14.0f * v, 64.0f, 2, 25.0f, 0.0f, 0.0f, false, 0};
    }
    case ST_INTERRUPTED:
      // sim: 52 x 59 alert eye (wide, brighter catchlight), quick ease
      return {40.0f, 64.0f, 63.0f, 4, 16.0f, 0.0f, 0.0f, false, 0};
    case ST_STANDBY:
      // system standby: thin resting line; h <= 6 renders as a flat bar
      return {30.0f, 6.0f, 64.0f, 0, 5.0f, 0.0f, 0.0f, false, 0};
    case ST_CURIOUS:
      // wide-eyed head tilt: the render loop offsets the two eyes vertically
      // in opposition, so the face rocks side to side like a puzzled pup.
      return {28.0f, 56.0f, 62.0f, 3, 6.0f, 0.0f, 4.0f, false, 3};
    case ST_SURPRISED:
      // startle: tall O eyes, big catchlight, tiny quiver (not the wide alert
      // used for interruptions — that one is short and horizontal).
      return {30.0f, 76.0f + 1.5f * sinf(t * 9.0f), 62.0f, 6, 30.0f,
              0.0f, 0.0f, false, 0};
    case ST_SLEEPY:
      // dozing: heavy lids that breathe slowly, plus a little Z (style 4).
      return {28.0f, 22.0f + 4.0f * sinf(t * 0.7f), 72.0f, 0, 3.0f,
              0.55f, 0.0f, false, 4};
    default:                                // sim idle 36 x 46 -> our 24 x 60
      return {24.0f, 60.0f + 1.0f * sinf(t * 1.5f), 64.0f, 0, 10.0f, 0.0f, 0.0f, true, 0};
  }
}

static float smoothstep(float k) {
  if (k <= 0) return 0; if (k >= 1) return 1;
  return k * k * (3 - 2 * k);
}

static float closedAmount(uint32_t now) {
  if (!blinking) return 0;
  const uint32_t t = now - blinkT0;
  if (t < 110) return smoothstep(t / 110.0f);                 // close
  if (t < 165) return 1.0f;                                   // hold shut
  if (t < 315) return 1.0f - smoothstep((t - 165) / 150.0f);  // open
  return 0;
}

static void startBlink(uint32_t now) {
  blinking = true;
  blinkT0 = now;
}

static void updateBlink(uint32_t now) {
  if (!blinking && (int32_t)(now - nextBlink) >= 0) startBlink(now);
  if (blinking && now - blinkT0 > 315) {
    blinking = false;
    nextBlink = now + random(2200, 4600);
    if (random(0, 100) < 12) nextBlink = now + 220;           // occasional double blink
  }
}

// --------------------------------------------------------------- serial + run
static uint32_t nextPing = 0;
static uint32_t statT0 = 0, lSum = 0, rSum = 0;
static uint32_t frames = 0;

// --- framed PCM parser (A5 A5 len_lo len_hi crc8 payload)
static uint8_t  pktState = 0;     // 0 sync1, 1 sync2, 2 len lo, 3 len hi, 4 crc, 5 payload
static uint16_t pktLen = 0, pktFill = 0;
static uint8_t  pktCrc = 0;
static uint8_t  pktBuf[1024];
static uint32_t pktLastMs = 0;

static uint8_t crc8(const uint8_t *d, size_t n) {
  uint8_t c = 0;
  for (size_t i = 0; i < n; i++) {
    c ^= d[i];
    for (uint8_t b = 0; b < 8; b++)
      c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x07) : (uint8_t)(c << 1);
  }
  return c;
}

static void help() {
  Serial.println("[bench11] o=boot i=idle l=listen t=think h=happy d=sad v=speak !=alert z=standby c=curious u=surprised y=sleepy b=blink s=sound p=chime ?=help");
}

static const char *stateName() {
  if (bootMode) return "boot";
  switch (eyeState) {
    case ST_LISTENING: return "listening";
    case ST_THINKING:  return "thinking";
    case ST_HAPPY:     return "happy";
    case ST_SAD:       return "sad";
    case ST_SPEAKING:  return "speaking";
    case ST_INTERRUPTED: return "interrupted";
    case ST_STANDBY:   return "standby";
    case ST_CURIOUS:   return "curious";
    case ST_SURPRISED: return "surprised";
    case ST_SLEEPY:    return "sleepy";
    default:           return "idle";
  }
}

static void handleCommand(uint8_t c, uint32_t now) {
  if (c == 'b') { startBlink(now); Serial.println("[eyes] blink"); }
  else if (c == 'o') { bootMode = true; bootT0 = now; blinking = false; Serial.println("[eyes] boot animation (loop)"); }
  else if (c == 'i') { bootMode = false; eyeState = ST_IDLE; nextBlink = now + 2200; Serial.println("[eyes] idle"); }
  else if (c == 'l') { bootMode = false; eyeState = ST_LISTENING; nextBlink = now + 2200; Serial.println("[eyes] listening"); }
  else if (c == 't') { bootMode = false; eyeState = ST_THINKING; blinking = false; Serial.println("[eyes] thinking"); }
  else if (c == 'h') { bootMode = false; eyeState = ST_HAPPY; blinking = false; Serial.println("[eyes] happy"); }
  else if (c == 'd') { bootMode = false; eyeState = ST_SAD; blinking = false; Serial.println("[eyes] sad"); }
  else if (c == 'v') { bootMode = false; eyeState = ST_SPEAKING; blinking = false; Serial.println("[eyes] speaking"); }
  else if (c == '!') { bootMode = false; eyeState = ST_INTERRUPTED; blinking = false; Serial.println("[eyes] interrupted"); }
  else if (c == 'z') { bootMode = false; eyeState = ST_STANDBY; blinking = false; Serial.println("[eyes] standby"); }
  else if (c == 'c') { bootMode = false; eyeState = ST_CURIOUS; blinking = false; Serial.println("[eyes] curious"); }
  else if (c == 'u') { bootMode = false; eyeState = ST_SURPRISED; blinking = false; Serial.println("[eyes] surprised"); }
  else if (c == 'y') { bootMode = false; eyeState = ST_SLEEPY; blinking = false; Serial.println("[eyes] sleepy"); }
  else if (c == 'x') { pcmFlush(); xQueueReset(toneQ); Serial.println("[snd] flushed"); }
  else if (c == 'p') {
    if (soundOn) { chime(); Serial.println("[snd] chime queued"); }
    else Serial.println("[snd] off - press 's' to enable");
  }
  else if (c == 's') {
    soundOn = !soundOn;
    if (soundOn) { chime(); Serial.println("[snd] on"); }
    else { xQueueReset(toneQ); Serial.println("[snd] off"); }
  }
  else if (c == '?') help();
}

void setup() {
  Serial.setRxBufferSize(16384);             // BEFORE begin(): HWCDC defaults to 256 B
  Serial.begin(115200);
  delay(150);
  const uint32_t mhz = getCpuFrequencyMhz();
  bitCycles = (mhz * 5) / 4;                 // 1.25 us in CPU cycles
  Serial.printf("\nAlphecca bench 11 — eyes + sound   (%u MHz, bit delay %u cycles)\n",
                (unsigned)mhz, (unsigned)bitCycles);
  Serial.printf("[bench11] %s eyes, sound OFF (press 's' to enable)\n", stateName());
  help();

  leftEye.setBusClock(400000);                 // hardware I2C, left panel
  leftEye.begin();

  u8g2_Setup_ssd1306_i2c_128x64_noname_f(rightEye.getU8g2(), U8G2_R1,
                                         rEyeByteCb, rEyeGpioCb);
  rightEye.setBusClock(400000);                // not used by the bit-bang, kept for parity
  rightEye.begin();

  leftEye.setContrast(255);
  rightEye.setContrast(255);

  i2s.setPins(1, 10, 0, -1, -1);               // bclk, ws, dout (amp pins)
  i2s.begin(I2S_MODE_STD, 24000, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);

  toneQ = xQueueCreate(8, sizeof(Tone));
  xTaskCreate(audioTask, "audio", 6144, nullptr, 3, nullptr);

  bootT0 = millis();
  nextBlink = bootT0 + 2600;
  nextPing = bootT0 + 7000;
  statT0 = bootT0;
  if (soundOn) chime();                     // silent until 's' turns sound on
}

void loop() {
  const uint32_t now = millis();

  if (pktState != 0 && now - pktLastMs > 250) pktState = 0;   // stalled frame -> resync
  while (Serial.available() > 0) {
    const uint8_t b = (uint8_t)Serial.read();
    pktLastMs = now;
    switch (pktState) {
      case 0:
        if (b == 0xA5) pktState = 1;               // start of PCM frame
        else if (b >= 0x20 && b <= 0x7E) handleCommand(b, now);
        break;
      case 1:
        pktState = (b == 0xA5) ? 2 : 0;
        break;
      case 2:
        pktLen = b; pktState = 3;
        break;
      case 3:
        pktLen |= (uint16_t)b << 8;
        if (pktLen == 0 || pktLen > sizeof(pktBuf)) {
          pktState = 0;
        } else {
          pktFill = 0;
          pktState = 4;
        }
        break;
      case 4:
        pktCrc = b; pktState = 5;
        break;
      case 5:
        pktBuf[pktFill++] = b;
        if (pktFill >= pktLen) {
          if (crc8(pktBuf, pktLen) == pktCrc) pcmPush(pktBuf, pktLen);
          pktState = 0;
        }
        break;
    }
  }

  if (soundOn && (int32_t)(now - nextPing) >= 0) { ping(); nextPing = now + 9000; }

  float dt = (now - lastFrameMs) / 1000.0f;
  lastFrameMs = now;
  if (dt <= 0.0f || dt > 0.1f) dt = 0.033f;

  int h = 60, w = 24, cy = 64, glint = 0, lid = 0, look = 0, style = 0;
  if (bootMode) {
    // Boot: a dot opens into the full eye (sim: w 6->46, h 2.5->52.5 over 0.9 s),
    // then holds full size. Loops for now so it can be watched.
    uint32_t el = now - bootT0;
    if (el > BOOT_MS + 1100) { bootT0 = now; el = 0; }
    const float e = smoothstep(fminf(1.0f, (float)el / BOOT_MS));
    w = (int)lroundf(6.0f + 18.0f * e);
    h = (int)lroundf(4.0f + 56.0f * e);
  } else {
    const EyeTarget tg = targetsFor(eyeState, now * 0.001f);
    if (tg.blink) updateBlink(now); else blinking = false;
    const float k = 1.0f - expf(-dt * tg.ease);
    eyeW += (tg.w - eyeW) * k;
    eyeH += (tg.h - eyeH) * k;
    eyeCy += (tg.cy - eyeCy) * k;
    eyeLook += (tg.look - eyeLook) * k;
    const float closed = closedAmount(now);
    w = (int)lroundf(eyeW);
    h = (int)lroundf(eyeH - (eyeH - 5.0f) * closed);
    cy = (int)lroundf(eyeCy);
    look = (int)lroundf(eyeLook);
    glint = (closed < 0.5f) ? tg.glint : 0;
    lid = (int)lroundf(tg.lid * h);
    style = tg.style;
  }

  // Thinking (style 2): the right eye squints and sits a touch lower, so the
  // pair reads as a pensive "hmm" instead of a symmetric droop.
  // Curious (style 3): the eyes tilt in opposition, so the face rocks.
  int hL = h, wL = w, cyL = cy;
  int hR = h, wR = w, cyR = cy;
  if (style == 2) {
    hR = (h * 7) / 10; if (hR < 12) hR = 12;
    wR = w - 2;        if (wR < 12) wR = 12;
    cyR = cy + 3;
  } else if (style == 3) {
    const int tilt = (int)lroundf(5.0f * sinf(now * 0.0009f));
    cyL -= tilt;
    cyR += tilt;
  }
  composeEye(leftEye, hL, wL, cyL, glint, lid, look, style);
  composeEye(rightEye, hR, wR, cyR, glint, lid, look, style);

  const uint32_t t0 = micros();
  leftEye.sendBuffer();
  const uint32_t t1 = micros();
  rightEye.sendBuffer();
  const uint32_t t2 = micros();

  lSum += t1 - t0;
  rSum += t2 - t1;
  frames++;
  if (now - statT0 >= 3000) {
    Serial.printf("[eyes] %.1f fps   send L %.1f ms   R %.1f ms   h=%d %s%s   pcm=%u B  played=%lu  drop=%lu\n",
                  frames * 1000.0 / (now - statT0), lSum / frames / 1000.0,
                  rSum / frames / 1000.0, h, stateName(), blinking ? "  (blink)" : "",
                  (unsigned)pcmAvailable(), (unsigned long)pcmPlayed,
                  (unsigned long)pcmDropped);
    statT0 = now; lSum = rSum = frames = 0;
  }
}
