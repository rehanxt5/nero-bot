'use strict';
/* =============================================================================
 * Alphecca eyes — portable reference implementation (v1)
 * =============================================================================
 * This file is the CANONICAL eye-rendering logic. The browser simulator
 * (visualization "eye-oled-simulator") embeds the same code. Port 1:1 to C++
 * with U8g2:
 *
 *   makeFB()            -> u8g2_ClearBuffer / the U8g2 internal buffer
 *   px(fb,x,y,v)        -> u8g2_SetDrawColor(v);u8g2_DrawPixel(x,y)
 *   drawBox(fb,x,y,w,h) -> u8g2_DrawBox(x,y,w,h)
 *   clearBox(...)       -> u8g2_SetDrawColor(0);u8g2_DrawBox(...);SetDrawColor(1)
 *   drawDisc(fb,cx,cy,r)-> u8g2_DrawDisc(cx,cy,r)   (erase = draw color 0)
 *   drawLine(...)       -> u8g2_DrawLine(x0,y0,x1,y1)
 *   stepEyes(...) each 33 ms (30 fps), then u8g2_SendBuffer()
 *   SSD1306 @ I2C 400 kHz gives ~26 ms/frame — 30 fps ceiling.
 *
 * Geometry, from CAD v2.1 + the real panel (verified dimensions):
 *   SSD1306 0.96" active area : 21.744 x 10.86 mm, pitch 0.17 mm/px
 *   Eye hole capsules (CAD)   : 9.0 x 10.6 mm, r 4.49 mm, centers x=+-5.5, z=+5
 *   -> hole windows in pixels : LEFT  cols 5..58   RIGHT cols 70..123
 *                              rows 1..63 (nearly full height)
 *   Eye pixel anchors         : (32,32) and (96,32)
 *   SAFE eye box (hard clamp) : 52 x 59 px — anything outside is hidden by shell
 * ============================================================================= */

const W = 128, H = 64;
const PX_MM = 0.17;
const EYE = { L_CX: 32, R_CX: 96, CY: 32, MAX_W: 52, MAX_H: 59 };
const HOLE = { cLx: 31.60, cRx: 96.30, cy: 31.94, r: 26.41, halfH: 31.18 }; // px, from CAD

function makeFB() { return new Uint8Array(W * H); }

function px(fb, x, y, v) {
  x = Math.round(x); y = Math.round(y);
  if (x < 0 || x >= W || y < 0 || y >= H) return;
  fb[y * W + x] = v;
}
function drawBox(fb, x, y, w, h) {
  x = Math.round(x); y = Math.round(y); w = Math.round(w); h = Math.round(h);
  for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) px(fb, x + i, y + j, 1);
}
function clearBox(fb, x, y, w, h) {
  x = Math.round(x); y = Math.round(y); w = Math.round(w); h = Math.round(h);
  for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) px(fb, x + i, y + j, 0);
}
function drawDisc(fb, cx, cy, r, v = 1) {
  const y0 = Math.max(0, Math.ceil(cy - r)), y1 = Math.min(H - 1, Math.floor(cy + r));
  for (let yy = y0; yy <= y1; yy++) {
    const dy = yy - cy, s = r * r - dy * dy;
    if (s < 0) continue;
    const dx = Math.sqrt(s);
    const xa = Math.max(0, Math.ceil(cx - dx)), xb = Math.min(W - 1, Math.floor(cx + dx));
    for (let xx = xa; xx <= xb; xx++) px(fb, xx, yy, v);
  }
}
function drawLine(fb, x0, y0, x1, y1) {
  x0 = Math.round(x0); y0 = Math.round(y0); x1 = Math.round(x1); y1 = Math.round(y1);
  const dx = Math.abs(x1 - x0), dy = Math.abs(y1 - y0);
  const sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1;
  let err = dx - dy;
  for (;;) {
    px(fb, x0, y0, 1);
    if (x0 === x1 && y0 === y1) break;
    const e2 = 2 * err;
    if (e2 > -dy) { err -= dy; x0 += sx; }
    if (e2 < dx) { err += dx; y0 += sy; }
  }
}

