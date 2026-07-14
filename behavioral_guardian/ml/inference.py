"""Isolation Forest inference."""

from typing import Dict, List

import numpy as np

from behavioral_guardian.config.settings import ANOMALY_SCORE_MAX, ANOMALY_SCORE_MIN, FROZEN_FEATURE_NAMES
from behavioral_guardian.ml.persistence import load_model_artifacts, model_exists
from behavioral_guardian.ml.trainer import train_isolation_forest
from behavioral_guardian.utils.logging_config import setup_logging

logger = setup_logging(__name__)

# Fallback bounds for models trained before per-user calibration existed.
_DEFAULT_DECISION_LOW = -0.5
_DEFAULT_DECISION_HIGH = 0.5


def _score_from_decision(decision: float, decision_low: float, decision_high: float) -> float:
    """
    Map Isolation Forest decision function to a 0-1 anomaly score, calibrated
    against the spread of decision values actually observed on this user's own
    enrollment data (decision_high = most normal training sample, decision_low =
    least normal). A raw decision at decision_high -> anomaly 0; at decision_low
    -> anomaly 1. Values outside the observed training range are clipped.
    """
    spread = decision_high - decision_low
    if spread <= 1e-9:
        # Degenerate case (e.g. all training decisions identical) - no signal to
        # calibrate against, so fall back to a neutral score rather than divide by zero.
        return 0.5

    normalized = (decision_high - decision) / spread
    return float(max(ANOMALY_SCORE_MIN, min(ANOMALY_SCORE_MAX, normalized)))


def predict_anomaly(user_id: int, features: Dict[str, float], bootstrap_rows: List[Dict[str, float]] | None = None) -> float:
    """
    Run inference for a user.

    If no model exists, optionally bootstrap from provided rows.
    """
    if not model_exists(user_id):
        if bootstrap_rows:
            logger.warning("Bootstrapping model for user_id=%d", user_id)
            from behavioral_guardian.ml.persistence import save_model_artifacts
            from behavioral_guardian.ml.baseline import compute_decision_bounds, generate_baseline

            model, scaler = train_isolation_forest(bootstrap_rows)
            baseline = generate_baseline(bootstrap_rows, FROZEN_FEATURE_NAMES)
            baseline.update(compute_decision_bounds(model, scaler, bootstrap_rows, FROZEN_FEATURE_NAMES))
            save_model_artifacts(user_id, model, scaler, baseline)
        else:
            logger.warning("No model for user_id=%d; returning neutral anomaly", user_id)
            return 0.0

    model, scaler, baseline = load_model_artifacts(user_id)
    decision_low = baseline.get("decision_low", _DEFAULT_DECISION_LOW)
    decision_high = baseline.get("decision_high", _DEFAULT_DECISION_HIGH)

    vector = np.array([[features[name] for name in FROZEN_FEATURE_NAMES]])
    scaled = scaler.transform(vector)
    decision = model.decision_function(scaled)[0]
    anomaly_score = _score_from_decision(decision, decision_low, decision_high)
    logger.info("Anomaly score for user_id=%d: %.4f", user_id, anomaly_score)
    return anomaly_score
