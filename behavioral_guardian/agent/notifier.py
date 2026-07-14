"""
Local desktop notifications for the agent.

Response actions (warn/reauth/kill_process/lock_workstation) execute inside
the BACKEND process - which might be running on the user's own machine, or
might be deployed remotely (Render, etc). Either way, the backend has no
guaranteed access to pop something up on the user's actual screen.

The agent, on the other hand, always runs locally on the user's machine and
is the only piece of this system that can reliably show a real desktop
notification. So this lives here, not in engines/response_engine/.

Alerts are driven by whichever signal is more severe right now:
  - status_level (NORMAL/ELEVATED/SUSPICIOUS/HIGH_RISK/CRITICAL) - from the
    trust engine, based on keystroke/mouse behavior.
  - response_level (1-5) - from the risk engine, based on activity signals
    (PowerShell, cmd, USB, downloads, etc) and cumulative session risk.

These are independent signals - e.g. opening PowerShell raises response_level
without necessarily touching status_level at all, and vice versa. Both are
mapped onto the same 1-5 severity scale and the worse of the two decides
whether to alert. ELEVATED (status rank 2) and response_level 2 (warn) are
intentionally excluded - too common to alert on without becoming noise.
Popups start from severity rank 3 onward (status SUSPICIOUS, or response
level 3 = reauth).
"""

from typing import Optional

from behavioral_guardian.utils.logging_config import setup_logging

logger = setup_logging(__name__)

try:
    from plyer import notification as _plyer_notification

    _NOTIFICATIONS_AVAILABLE = True
except ImportError:
    _plyer_notification = None
    _NOTIFICATIONS_AVAILABLE = False
    logger.warning("plyer not installed - desktop notifications disabled (pip install plyer)")


def send_desktop_alert(title: str, message: str, timeout: int = 8) -> None:
    """
    Show a native OS desktop notification. Never raises - a failed
    notification should never take down the monitoring loop.
    """
    if not _NOTIFICATIONS_AVAILABLE:
        logger.warning("Desktop alert suppressed (plyer unavailable): %s - %s", title, message)
        return
    try:
        _plyer_notification.notify(title=title, message=message, timeout=timeout, app_name="AI Behavioral Guardian")
    except Exception as exc:  # noqa: BLE001 - notification backends raise all sorts of things
        logger.warning("Failed to show desktop notification: %s", exc)


# Ordinal rank of each status_level, 1 (best) to 5 (worst) - same scale as response_level.
_STATUS_RANK = {
    "NORMAL": 1,
    "ELEVATED": 2,
    "SUSPICIOUS": 3,
    "HIGH_RISK": 4,
    "CRITICAL": 5,
}

# Popups start firing from this rank onward (3 = SUSPICIOUS / reauth).
# Rank 2 (ELEVATED / warn) is deliberately quiet - too common to alert on.
_ALERT_START_RANK = 3

# Human-friendly copy, keyed by which signal is currently the worse one and its rank.
_STATUS_ALERTS = {
    "SUSPICIOUS": ("Behavioral Guardian: Suspicious Activity", "Your behavior pattern looks unusual. Keep working normally - just flagging it."),
    "HIGH_RISK": ("Behavioral Guardian: High Risk", "Your trust score has dropped significantly. You may be asked to verify it's really you."),
    "CRITICAL": ("Behavioral Guardian: CRITICAL", "Critical risk detected. Protective action is being taken automatically."),
}
_RESPONSE_ALERTS = {
    3: ("Behavioral Guardian: Re-authentication Needed", "Unusual activity detected. You may be asked to verify it's really you."),
    4: ("Behavioral Guardian: Suspicious Process Blocked", "A suspicious process was detected and blocked automatically."),
    5: ("Behavioral Guardian: CRITICAL - Locking Workstation", "Critical activity risk detected. Your workstation is being locked for protection."),
}


class LevelAlertTracker:
    """
    Only fire a desktop alert when the worse of (status_level, response_level)
    actually escalates past the last-alerted rank - not on every single poll
    while it stays there. Resets once both signals settle back below the
    alert threshold, so a fresh escalation later can alert again.
    """

    def __init__(self) -> None:
        self._last_alerted_rank = 0

    def maybe_alert(self, status_level: str, response_level: int = 1) -> Optional[str]:
        """Fire a desktop alert if this is a new escalation on either signal.
        Returns the alert title if one was shown, else None."""
        status_rank = _STATUS_RANK.get(status_level, 0)
        rank = max(status_rank, response_level)

        if rank < _ALERT_START_RANK:
            self._last_alerted_rank = 0  # both signals below threshold - allow future escalations to alert again
            return None

        if rank <= self._last_alerted_rank:
            return None  # already alerted at this rank or higher - don't spam

        self._last_alerted_rank = rank

        # Prefer the response-level message if that's the one driving the
        # escalation (it names a concrete action like "blocked"/"locking"),
        # otherwise fall back to the behavioral status message.
        if response_level >= status_rank and response_level in _RESPONSE_ALERTS:
            title, message = _RESPONSE_ALERTS[response_level]
        else:
            title, message = _STATUS_ALERTS.get(status_level, ("Behavioral Guardian: Alert", "Risk level changed."))

        send_desktop_alert(title, message)
        return title

