"""Analyze pipeline service."""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from behavioral_guardian.backend.schemas.models import AnalyzeResponse, FeatureVector
from behavioral_guardian.config.settings import (
    ANOMALY_CONFIRM_WINDOW_SECONDS,
    SESSION_RISK_RESET_GAP_SECONDS,
    TRUST_THRESHOLD_ELEVATED,
)
from behavioral_guardian.database import repositories as repo
from behavioral_guardian.engines.explainability_engine import build_explanations
from behavioral_guardian.engines.risk_engine import compute_activity_risk, compute_session_risk, deserialize_active_rules
from behavioral_guardian.engines.response_engine import execute_response
from behavioral_guardian.engines.trust_engine import compute_identity_trust, confirm_escalation
from behavioral_guardian.ml.inference import predict_anomaly
from behavioral_guardian.utils.logging_config import setup_logging

logger = setup_logging(__name__)


class AnalyzeService:
    """Orchestrate ML, trust, risk, response, and persistence."""

    def analyze(self, db: Session, payload: FeatureVector) -> AnalyzeResponse:
        """Run full analyze pipeline."""
        repo.get_or_create_user(db, payload.user_id)
        repo.touch_session(db, payload.user_id, payload.device_id)

        features = payload.to_feature_dict()
        repo.save_feature_vector(db, payload.user_id, features, payload.device_id)

        anomaly_score = predict_anomaly(payload.user_id, features)
        previous_trust = repo.get_latest_trust(db, payload.user_id)
        previous_value = previous_trust.identity_trust if previous_trust else None
        identity_trust, status_level, trust_explanation = compute_identity_trust(anomaly_score, previous_value)

        # Debounce: don't let a single anomalous sample flip status straight to
        # red. Check recent history (including this sample) before confirming
        # any escalation past ELEVATED.
        recent_events = repo.get_recent_trust_events(db, payload.user_id, ANOMALY_CONFIRM_WINDOW_SECONDS)
        recent_scores = [anomaly_score] + [event.anomaly_score for event in recent_events]
        raw_status_level = status_level
        status_level = confirm_escalation(status_level, recent_scores)
        if status_level != raw_status_level:
            # Escalation wasn't confirmed - keep identity_trust consistent with the
            # held-back ELEVATED status so response-level logic (which also checks
            # raw identity_trust thresholds) doesn't act on the un-confirmed drop.
            identity_trust = max(identity_trust, TRUST_THRESHOLD_ELEVATED)
            trust_explanation = (
                f"{trust_explanation} Escalation to {raw_status_level} held pending confirmation "
                f"from recent samples (anomaly_score={anomaly_score:.2f})."
            )

        activity_risk, triggered_rules, risk_explanations = compute_activity_risk(payload.activity_signals)

        # Session-based risk: roll this window's risk into the running session
        # total instead of replacing it, so a multi-step sequence (e.g.
        # PowerShell then CMD) accumulates instead of resetting each window.
        previous_risk_event = repo.get_latest_risk(db, payload.user_id)

        # But don't let risk built up in a PREVIOUS sitting silently carry into
        # a new one (e.g. yesterday's accumulated risk still "active" when the
        # user opens their laptop today). If enough time has passed since the
        # last analyze() call, treat this as the start of a fresh session.
        is_new_session = True
        if previous_risk_event is not None:
            last_seen = previous_risk_event.created_at
            if last_seen.tzinfo is None:  # SQLite doesn't persist tzinfo - assume UTC
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            gap_seconds = (datetime.now(timezone.utc) - last_seen).total_seconds()
            is_new_session = gap_seconds > SESSION_RISK_RESET_GAP_SECONDS

        if is_new_session:
            previous_session_risk = 0.0
            previous_active_rules = []
            if previous_risk_event is not None:
                logger.info(
                    "New session detected for user_id=%d (gap=%.0fs > %ds) - session_risk reset to 0",
                    payload.user_id,
                    gap_seconds,
                    SESSION_RISK_RESET_GAP_SECONDS,
                )
        else:
            previous_session_risk = previous_risk_event.session_risk
            previous_active_rules = deserialize_active_rules(previous_risk_event.active_rules)

        session_risk, active_rules = compute_session_risk(
            activity_risk, triggered_rules, previous_session_risk, previous_active_rules
        )

        # Response decisions react to the cumulative session risk, not just this
        # window - that's the whole point of tracking it: a PowerShell+CMD
        # sequence across two windows should escalate response even though
        # neither window alone crosses the threshold.
        response_result = execute_response(
            payload.user_id,
            identity_trust,
            session_risk,
            status_level,
            payload.activity_signals,
        )

        explanations = build_explanations(
            trust_explanation,
            risk_explanations,
            response_result,
            anomaly_score,
            identity_trust,
            session_risk,
            status_level,
        )

        repo.save_trust_event(db, payload.user_id, identity_trust, status_level, anomaly_score, trust_explanation)
        repo.save_risk_event(
            db,
            payload.user_id,
            activity_risk,
            triggered_rules,
            risk_explanations,
            session_risk=session_risk,
            active_rules=active_rules,
        )

        for action in response_result["actions"]:
            repo.save_response_event(
                db,
                payload.user_id,
                action,
                response_result["level"],
                detail="; ".join(response_result.get("details", [])),
            )

        if response_result["level"] >= 2:
            repo.save_alert(
                db,
                payload.user_id,
                severity=status_level,
                title=f"Response level {response_result['level']}",
                message=response_result["description"],
            )

        db.commit()
        logger.info(
            "Analyze complete user_id=%d trust=%.1f window_risk=%.1f session_risk=%.1f",
            payload.user_id,
            identity_trust,
            activity_risk,
            session_risk,
        )

        return AnalyzeResponse(
            user_id=payload.user_id,
            anomaly_score=anomaly_score,
            identity_trust=identity_trust,
            status_level=status_level,
            activity_risk=activity_risk,
            session_risk=session_risk,
            triggered_rules=triggered_rules,
            active_rules=active_rules,
            response_actions=response_result["actions"],
            response_level=response_result["level"],
            explanations=explanations,
        )
