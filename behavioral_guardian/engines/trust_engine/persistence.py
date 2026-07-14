"""
Anomaly confirmation / debounce logic.

Without this, a single anomalous sample can push identity_trust's weighted
average low enough to jump straight from NORMAL/ELEVATED to SUSPICIOUS,
HIGH_RISK, or CRITICAL in one shot (TRUST_ANOMALY_WEIGHT=0.7 means each new
sample dominates the running average). That's a false-positive risk: one
noisy reading (a slightly odd mouse movement, a momentary lag spike) shouldn't
be treated the same as sustained suspicious behavior.

This module gates escalation past ELEVATED behind corroborating evidence from
recent samples within a short rolling window (ANOMALY_CONFIRM_WINDOW_SECONDS).
Until there's enough consistent signal, escalation is held at ELEVATED - which
still surfaces as "pay attention" in the UI, just not full red/lockdown.
"""

from typing import List

from behavioral_guardian.config.settings import (
    ANOMALY_CONFIRM_MIN_SAMPLES,
    ANOMALY_CONFIRM_THRESHOLD,
    TRUST_STATUS_NORMAL,
    TRUST_STATUS_ELEVATED,
)


def confirm_escalation(status_level: str, recent_anomaly_scores: List[float]) -> str:
    """
    Decide whether an escalated status_level (SUSPICIOUS/HIGH_RISK/CRITICAL) is
    confirmed by recent history, or should be held at ELEVATED pending more evidence.

    recent_anomaly_scores should be the anomaly_score values (0-1) from trust
    events within the confirmation window, most recent first, INCLUDING the
    current sample's score.
    """
    if status_level in (TRUST_STATUS_NORMAL, TRUST_STATUS_ELEVATED):
        return status_level  # nothing to gate - not an escalated status

    if len(recent_anomaly_scores) < ANOMALY_CONFIRM_MIN_SAMPLES:
        return TRUST_STATUS_ELEVATED  # not enough recent samples yet - hold, don't flip to red

    elevated_fraction = sum(1 for score in recent_anomaly_scores if score >= 0.5) / len(recent_anomaly_scores)
    if elevated_fraction < ANOMALY_CONFIRM_THRESHOLD:
        return TRUST_STATUS_ELEVATED  # recent samples don't consistently agree - hold

    return status_level  # confirmed by sustained recent evidence - let it through
