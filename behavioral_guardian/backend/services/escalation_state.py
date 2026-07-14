"""Tracks consecutive anomalous windows per user, in memory.

This is what makes RESPONSE_SUSTAINED_WINDOWS_REQUIRED (config/settings.py)
actually do anything. Levels 4/5 (kill process / lock workstation) are
disruptive, hard-to-undo actions — they should only fire after a real
*streak* of bad readings, not a single noisy one. Before this file existed,
`execute_response()` never tracked or passed a real streak count at all, so
the gate silently defaulted to 0 every call — meaning (depending on exactly
how the request flow is wired) it either never engaged, or leftover state
from a previous process could make it seem inconsistent. Either way, this
makes the behavior explicit and correct: a real, live-updated per-user count.
"""

import threading
from typing import Dict

_lock = threading.Lock()
_streaks: Dict[int, int] = {}


def record_and_get_streak(user_id: int, is_anomalous_window: bool) -> int:
    """Call this once per analyze() call, after deciding whether this
    window looks anomalous. Returns the CURRENT streak length (including
    this window) — 0 if this window was normal (streak reset)."""
    with _lock:
        if is_anomalous_window:
            _streaks[user_id] = _streaks.get(user_id, 0) + 1
        else:
            _streaks[user_id] = 0
        return _streaks[user_id]


def reset(user_id: int) -> None:
    """Manually clear a user's streak — e.g. after a successful re-auth."""
    with _lock:
        _streaks[user_id] = 0
