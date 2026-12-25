"""Structured events for the HTML control panel (panel/server.py).

The terminal stream (stdout) stays line-for-line what a terminal run prints,
so the panel's terminal pane shows exactly what the user is used to. Facts
only the panel needs — eye-state changes, the firmware's 3 s stats line, run
parameters — go out as one JSON object per line on stderr, and only when
ALPHECCA_PANEL=1. A terminal run never emits or sees them.
"""
from __future__ import annotations

import json
import os
import sys
import threading

ENABLED = bool(os.environ.get("ALPHECCA_PANEL"))
_lock = threading.Lock()


def emit(kind: str, **data) -> None:
    """Send one event to the panel; a no-op outside the panel."""
    if not ENABLED:
        return
    line = json.dumps({"kind": kind, **data}, separators=(",", ":"), default=str)
    with _lock:
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
