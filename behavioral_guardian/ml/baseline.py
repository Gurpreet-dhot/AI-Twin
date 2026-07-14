"""Baseline statistics generation."""

from typing import Dict, List

import numpy as np


def generate_baseline(feature_rows: List[Dict[str, float]], feature_names: tuple) -> dict:
    """Compute mean and std baseline from enrollment feature rows."""
    if not feature_rows:
        return {"feature_names": list(feature_names), "mean": {}, "std": {}}

    matrix = np.array([[row[name] for name in feature_names] for row in feature_rows])
    means = matrix.mean(axis=0)
    stds = matrix.std(axis=0)
    return {
        "feature_names": list(feature_names),
        "mean": {name: float(means[i]) for i, name in enumerate(feature_names)},
        "std": {name: float(stds[i]) for i, name in enumerate(feature_names)},
        "sample_count": len(feature_rows),
    }


def compute_decision_bounds(model, scaler, feature_rows: List[Dict[str, float]], feature_names: tuple) -> dict:
    """
    Compute the Isolation Forest decision_function range observed on this user's
    own enrollment data, so inference-time anomaly scores can be calibrated
    relative to what "normal" actually looks like for this specific user.

    Without this, a fixed 0.5-decision mapping compresses nearly all decision
    values (which are typically tiny, e.g. -0.15 to 0.17) into the 0.4-0.6 band -
    making even confidently-normal samples look borderline-anomalous.
    """
    matrix = np.array([[row[name] for name in feature_names] for row in feature_rows])
    scaled = scaler.transform(matrix)
    decisions = model.decision_function(scaled)
    return {
        "decision_low": float(decisions.min()),
        "decision_high": float(decisions.max()),
    }
