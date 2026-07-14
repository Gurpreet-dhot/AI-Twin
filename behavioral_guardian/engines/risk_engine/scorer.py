"""Activity risk scorer."""

import json
from typing import Any, Dict, List, Tuple

from behavioral_guardian.config.settings import (
    CHILD_PROCESS_EXPLOSION_THRESHOLD,
    DOWNLOAD_SPIKE_THRESHOLD_BYTES,
    NETWORK_UPLOAD_SPIKE_THRESHOLD_BYTES,
    RISK_SCORE_MAX,
    SESSION_RISK_DECAY_RATE,
)
from behavioral_guardian.engines.risk_engine.rules import CREDENTIAL_TOOL_NAMES, KNOWN_PROCESS_ALLOWLIST, RISK_RULES
from behavioral_guardian.utils.logging_config import setup_logging

logger = setup_logging(__name__)


def _append_rule(
    triggered: List[Dict[str, Any]],
    explanations: List[str],
    rule_name: str,
    detail: str,
) -> int:
    """Append triggered rule and return its weight."""
    rule = RISK_RULES[rule_name]
    triggered.append({"rule_name": rule_name, "weight": rule["weight"], "detail": detail})
    explanations.append(f"{rule_name}: {detail} (+{rule['weight']})")
    return rule["weight"]


def compute_activity_risk(activity_signals: Dict[str, Any]) -> Tuple[float, List[Dict[str, Any]], List[str]]:
    """
    Evaluate activity signals against frozen risk rules.

    Returns:
        activity_risk, triggered_rules, explanations
    """
    risk = 0
    triggered: List[Dict[str, Any]] = []
    explanations: List[str] = []

    process_name = str(activity_signals.get("process_name", "")).lower()
    if process_name and process_name not in KNOWN_PROCESS_ALLOWLIST:
        risk += _append_rule(triggered, explanations, "unknown_process", process_name)

    if activity_signals.get("powershell_detected"):
        risk += _append_rule(triggered, explanations, "powershell", "PowerShell activity detected")

    if activity_signals.get("cmd_detected"):
        risk += _append_rule(triggered, explanations, "cmd", "cmd.exe activity detected")

    if activity_signals.get("usb_insertion"):
        risk += _append_rule(triggered, explanations, "usb_insertion", "USB device inserted")

    download_bytes = float(activity_signals.get("download_bytes", 0))
    if download_bytes >= DOWNLOAD_SPIKE_THRESHOLD_BYTES:
        risk += _append_rule(triggered, explanations, "download_spike", f"{download_bytes:.0f} bytes downloaded")

    if activity_signals.get("zip_creation"):
        risk += _append_rule(triggered, explanations, "zip_creation", "Archive creation detected")

    upload_bytes = float(activity_signals.get("network_upload_bytes", 0))
    if upload_bytes >= NETWORK_UPLOAD_SPIKE_THRESHOLD_BYTES:
        risk += _append_rule(triggered, explanations, "network_upload_spike", f"{upload_bytes:.0f} bytes uploaded")

    child_count = int(activity_signals.get("child_process_count", 0))
    if child_count >= CHILD_PROCESS_EXPLOSION_THRESHOLD:
        risk += _append_rule(triggered, explanations, "child_process_explosion", f"{child_count} child processes")

    if activity_signals.get("credential_tools") or process_name in CREDENTIAL_TOOL_NAMES:
        risk += _append_rule(triggered, explanations, "credential_tools", "Credential access tool detected")

    if activity_signals.get("registry_persistence"):
        risk += _append_rule(triggered, explanations, "registry_persistence", "Registry persistence behavior detected")

    activity_risk = min(float(RISK_SCORE_MAX), float(risk))
    logger.info("Computed activity_risk=%.2f rules=%d", activity_risk, len(triggered))
    return activity_risk, triggered, explanations


def compute_session_risk(
    window_risk: float,
    window_triggered_rules: List[Dict[str, Any]],
    previous_session_risk: float,
    previous_active_rules: List[Dict[str, Any]],
) -> Tuple[float, List[Dict[str, Any]]]:
    """
    Roll this window's risk into a cumulative session risk instead of replacing
    it outright.

    - Only NEWLY triggered rules (not already active from a previous window)
      add their weight on top of the accumulated session risk. A process that
      was already flagged and is simply still running does NOT keep adding
      its weight every window - that made risk climb unrealistically fast
      just from leaving one window open. Genuinely new/distinct suspicious
      actions (PowerShell, then separately CMD, then a zip) still each add
      their own weight, so PowerShell (+20) followed by CMD (+15) still
      produces session_risk ~35 - it just won't keep re-adding +20 every
      window for as long as PowerShell alone stays open.
    - A clean window (no triggered rules at all) does NOT reset session risk
      to zero. Instead it decays gradually by SESSION_RISK_DECAY_RATE per
      window, and the previously active rules stay listed as active until the
      session risk has fully decayed back to zero.

    Returns (session_risk, active_rules).
    """
    if window_triggered_rules:
        previous_names = {rule["rule_name"] for rule in previous_active_rules}
        newly_triggered = [rule for rule in window_triggered_rules if rule["rule_name"] not in previous_names]
        added = sum(rule["weight"] for rule in newly_triggered)
        session_risk = min(float(RISK_SCORE_MAX), previous_session_risk + added)

        # Union of active rules: keep everything already active, refresh/add
        # this window's rules (later occurrence's detail/weight wins).
        active_by_name = {rule["rule_name"]: rule for rule in previous_active_rules}
        for rule in window_triggered_rules:
            active_by_name[rule["rule_name"]] = rule
        active_rules = list(active_by_name.values())
    else:
        session_risk = max(0.0, previous_session_risk - SESSION_RISK_DECAY_RATE)
        active_rules = [] if session_risk <= 0.0 else previous_active_rules

    logger.info(
        "Session risk: window=%.2f previous_session=%.2f -> session=%.2f active_rules=%d",
        window_risk,
        previous_session_risk,
        session_risk,
        len(active_rules),
    )
    return session_risk, active_rules


def serialize_active_rules(active_rules: List[Dict[str, Any]]) -> str:
    """Serialize active rules to a JSON string for DB storage."""
    return json.dumps(active_rules)


def deserialize_active_rules(raw: str | None) -> List[Dict[str, Any]]:
    """Deserialize active rules from DB storage. Returns [] for None/empty/invalid."""
    if not raw:
        return []
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        logger.warning("Failed to deserialize active_rules JSON: %r", raw)
        return []
