/* =============================================================================
 * Alphecca eyes — C++ port of firmware/eyes_portable.js (v1, approved sim)
 * =============================================================================
 * 1:1 port of the browser-simulated eye logic onto U8g2 primitives.
 * JS call                -> U8g2 call
 *   px / fb              -> U8g2 1-bpp frame buffer (this IS the same buffer)
 *   drawBox              -> drawBox(x, y, w, h)
 *   clearBox             -> setDrawColor(0) + drawBox + setDrawColor(1)
 *   drawDisc             -> drawDisc(cx, cy, r)      (erase = draw color 0)
 *   drawLine             -> drawLine(x0, y0, x1, y1)
 *   fb.fill(0)           -> clearBuffer()
 *
 * Usage (Glyph C3 / Arduino-ESP32, SSD1306 128x64 I2C @400kHz):
 *   U8G2_SSD1306_128X64_NONAME_F_HW_I2C u8g2(U8G2_R0, U8X8_PIN_NONE, SDA, SCL);
 *   alphecca::Eyes eyes;
 *   eyes.begin(&u8g2);
 *   eyes.setState(alphecca::EyeState::Idle);
 *   // loop, every ~33 ms (30 fps; I2C @400kHz ceiling is ~26 ms/frame):
 *   eyes.tick(0.033f);
 *   u8g2.sendBuffer();
 *
 * Geometry (CAD v2.1 + real panel): eye anchors (32,32)/(96,32); holes cover
 * cols 5..58 / 70..123, rows 1..63; hard clamp 52 x 59 px.
 * =============================================================================
 */
#pragma once
#include <U8g2lib.h>
#include <math.h>
#include <stdlib.h>

namespace alphecca {

enum class EyeState : uint8_t {
  Boot, Idle, Listening, Thinking, Speaking,
  Interrupted, Happy, Sad, Working, Standby, LinkLost
};

class Eyes {
 public:
  static constexpr int L_CX = 32, R_CX = 96, CY = 32, MAX_W = 52, MAX_H = 59;

  void begin(U8G2* d) {
    _d = d;
    _st = EyeState::Boot;
    _t = 0;
    _eye = {6, 2.5f, (float)CY, 0, 0, 0, 0, 0, false, 0};
    _blinkT = 2.5f; _blinkPhase = -1.0f; _saccT = 1.0f; _saccX = 0; _vu = 0;
    srand((unsigned)micros());
  }

  void setState(EyeState s) { _st = s; _t = 0; _blinkPhase = -1.0f; _blinkT = 2.5f; }
  void setVU(float v)       { _vu = v < 0 ? 0 : (v > 1 ? 1 : v); }  // real audio envelope
  EyeState state() const    { return _st; }

  // Call every ~33 ms; redraws the whole display buffer. Caller sends it.
  void tick(float dt) {
    if (dt <= 0 || dt > 0.2f) dt = 0.033f;
    _t += dt;
    const Targets tg = targetsFor(_st, _t);

    if (tg.blinkOn) {
      _blinkT -= dt;
      if (_blinkT <= 0 && _blinkPhase < 0) _blinkPhase = 0;
    }
    float blink = 0;
    if (_blinkPhase >= 0) {
      _blinkPhase += dt / 0.13f;
      blink = _blinkPhase < 0.5f ? _blinkPhase * 2 : fmaxf(0, 2 - _blinkPhase * 2);
      if (_blinkPhase >= 1) {
        _blinkPhase = -1;
        _blinkT = 2.5f + (rand() % 3000) / 1000.0f;
        if (rand() % 20 == 0) _blinkPhase = 0;  // occasional double blink
      }
    }
    if (_st == EyeState::Idle) {
      _saccT -= dt;
      if (_saccT <= 0) { _saccX = (int)(rand() % 7) - 3; _saccT = 1.0f + (rand() % 2500) / 1000.0f; }
    } else {
      _saccX = 0;
    }

    const float k = 1 - expf(-dt * tg.easeRate);
    _eye.w += (tg.w - _eye.w) * k;
    _eye.h += (tg.h - _eye.h) * k;
    _eye.cy += (tg.cy - _eye.cy) * k;
    _eye.look += (tg.lookX + (float)_saccX - _eye.look) * k;
    _eye.lid = tg.lid;
    _eye.glint = tg.glint;
    _eye.style = tg.style;
    _eye.orbit = tg.orbit;
    _eye.hasOrbit = tg.hasOrbit;
    _eye.blink = blink;

    _eye.w = fminf((float)MAX_W, fmaxf(6, _eye.w));
    _eye.h = fminf((float)MAX_H, fmaxf(2.5f, _eye.h));

    _d->clearBuffer();  // JS: fb.fill(0)
    drawEyeAt(L_CX + (int)lroundf(_eye.look), _eye);
    drawEyeAt(R_CX + (int)lroundf(_eye.look), _eye);
  }

 private:
  struct Targets {
    float w, h, cy;
    float lookX = 0, lid = 0, glint = 0, easeRate = 10;
    bool blinkOn = false;
    uint8_t style = 0;  // 0 normal | 1 crescent | 2 line | 3 x
    float orbit = 0; bool hasOrbit = false;
  };
  struct EyeParams {
    float w, h, cy, look, lid, glint, blink, orbit;
    bool hasOrbit; uint8_t style;
  };

  static float easeK(float k) { return k * k * (3 - 2 * k); }  // smoothstep