function drawCapsuleV(fb, cx, cy, w, h) {
  if (h <= w) { // horizontal stadium
    const hh = Math.max(1, h / 2), off = Math.max(0, (w - h) / 2);
    drawDisc(fb, cx - off, cy, hh); drawDisc(fb, cx + off, cy, hh);
    drawBox(fb, cx - off, cy - hh, off * 2 + 1, hh * 2 + 1);
  } else {      // vertical stadium — matches the CAD eye-hole shape
    const r = w / 2, top = cy - (h - w) / 2, bot = cy + (h - w) / 2;
    drawDisc(fb, cx, top, r); drawDisc(fb, cx, bot, r);
    drawBox(fb, cx - r, top, w, bot - top);
  }
}

/* opt: blink 0..1 | style 'normal'|'crescent'|'x'|'line' | lid 0..1 (covered from top)
        glint 0|2|3 | orbit angle(rad) — erases a 3px dot orbiting inside      */
function drawEye(fb, cx, cy, w, h, opt = {}) {
  const st = opt.style || 'normal';
  if (st === 'x') {
    const hw = Math.max(8, w / 2), hh = Math.max(7, h / 2);
    drawLine(fb, cx - hw, cy - hh, cx + hw, cy + hh);
    drawLine(fb, cx - hw, cy + hh, cx + hw, cy - hh);
    return;
  }
  if (st === 'line') { drawBox(fb, cx - w / 2, cy - 1, w, 2); return; }
  const blink = Math.max(0, Math.min(1, opt.blink || 0));
  const eh = Math.max(2.5, h * (1 - blink));
  const ew = Math.max(6, w);
  if (st === 'crescent') { // happy ∩ arcs
    drawCapsuleV(fb, cx, cy, ew, eh);
    drawDisc(fb, cx, cy + eh * 0.42, ew * 0.62 + 1, 0);
    return;
  }
  drawCapsuleV(fb, cx, cy, ew, eh);
  const lid = opt.lid || 0;
  if (lid > 0) clearBox(fb, cx - ew / 2 - 2, cy - eh / 2 - 2, ew + 4, Math.round(eh * lid) + 2);
  const gl = opt.glint || 0;
  if (gl > 0 && blink < 0.5) clearBox(fb, cx - ew / 2 + 3, cy - eh / 2 + 3, gl, gl);
  if (opt.orbit !== undefined) {
    const r = ew * 0.28;
    const ox = cx + Math.cos(opt.orbit) * r, oy = cy + Math.sin(opt.orbit) * r * 0.8;
    clearBox(fb, ox - 1, oy - 1, 3, 3);
  }
}

/* ---------------- state machine (port as-is) ---------------- */
const STATE_DEFS = {
  boot:        { easeRate: 20, blink: false, targets: (t) => {
                   const k = Math.min(1, t / 0.9), e = k * k * (3 - 2 * k);
                   return { w: 6 + 40 * e, h: 2.5 + 50 * e, cy: 32, style: 'normal', glint: 0 }; } },
  idle:        { easeRate: 10, blink: true,  targets: () => ({ w: 36, h: 46, cy: 32, style: 'normal', glint: 2 }) },
  listening:   { easeRate: 12, blink: true,  targets: (t) => ({ w: 46, h: 54 + Math.sin(t * 2), cy: 31, style: 'normal', glint: 3 }) },
  thinking:    { easeRate: 10, blink: false, targets: (t) => ({ w: 40, h: 40, cy: 27, style: 'normal', lid: 0.55, lookX: -4 + Math.sin(t * 1.3) * 2 }) },
  speaking:    { easeRate: 25, blink: false, targets: (t) => {
                   const v = Math.pow(Math.max(0, Math.sin(t * 7.3) * 0.5 + 0.5), 1.5) * 0.7
                           + Math.max(0, Math.sin(t * 2.9 + 1)) * 0.3; // fake VU; use real envelope on device
                   return { w: 44 + v * 4, h: 50 - v * 8, cy: 32 - v * 2, style: 'normal', glint: 2 }; } },
  interrupted: { easeRate: 30, blink: false, targets: () => ({ w: 52, h: 59, cy: 30, style: 'normal', glint: 3 }) },
  happy:       { easeRate: 10, blink: false, targets: (t) => ({ w: 46, h: 40, cy: 32 + Math.sin(t * 3), style: 'crescent' }) },
  sad:         { easeRate: 8,  blink: false, targets: () => ({ w: 40, h: 44, cy: 34, style: 'normal', lid: 0.5 }) },
  working:     { easeRate: 10, blink: false, targets: (t) => ({ w: 42, h: 48, cy: 32, style: 'normal', glint: 2, orbit: t * (Math.PI * 2 / 0.9) }) },
  standby:     { easeRate: 6,  blink: false, targets: () => ({ w: 40, h: 3, cy: 32, style: 'line' }) },
  linklost:    { easeRate: 14, blink: false, targets: () => ({ w: 26, h: 22, style: 'x' }) },
};

