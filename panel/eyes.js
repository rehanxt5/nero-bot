/* BotEyes — a 1:1 port of the bench-11 eye renderer
   (firmware/bench/11_eyes_sound/11_eyes_sound.ino), so the control panel shows
   the bot's exact animation: same targets, same easing, same blink and boot
   timing, same shapes — down to the pixel, because the U8g2 2.36 primitives the
   firmware draws with are ported too (u8g2_box.c, u8g2_circle.c, u8g2_line.c,
   u8g2_hvline.c).

   Keep in step with the .ino: targetsFor, the easing loop, updateBlink,
   closedAmount, composeEye. panel/test_eyes_parity.py checks this file against
   the firmware source compiled for the laptop.

   The firmware computes in 32-bit floats; `f` (Math.fround) makes each step
   here round the same way, so eased sizes land on the same pixel.
*/
(function (root) {
  'use strict';

  const W = 64, H = 128;                 // one portrait panel (U8G2_R1 of a 128x64)
  const f = Math.fround;
  const add = (a, b) => f(a + b);
  const sub = (a, b) => f(a - b);
  const mul = (a, b) => f(a * b);
  const div = (a, b) => f(a / b);
  const sinf = (x) => f(Math.sin(x));
  const expf = (x) => f(Math.exp(x));
  const powf = (x, y) => f(Math.pow(x, y));
  const lroundf = (x) => Math.trunc(x + (x < 0 ? -0.5 : 0.5));   // half away from zero

  // eye state -> firmware command char (bench 11 handleCommand)
  const CMD = { idle: 'i', boot: 'o', listening: 'l', thinking: 't', happy: 'h',
                sad: 'd', speaking: 'v', interrupted: '!', standby: 'z',
                curious: 'c', surprised: 'u', sleepy: 'y' };
  const STATES = Object.keys(CMD);

  // ------------------------------------------------------------ U8g2 primitives
  // Off-canvas coordinates are dropped, which is what the library's clipping
  // comes to for the small, near-canvas values an eye is drawn with.
  function px(g, x, y) {
    if (x >= 0 && x < W && y >= 0 && y < H) g.buf[y * W + x] = g.color;
  }
  function hline(g, x, y, len) {
    if (len === 0 || y < 0 || y >= H) return;
    for (let a = Math.max(0, x), b = Math.min(W, x + len); a < b; a++) g.buf[y * W + a] = g.color;
  }
  function vline(g, x, y, len) {
    if (len === 0 || x < 0 || x >= W) return;
    for (let a = Math.max(0, y), b = Math.min(H, y + len); a < b; a++) g.buf[a * W + x] = g.color;
  }
  function box(g, x, y, w, h) {
    for (let i = 0; i < h; i++) hline(g, x, y + i, w);
  }

  const UPPER_RIGHT = 1, UPPER_LEFT = 2, LOWER_RIGHT = 4, LOWER_LEFT = 8;

  // u8g2_draw_disc_section: one step of the midpoint circle, filled as spans
  function discSection(g, x, y, x0, y0, option) {
    if (option & UPPER_RIGHT) { vline(g, x0 + x, y0 - y, y + 1); vline(g, x0 + y, y0 - x, x + 1); }
    if (option & UPPER_LEFT)  { vline(g, x0 - x, y0 - y, y + 1); vline(g, x0 - y, y0 - x, x + 1); }
    if (option & LOWER_RIGHT) { vline(g, x0 + x, y0, y + 1);     vline(g, x0 + y, y0, x + 1); }
    if (option & LOWER_LEFT)  { vline(g, x0 - x, y0, y + 1);     vline(g, x0 - y, y0, x + 1); }
  }

  function disc(g, x0, y0, rad, option) {
    let err = 1 - rad, ddFx = 1, ddFy = -2 * rad;
    let x = 0, y = rad;
    discSection(g, x, y, x0, y0, option);
    while (x < y) {
      if (err >= 0) { y--; ddFy += 2; err += ddFy; }
      x++; ddFx += 2; err += ddFx;
      discSection(g, x, y, x0, y0, option);
    }
  }

  // u8g2_DrawRBox: four quarter discs at the corners, boxes between them
  function rbox(g, x, y, w, h, r) {
    let xl = x + r, yu = y + r;
    const xr = x + w - r - 1, yl = y + h - r - 1;
    disc(g, xl, yu, r, UPPER_LEFT);
    disc(g, xr, yu, r, UPPER_RIGHT);
    disc(g, xl, yl, r, LOWER_LEFT);
    disc(g, xr, yl, r, LOWER_RIGHT);
    let ww = w - r - r;
    xl++; yu++;
    if (ww >= 3) {
      ww -= 2;
      box(g, xl, y, ww, r + 1);
      box(g, xl, yl, ww, r + 1);
    }
    let hh = h - r - r;
    if (hh >= 3) {
      hh -= 2;
      box(g, x, yu, w, hh);
    }
  }

  // u8g2_DrawLine (Bresenham, as the library writes it)
  function line(g, x1, y1, x2, y2) {
    let dx = x1 > x2 ? x1 - x2 : x2 - x1;
    let dy = y1 > y2 ? y1 - y2 : y2 - y1;
    let swapxy = 0, t;
    if (dy > dx) {
      swapxy = 1;
      t = dx; dx = dy; dy = t;
      t = x1; x1 = y1; y1 = t;
      t = x2; x2 = y2; y2 = t;
    }
    if (x1 > x2) { t = x1; x1 = x2; x2 = t; t = y1; y1 = y2; y2 = t; }
    let err = dx >> 1;
    const ystep = y2 > y1 ? 1 : -1;
    let y = y1;
    if (x2 === 0xffff) x2--;
    for (let x = x1; x <= x2; x++) {
      if (swapxy === 0) px(g, x, y); else px(g, y, x);
      err -= dy;
      if (err < 0) { y += ystep; err += dx; }
    }
  }

  // ------------------------------------------------------------- the eye itself
  // composeEye from the .ino. style: 0 pill, 1 happy crescent, 2 thinking
  // (right eye squints), 3 curious (render loop tilts the eyes), 4 dozing + Z.
  function composeEye(g, h, w, cy, glint, lid, look, style) {
    g.buf.fill(0);
    g.color = 1;
    const x0 = 32 - ((w / 2) | 0) + look, y0 = cy - ((h / 2) | 0);
    if (h <= 6) { box(g, x0, cy - 2, w, 4); return; }        // closed lid
    let r = (h / 2) | 0;
    const rmax = (w / 2) | 0;
    if (r > rmax) r = rmax;   // must be <= w/2 (see the .ino: u8g2's unsigned math)
    rbox(g, x0, y0, w, h, r);
    if (style === 1) {                                        // happy crescent: top arc
      const rc = ((w * 2) / 3) | 0;                           // scoop radius (36 -> 24)
      const a = ((h * 2) / 7) | 0;                            // arc thickness (28 -> 8)
      g.color = 0;
      disc(g, x0 + ((w / 2) | 0), y0 + a + rc, rc, UPPER_RIGHT | UPPER_LEFT | LOWER_RIGHT | LOWER_LEFT);
      g.color = 1;
    }
    if (lid > 0) {                                            // upper lid
      g.color = 0;
      box(g, x0 - 1, y0 - 1, w + 2, lid + 1);
      g.color = 1;
    }
    if (glint > 0) {                                          // catchlight
      g.color = 0;
      box(g, x0 + ((w / 4) | 0), y0 + ((r / 2) | 0) + 2, glint, glint);
      g.color = 1;
    }
    if (style === 4) {                                        // sleepy: a little Z
      line(g, 46, 16, 58, 16);
      line(g, 58, 16, 46, 28);
      line(g, 46, 28, 58, 28);
    }
  }

  function targetsFor(s, t) {
    switch (s) {
      case 'listening':
        return { w: 30, h: add(70, mul(1, sinf(mul(t, 2)))), cy: 63, glint: 3, ease: 12,
                 lid: 0, look: 0, blink: true, style: 0 };
      case 'thinking':
        return { w: 24, h: 40, cy: add(55, mul(2, sinf(mul(t, f(0.5))))), glint: 0, ease: 7,
                 lid: 0, look: mul(5, sinf(mul(t, f(1.2)))), blink: false, style: 2 };
      case 'happy':
        return { w: 36, h: 28, cy: add(64, mul(1, sinf(mul(t, 3)))), glint: 0, ease: 10,
                 lid: 0, look: 0, blink: false, style: 1 };
      case 'sad':
        return { w: 24, h: 44, cy: add(69, mul(f(1.5), sinf(mul(t, f(0.6))))), glint: 0, ease: 5,
                 lid: f(0.42), look: 0, blink: false, style: 0 };
      case 'speaking': {
        const v = add(mul(powf(Math.max(0, add(mul(sinf(mul(t, f(7.3))), f(0.5)), f(0.5))), f(1.5)), f(0.7)),
                      mul(Math.max(0, sinf(add(mul(t, f(2.9)), 1))), f(0.3)));
        return { w: add(28, mul(5, v)), h: sub(64, mul(14, v)), cy: 64, glint: 2, ease: 25,
                 lid: 0, look: 0, blink: false, style: 0 };
      }
      case 'interrupted':
        return { w: 40, h: 64, cy: 63, glint: 4, ease: 16, lid: 0, look: 0, blink: false, style: 0 };
      case 'standby':
        return { w: 30, h: 6, cy: 64, glint: 0, ease: 5, lid: 0, look: 0, blink: false, style: 0 };
      case 'curious':
        return { w: 28, h: 56, cy: 62, glint: 3, ease: 6, lid: 0, look: 4, blink: false, style: 3 };
      case 'surprised':
        return { w: 30, h: add(76, mul(f(1.5), sinf(mul(t, 9)))), cy: 62, glint: 6, ease: 30,
                 lid: 0, look: 0, blink: false, style: 0 };
      case 'sleepy':
        return { w: 28, h: add(22, mul(4, sinf(mul(t, f(0.7))))), cy: 72, glint: 0, ease: 3,
                 lid: f(0.55), look: 0, blink: false, style: 4 };
      default:                                                 // idle
        return { w: 24, h: add(60, mul(1, sinf(mul(t, f(1.5))))), cy: 64, glint: 0, ease: 10,
                 lid: 0, look: 0, blink: true, style: 0 };
    }
  }

  function smoothstep(k) {
    if (k <= 0) return 0;
    if (k >= 1) return 1;
    return mul(mul(k, k), sub(3, mul(2, k)));
  }

  const BOOT_MS = 900;

  // One simulated panel pair. `rand` exists so a test can seed the blink
  // timing; the page leaves it at Math.random like the firmware's random().
  function createSim(opts) {
    const rand = (opts && opts.rand) || ((a, b) => a + Math.floor(Math.random() * (b - a)));
    const left = { buf: new Uint8Array(W * H), color: 1 };
    const right = { buf: new Uint8Array(W * H), color: 1 };

    const sim = {
      left, right,
      state: 'listening',          // firmware boots into listening
      bootMode: false,
      blinking: false,
      // what the last frame drew (also the readout under the eyes)
      frame: { w: 24, h: 60, cy: 64, look: 0, glint: 0, lid: 0, style: 0,
               hL: 60, wL: 24, cyL: 64, hR: 60, wR: 24, cyR: 64 },
      eyeW: 24, eyeH: 60, eyeCy: 64, eyeLook: 0,   // eased, as in the .ino
      lastFrameMs: 0,
      nextBlink: 0, blinkT0: 0,
      bootT0: 0,

      // handleCommand, for the eye states and the 'b' blink action
      setState(name, now) {
        const c = name === 'blink' ? 'b' : CMD[name];
        if (c === undefined) return false;
        if (c === 'b') { this.startBlink(now); return true; }
        if (c === 'o') { this.bootMode = true; this.bootT0 = now; this.blinking = false; }
        else {
          this.bootMode = false;
          this.state = name;
          if (c === 'i' || c === 'l') this.nextBlink = (now + 2200) >>> 0;
          else this.blinking = false;
        }
        return true;
      },

      startBlink(now) {
        this.blinking = true;
        this.blinkT0 = now;
      },

      updateBlink(now) {
        if (!this.blinking && ((now - this.nextBlink) | 0) >= 0) this.startBlink(now);
        if (this.blinking && now - this.blinkT0 > 315) {
          this.blinking = false;
          this.nextBlink = (now + rand(2200, 4600)) >>> 0;
          if (rand(0, 100) < 12) this.nextBlink = (now + 220) >>> 0;   // occasional double blink
        }
      },

      closedAmount(now) {
        if (!this.blinking) return 0;
        const t = now - this.blinkT0;
        if (t < 110) return smoothstep(div(t, 110));                // close
        if (t < 165) return 1;                                       // hold shut
        if (t < 315) return sub(1, smoothstep(div(t - 165, 150)));   // open
        return 0;
      },

      // one firmware loop() pass at time `now` (ms). Returns `this.frame`.
      step(now) {
        now = Math.floor(now) >>> 0;
        let dt = div(now - this.lastFrameMs, 1000);
        this.lastFrameMs = now;
        if (dt <= 0 || dt > f(0.1)) dt = f(0.033);

        let h = 60, w = 24, cy = 64, glint = 0, lid = 0, look = 0, style = 0;
        if (this.bootMode) {
          // a dot opens into the full eye over 0.9 s, then loops
          let el = now - this.bootT0;
          if (el > BOOT_MS + 1100) { this.bootT0 = now; el = 0; }
          const e = smoothstep(Math.min(1, div(el, BOOT_MS)));
          w = lroundf(add(6, mul(18, e)));
          h = lroundf(add(4, mul(56, e)));
        } else {
          const tg = targetsFor(this.state, mul(now, f(0.001)));
          if (tg.blink) this.updateBlink(now); else this.blinking = false;
          const k = sub(1, expf(mul(-dt, tg.ease)));
          this.eyeW = add(this.eyeW, mul(sub(tg.w, this.eyeW), k));
          this.eyeH = add(this.eyeH, mul(sub(tg.h, this.eyeH), k));
          this.eyeCy = add(this.eyeCy, mul(sub(tg.cy, this.eyeCy), k));
          this.eyeLook = add(this.eyeLook, mul(sub(tg.look, this.eyeLook), k));
          const closed = this.closedAmount(now);
          w = lroundf(this.eyeW);
          h = lroundf(sub(this.eyeH, mul(sub(this.eyeH, 5), closed)));
          cy = lroundf(this.eyeCy);
          look = lroundf(this.eyeLook);
          glint = closed < f(0.5) ? tg.glint : 0;
          lid = lroundf(mul(tg.lid, h));
          style = tg.style;
        }

        let hL = h, wL = w, cyL = cy, hR = h, wR = w, cyR = cy;
        if (style === 2) {                     // thinking: the right eye squints, sits lower
          hR = ((h * 7) / 10) | 0; if (hR < 12) hR = 12;
          wR = w - 2;            if (wR < 12) wR = 12;
          cyR = cy + 3;
        } else if (style === 3) {              // curious: the eyes tilt in opposition
          const tilt = lroundf(mul(5, sinf(mul(now, f(0.0009)))));
          cyL -= tilt;
          cyR += tilt;
        }
        composeEye(left, hL, wL, cyL, glint, lid, look, style);
        composeEye(right, hR, wR, cyR, glint, lid, look, style);

        const fr = this.frame;
        fr.w = w; fr.h = h; fr.cy = cy; fr.look = look; fr.glint = glint;
        fr.lid = lid; fr.style = style;
        fr.hL = hL; fr.wL = wL; fr.cyL = cyL; fr.hR = hR; fr.wR = wR; fr.cyR = cyR;
        return fr;
      },
    };
    return sim;
  }

  const api = { W, H, CMD, STATES, BOOT_MS, createSim, composeEye, targetsFor,
                rbox, disc, box, line };
  root.BotEyes = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
