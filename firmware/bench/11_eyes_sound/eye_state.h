// Alphecca Bot — eye state machine types (see 11_eyes_sound.ino).
// Lives in a header because the Arduino .ino preprocessor inserts generated
// function prototypes right after the #include block: a function returning
// EyeTarget needs the struct known at that point.
#pragma once
#include <stdint.h>

enum EyeState : uint8_t { ST_IDLE, ST_LISTENING, ST_THINKING, ST_HAPPY, ST_SAD,
                         ST_SPEAKING, ST_INTERRUPTED, ST_STANDBY, ST_CURIOUS,
                         ST_SURPRISED, ST_SLEEPY };

struct EyeTarget {
  float w, h, cy;   // px in the 64x128 portrait canvas
  int glint;        // 0 = none, else catchlight square size
  float ease;       // approach rate: 1-exp(-dt*ease)
  float lid;        // 0..1: fraction of the eye covered by the upper lid
  float look;       // px: horizontal gaze shift (canvas x)
  bool blink;       // random blinks allowed in this state
  uint8_t style;    // 0 pill, 1 crescent (happy), 2 thinking, 3 tilt (curious),
                    // 4 dozing + Z (sleepy)
};
