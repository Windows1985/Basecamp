"""
Flags nights that are unusual for this sleeper.

From ANOMALY_MAD_MIN_NIGHTS earlier nights on, each score is compared with its own
median using a robust z-score. From ANOMALY_MIN_NIGHTS on, an Isolation Forest also
looks for unusual combinations of scores. The night being judged is never part of
its own baseline.
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server.config import ANOMALY_MAD_MIN_NIGHTS, ANOMALY_MIN_NIGHTS
from server.db import connect

COMPONENTS = {
    "total_score": "overall recovery",
    "architecture_score": "sleep architecture",
    "continuity_score": "sleep continuity",
    "breathing_score": "breathing",
    "environment_score": "environment",
}

Z_LIMIT = 3.5            # usual cut-off for the MAD-based z-score
MIN_SPREAD = 4.0         # points; a run of near-identical nights must not make 2 points "unusual"
FOREST_RARITY = 0.02     # share of ordinary nights the forest is allowed to flag

NORMAL = "This night is within your normal range."


def _load_vectors(db_path, session_id):
    """(scores of this night or None, scores of all earlier nights), NaN where missing."""
    columns = ", ".join(f"rs.{name}" for name in COMPONENTS)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT rs.session_id, {columns}
            FROM latest_scores rs JOIN sleep_sessions ss ON ss.id = rs.session_id
            WHERE ss.bed_entry <= (SELECT bed_entry FROM sleep_sessions WHERE id = ?)
              AND rs.total_score IS NOT NULL
            """, (session_id,),
        ).fetchall()
    vectors = {
        r["session_id"]: [np.nan if r[c] is None else float(r[c]) for c in COMPONENTS]
        for r in rows
    }
    current = vectors.pop(session_id, None)
    return current, np.array(list(vectors.values()), dtype=float).reshape(-1, len(COMPONENTS))


def _robust_z(current, history):
    """Signed (value - median) / spread per component; 0 where there is no data."""
    z, medians = np.zeros(len(COMPONENTS)), np.zeros(len(COMPONENTS))
    for i, value in enumerate(current):
        past = history[:, i][~np.isnan(history[:, i])]
        if np.isnan(value) or len(past) < ANOMALY_MAD_MIN_NIGHTS:
            continue
        medians[i] = np.median(past)
        spread = 1.4826 * np.median(np.abs(past - medians[i]))   # MAD scaled to a std
        z[i] = (value - medians[i]) / max(spread, MIN_SPREAD)
    return z, medians


def _forest_flags(current, history):
    """True if an Isolation Forest finds the combination of scores unusual."""
    from sklearn.ensemble import IsolationForest

    medians = np.array([np.median(c[~np.isnan(c)]) if (~np.isnan(c)).any() else 0.0
                        for c in history.T])
    filled = np.where(np.isnan(history), medians, history)
    night = np.where(np.isnan(current), medians, current)
    model = IsolationForest(n_estimators=100, contamination=FOREST_RARITY, random_state=42)
    return model.fit(filled).predict([night])[0] == -1


def detect_anomaly(session_id, db_path):
    """
    Compare a night with every earlier one.

    Returns (is_anomaly, description), or (None, None) if the night has no score or
    there are fewer than ANOMALY_MAD_MIN_NIGHTS earlier nights.
    """
    current, history = _load_vectors(db_path, session_id)
    if current is None or len(history) < ANOMALY_MAD_MIN_NIGHTS:
        return None, None

    z, medians = _robust_z(current, history)
    worst = int(np.argmax(np.abs(z)))
    unusual = abs(z[worst]) > Z_LIMIT
    if not unusual and len(history) >= ANOMALY_MIN_NIGHTS:
        unusual = bool(_forest_flags(np.array(current), history))
    if not unusual:
        return False, NORMAL

    name = list(COMPONENTS.values())[worst]
    direction = "lower" if z[worst] < 0 else "higher"
    return True, (
        f"Unusual night: your {name} score ({current[worst]:.0f}) is far {direction} "
        f"than your typical {medians[worst]:.0f}."
    )