  Targets targetsFor(EyeState s, float t) const {
    Targets g;
    switch (s) {
      case EyeState::Boot: {
        const float e = easeK(fminf(1, t / 0.9f));
        g = {6 + 40 * e, 2.5f + 50 * e, (float)CY, 0, 0, 0, 20, false, 0};
        break;
      }
      case EyeState::Idle:
        g = {36, 46, (float)CY, 0, 0, 2, 10, true, 0};
        break;
      case EyeState::Listening:
        g = {46, 54 + sinf(t * 2), 31, 0, 0, 3, 12, true, 0};
        break;
      case EyeState::Thinking:
        g = {40, 40, 27, -4 + sinf(t * 1.3f) * 2, 0.55f, 0, 10, false, 0};
        break;
      case EyeState::Speaking: {
        const float v = powf(fmaxf(0, sinf(t * 7.3f) * 0.5f + 0.5f), 1.5f) * 0.7f
                      + fmaxf(0, sinf(t * 2.9f + 1)) * 0.3f;  // simulated; use setVU() live
        const float vu = _vu > 0 ? _vu : v;
        g = {44 + vu * 4, 50 - vu * 8, 32 - vu * 2, 0, 0, 2, 25, false, 0};
        break;
      }
      case EyeState::Interrupted:
        g = {(float)MAX_W, (float)MAX_H, 30, 0, 0, 3, 30, false, 0};
        break;
      case EyeState::Happy:
        g = {46, 40, 32 + sinf(t * 3), 0, 0, 0, 10, false, 1};
        break;
      case EyeState::Sad:
        g = {40, 44, 34, 0, 0.5f, 0, 8, false, 0};
        break;
      case EyeState::Working:
        g = {42, 48, (float)CY, 0, 0, 2, 10, false, 0, t * (float)M_PI * 2 / 0.9f, true};
        break;
      case EyeState::Standby:
        g = {40, 3, (float)CY, 0, 0, 0, 6, false, 2};
        break;
      case EyeState::LinkLost:
        g = {26, 22, (float)CY, 0, 0, 0, 14, false, 3};
        break;
    }
    return g;
  }

  static uint8_t u8c(float v) {  // safe float->pixel coord (U8g2 coords are uint8_t)
    if (v < 0) return 0;
    if (v > 254) return 254;
    return (uint8_t)(v + 0.5f);
  }

  void capsule(float cx, float cy, float w, float h) {
    if (h <= w) {
      const float hh = fmaxf(1, h / 2), off = fmaxf(0, (w - h) / 2);
      _d->drawDisc(u8c(cx - off), u8c(cy), u8c(hh));
      _d->drawDisc(u8c(cx + off), u8c(cy), u8c(hh));
      _d->drawBox(u8c(cx - off), u8c(cy - hh), u8c(off * 2 + 1), u8c(hh * 2 + 1));
    } else {
      const float r = w / 2, top = cy - (h - w) / 2, bot = cy + (h - w) / 2;
      _d->drawDisc(u8c(cx), u8c(top), u8c(r));
      _d->drawDisc(u8c(cx), u8c(bot), u8c(r));
      _d->drawBox(u8c(cx - r), u8c(top), u8c(w), u8c(bot - top));
    }
  }

  void erase(float x, float y, float w, float h) {
    _d->setDrawColor(0);
    _d->drawBox(u8c(x), u8c(y), u8c(w), u8c(h));
    _d->setDrawColor(1);
  }

  void drawEyeAt(int cx, const EyeParams& p) {
    const float w = p.w, h = p.h, cy = p.cy;
    switch (p.style) {
      case 3: {  // x
        const int hw = (int)fmaxf(8, w / 2), hh = (int)fmaxf(7, h / 2);
        _d->drawLine(cx - hw, (int)cy - hh, cx + hw, (int)cy + hh);
        _d->drawLine(cx - hw, (int)cy + hh, cx + hw, (int)cy - hh);
        return;
      }
      case 2:  // line
        _d->drawBox(u8c(cx - w / 2), u8c(cy - 1), u8c(w), 2);
        return;
      default: break;
    }
    const float blink = p.blink;
    const float eh = fmaxf(2.5f, h * (1 - blink));
    const float ew = fmaxf(6, w);
    if (p.style == 1) {  // crescent (happy ∩)
      capsule(cx, cy, ew, eh);
      _d->setDrawColor(0);
      _d->drawDisc(u8c(cx), u8c(cy + eh * 0.42f), u8c(ew * 0.62f + 1));
      _d->setDrawColor(1);
      return;
    }
    capsule(cx, cy, ew, eh);
    if (p.lid > 0) erase(cx - ew / 2 - 2, cy - eh / 2 - 2, ew + 4, eh * p.lid + 2);
    if (p.glint > 0 && blink < 0.5f) erase(cx - ew / 2 + 3, cy - eh / 2 + 3, p.glint, p.glint);
    if (p.hasOrbit) {
      const float r = ew * 0.28f;
      const float ox = cx + cosf(p.orbit) * r, oy = cy + sinf(p.orbit) * r * 0.8f;
      erase(ox - 1, oy - 1, 3, 3);
    }
  }

  U8G2* _d = nullptr;
  EyeState _st = EyeState::Boot;
  float _t = 0, _blinkT = 2.5f, _blinkPhase = -1, _saccT = 1, _vu = 0;
  int _saccX = 0;
  EyeParams _eye = {6, 2.5f, (float)CY, 0, 0, 0, 0, 0, false, 0};
};

}  // namespace alphecca
