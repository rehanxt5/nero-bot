"""Emotion policy — arbitrates what Nero's eyes show.

Three channels feed one output:
  pipeline events (what the system is DOING)  -> boot, listening, thinking,
      speaking, working, interrupted, linklost; higher priority, time-held
  model moods    (what Nero FEELS, via set_emotion) -> happy, sad, curious,
      sleepy, surprised; a 2 s intro to the reply, then speaking takes over
  operator pins  (what the human chose, control panel / stdin) -> hold until
      released; the model's set_emotion is ignored meanwhile

eye() returns a firmware eye-state name (mirrors firmware/eyes.h EyeState);
the bridge sends it as the EMOTION frame whenever it changes.
"""
import time

_PRIORITY = {"linklost": 9, "boot": 8, "interrupted": 7, "working": 6,
             "speaking": 5, "thinking": 4, "listening": 3}
_HOLD = {"linklost": 3600.0, "boot": 2.0, "interrupted": 0.8, "working": 30.0,
         "speaking": 2.5, "thinking": 10.0, "listening": 4.0}
MOOD_TO_EYE = {"neutral": "idle", "happy": "happy", "sad": "sad",
               "surprised": "surprised", "curious": "curious",
               "sleepy": "sleepy"}
# Nero is often listening/talking while the model calls set_emotion. Those
# ambient states must not hide the feeling, or every emotion gets swallowed
# by "speaking" and the face never changes.
_MOOD_OVERRIDES = {"listening", "speaking", "thinking", "working"}
IDLE_STANDBY_AFTER = 600.0  # silence for 10 min -> standby (sleepy lines)
PREVIEW_HOLD = 6.0          # a manually requested state (thinking, idle ...) shows this long


class EyePolicy:
    def __init__(self) -> None:
        self._active = ("idle", 0.0)   # (pipeline state, expiry; monotonic)
        self._mood = ("idle", 0.0)
        self._pin: str | None = None   # operator-pinned emotion name
        self._preview: tuple[str, float] | None = None
        self.last_activity = time.monotonic()

    def event(self, state: str) -> None:
        """Report a pipeline event; state holds for its configured time."""
        now = time.monotonic()
        cur, cur_exp = self._active
        if cur in _PRIORITY and now < cur_exp \
                and _PRIORITY.get(state, 0) < _PRIORITY.get(cur, 0):
            return  # higher-priority state still alive — ignore
        self._active = (state, now + _HOLD.get(state, 3.0))

    def mood(self, emotion: str, hold: float = 2.0) -> bool:
        """Report a set_emotion call from the model. False when a pin holds.

        The feeling is an intro, not the whole reply: show it for ~2 s, then
        let the speaking/listening animation take over. A new set_emotion
        mid-reply shows the new feeling for another 2 s.
        """
        if self._pin is not None:
            return False                    # the operator decides the face
        eye = MOOD_TO_EYE.get(emotion, "idle")
        if eye == "idle":                 # neutral clears the feeling; never
            self._mood = ("idle", 0.0)    # let it mask listening/speaking
        else:
            self._mood = (eye, time.monotonic() + hold)
        return True

    def pin(self, emotion: str | None) -> str | None:
        """Operator picked an emotion (control panel button, stdin command).

        A click is a decision, not a hint: it holds until another pick or a
        release (None / 'neutral'), through listening, thinking and speaking.
        Returns the pinned eye state, or None when released.
        """
        eye = MOOD_TO_EYE.get(emotion or "", "idle")
        self._pin = None if eye == "idle" else emotion
        self._preview = None                 # a new pick ends any preview
        return eye if self._pin else None

    @property
    def pin_emotion(self) -> str | None:
        return self._pin

    def preview(self, state: str, hold: float = PREVIEW_HOLD) -> None:
        """Show a pipeline state on request (the panel's state buttons):
        on top of everything for `hold` seconds, then the normal face."""
        self._preview = (state, time.monotonic() + hold)

    def end_turn(self, linger: float = 3.0) -> None:
        """The reply finished: let the current feeling fade out shortly."""
        mood, exp = self._mood
        if mood != "idle":
            self._mood = (mood, min(exp, time.monotonic() + linger))

    def clear(self, state: str | None = None) -> None:
        """End an active pipeline state now (e.g. the helper finished)."""
        cur, _ = self._active
        if state is None or cur == state:
            self._active = ("idle", 0.0)

    def note_activity(self) -> None:
        self.last_activity = time.monotonic()

    def eye(self) -> str:
        now = time.monotonic()
        cur, cur_exp = self._active
        active = cur if (cur != "idle" and now < cur_exp) else None
        if self._preview is not None:
            state, exp = self._preview
            if now < exp:
                return state
            self._preview = None
        # The operator's pin outranks what the pipeline feels on its own;
        # only the short "you cut me off" alert still gets through.
        if self._pin is not None and (active is None or active in _MOOD_OVERRIDES):
            return MOOD_TO_EYE[self._pin]
        mood, mood_exp = self._mood
        mood_live = now < mood_exp
        # The model's feeling wins over ambient listening/talking/thinking.
        if mood_live and (active is None or active in _MOOD_OVERRIDES):
            return mood
        if active is not None:
            return active
        if mood_live:
            return mood
        if now - self.last_activity > IDLE_STANDBY_AFTER:
            return "standby"
        return "idle"
