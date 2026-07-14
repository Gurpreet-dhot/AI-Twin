"""Process monitoring.

Bug fixed here (on top of the earlier foreground/allowlist/delta fixes):
point-in-time diffing (comparing "what's running now" to "what was running
30 seconds ago") is blind to any process that both spawns AND exits within
that same 30-second gap. A quick burst — e.g. opening and closing 16 windows
in a few seconds — could start and finish entirely between two snapshots,
so neither one would ever see it. This is exactly what a real short-lived
malicious spawn burst would also look like, so it's not just a demo-script
edge case.

Fix: separate SAMPLING from REPORTING. `poll()` is meant to be called
frequently (every few seconds, from a background thread — see
agent_runner.py) and just accumulates every PID it's ever seen since the
last report, even ones that have already exited by the time `snapshot()`
runs. `snapshot()` (still called once per 30s reporting interval) reads and
resets that accumulator, so a burst that lives entirely inside one interval
is still counted correctly.
"""

import threading
from typing import Any, Dict, Set

import psutil

from behavioral_guardian.engines.risk_engine.rules import KNOWN_PROCESS_ALLOWLIST
from behavioral_guardian.utils.logging_config import setup_logging

logger = setup_logging(__name__)

try:
    import win32gui
    import win32process

    _HAS_WIN32 = True
except ImportError:
    _HAS_WIN32 = False


def _get_foreground_process_name() -> str:
    """Name of the process that owns the currently-focused window, lowercased.
    "" if unavailable (non-Windows, or the call fails for any reason) — a
    missing answer is treated as not-suspicious, not as "unknown" by default."""
    if not _HAS_WIN32:
        return ""
    try:
        hwnd = win32gui.GetForegroundWindow()
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name().lower()
    except Exception:  # noqa: BLE001 - any failure here should degrade gracefully, not crash the agent
        return ""


class ProcessMonitor:
    """Monitor running processes, newly-spawned processes (even short-lived
    ones), and the real foreground app."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # PIDs known as of the last report — the baseline for "new".
        self._last_report_pids: Set[int] = set()
        # Every PID seen by ANY poll() call since the last report, whether
        # or not it's still alive right now. This is what makes short-lived
        # bursts visible even after they've already exited.
        self._seen_since_report: Dict[int, str] = {}
        self._has_reported_once = False

    def poll(self) -> None:
        """Cheap, frequent scan — call this every few seconds from a
        background thread. Just records what's running; does not compute
        or return anything."""
        try:
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    info = proc.info
                    name = (info.get("name") or "").lower()
                    if name:
                        with self._lock:
                            self._seen_since_report[info["pid"]] = name
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception:  # noqa: BLE001 - a poll tick failing should never kill the background thread
            logger.exception("process poll tick failed")

    def snapshot(self) -> Dict[str, Any]:
        """Return process-related activity signals for this reporting
        interval, and reset the accumulator for the next one."""
        # Make sure at least one sample exists even if poll() hasn't run yet
        # (e.g. snapshot() called immediately at startup, before the
        # background thread's first tick).
        if not self._seen_since_report:
            self.poll()

        with self._lock:
            seen_this_interval = dict(self._seen_since_report)
            self._seen_since_report = {}

        new_pids = set(seen_this_interval) - self._last_report_pids
        newly_spawned_names = set() if not self._has_reported_once else {seen_this_interval[pid] for pid in new_pids}
        new_process_count = 0 if not self._has_reported_once else len(new_pids)

        self._last_report_pids = set(seen_this_interval)
        self._has_reported_once = True

        unique_names: Set[str] = set(seen_this_interval.values())
        foreground = _get_foreground_process_name()
        unknown_flag = 1.0 if foreground and foreground not in KNOWN_PROCESS_ALLOWLIST else 0.0

        return {
            "process_name": foreground,
            "ap_unique_count": float(len(unique_names)),
            "ap_unknown_flag": unknown_flag,
            "child_process_count": new_process_count,
            "powershell_detected": any("powershell" in name for name in newly_spawned_names),
            "cmd_detected": any(name in {"cmd.exe", "cmd"} for name in newly_spawned_names),
            "credential_tools": any(name.split(".")[0] in {"mimikatz", "lazagne"} for name in unique_names),
        }