/* eye = persistent params object; env = persistent timers (blink/saccade) */
function stepEyes(fb, state, tSec, dt, eye, env) {
  const def = STATE_DEFS[state] || STATE_DEFS.idle;
  const tg = def.targets(tSec);

  if (def.blink) {
    env.blinkT = (env.blinkT === undefined ? 2 : env.blinkT) - dt;
    if (env.blinkT <= 0 && env.blinkPhase < 0) env.blinkPhase = 0;
  }
  let blink = 0;
  if (env.blinkPhase >= 0) {
    env.blinkPhase += dt / 0.13;
    blink = env.blinkPhase < 0.5 ? env.blinkPhase * 2 : Math.max(0, 2 - env.blinkPhase * 2);
    if (env.blinkPhase >= 1) {
      env.blinkPhase = -1;
      env.blinkT = 2.5 + Math.random() * 3;
      if (Math.random() < 0.15) env.blinkPhase = 0; // occasional double blink
    }
  }
  if (state === 'idle') {
    env.saccT = (env.saccT === undefined ? 1 : env.saccT) - dt;
    if (env.saccT <= 0) {
      env.saccX = Math.round(Math.random() * 6 - 3);
      env.saccT = 1 + Math.random() * 2.5;
    }
  } else env.saccX = 0;

  const k = 1 - Math.exp(-dt * (def.easeRate || 10));
  eye.w += (tg.w - eye.w) * k;
  eye.h += (tg.h - eye.h) * k;
  eye.cy += ((tg.cy || EYE.CY) - eye.cy) * k;
  eye.look += ((tg.lookX || 0) + (env.saccX || 0) - eye.look) * k;
  eye.style = tg.style;
  eye.lid = tg.lid || 0;
  eye.glint = tg.glint !== undefined ? tg.glint : 0;
  eye.orbit = tg.orbit;
  eye.blink = blink;

  // hard clamp to what the shell holes can show
  eye.w = Math.min(EYE.MAX_W, Math.max(6, eye.w));
  eye.h = Math.min(EYE.MAX_H, Math.max(2.5, eye.h));

  fb.fill(0);
  const o = { blink: eye.blink, style: eye.style, lid: eye.lid, glint: eye.glint, orbit: eye.orbit };
  drawEye(fb, EYE.L_CX + eye.look, eye.cy, eye.w, eye.h, o);
  drawEye(fb, EYE.R_CX + eye.look, eye.cy, eye.w, eye.h, o);
}

function freshEye() { return { w: 2, h: 2, cy: 32, look: 0, style: 'normal', lid: 0, glint: 0, blink: 0 }; }
function freshEnv() { return { blinkT: 2.5, blinkPhase: -1, saccT: 1, saccX: 0 }; }

if (typeof module !== 'undefined') {
  module.exports = { W, H, EYE, HOLE, makeFB, px, drawBox, clearBox, drawDisc, drawLine,
                     drawCapsuleV, drawEye, STATE_DEFS, stepEyes, freshEye, freshEnv };
}
