"""Minimal Gemini Live client plumbing — no tools, no system prompt."""
from __future__ import annotations

import base64

from google import genai
from google.genai import types

from ..config import (API_KEY, IN_RATE, MODEL_ID, THINKING_LEVEL, VAD_END,
                      VAD_PREFIX_MS, VAD_SILENCE_MS, VAD_START)
from .prompts import SYSTEM_INSTRUCTIONS
from .tools import TOOLS

_START = {"low": types.StartSensitivity.START_SENSITIVITY_LOW,
          "high": types.StartSensitivity.START_SENSITIVITY_HIGH}
_END = {"low": types.EndSensitivity.END_SENSITIVITY_LOW,
        "high": types.EndSensitivity.END_SENSITIVITY_HIGH}
_LEVEL = {"minimal": types.ThinkingLevel.MINIMAL, "low": types.ThinkingLevel.LOW,
          "medium": types.ThinkingLevel.MEDIUM, "high": types.ThinkingLevel.HIGH}


def make_client() -> genai.Client:
    return genai.Client(api_key=API_KEY, http_options={"api_version": "v1beta"})


def model_id() -> str:
    return MODEL_ID


def live_config(persona: bool = True, tools: bool = True) -> types.LiveConnectConfig:
    kwargs: dict = {
        "response_modalities": ["AUDIO"],
        # Turn-taking. Left unset, the Live API ends the user's turn at the
        # first short pause (end sensitivity high, short silence window), so
        # the model replies into every breath. A human length of silence keeps
        # pauses inside one turn; the prefix keeps the first syllable.
        "realtime_input_config": types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=_START.get(VAD_START, _START["low"]),
                end_of_speech_sensitivity=_END.get(VAD_END, _END["low"]),
                prefix_padding_ms=VAD_PREFIX_MS,
                silence_duration_ms=VAD_SILENCE_MS,
            ),
        ),
    }
    if persona:
        kwargs["system_instruction"] = SYSTEM_INSTRUCTIONS
    if tools:
        kwargs["tools"] = TOOLS
    level = _LEVEL.get(THINKING_LEVEL)
    if level is not None:                 # 'none'/'off' -> omit: API fast default
        kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=level)
    return types.LiveConnectConfig(**kwargs)


def audio_blob(pcm16: bytes) -> types.Blob:
    return types.Blob(data=pcm16, mime_type=f"audio/pcm;rate={IN_RATE}")


def audio_from_message(msg) -> bytes:
    """Extract raw audio bytes from a receive() message, or b''."""
    parts: list = []
    sc = getattr(msg, "server_content", None)
    if sc is not None:
        turn = getattr(sc, "model_turn", None)
        if turn is not None:
            for part in getattr(turn, "parts", None) or []:
                inline = getattr(part, "inline_data", None)
                data = getattr(inline, "data", None)
                if data:
                    parts.append(data)
    fallback = getattr(msg, "data", None)
    if fallback and not parts:
        parts.append(fallback)
    if not parts:
        return b""
    out = bytearray()
    for p in parts:
        if isinstance(p, str):
            out += base64.b64decode(p)
        else:
            out += bytes(p)
    return bytes(out)


def flags(msg) -> dict:
    sc = getattr(msg, "server_content", None)
    if sc is None:
        return {}
    return {
        "turn_complete": bool(getattr(sc, "turn_complete", False)),
        "interrupted": bool(getattr(sc, "interrupted", False)),
    }
