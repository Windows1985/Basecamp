"""
pipeline/staging.py — Three-class sleep stage classifier for Basecamp.

What it can and cannot do
─────────────────────────
This classifier outputs three classes: WAKE, DEEP, LIGHT_REM.

What it cannot do (without EEG):
  • N1 and N2 are physiologically indistinguishable from radio/acoustic signals;
    they are both reported as LIGHT_REM.
  • REM is estimated probabilistically within the LIGHT_REM class via breathing
    irregularity and snoring presence (probable_rem flag).  This is an
    approximation, not direct classification.

Design: two-phase hybrid
  Phase 1 — Heuristic classifier (always active, always explainable):
    Physics-grounded thresholds derived from published CSI sleep literature and
    this sensor stack's measured capabilities.  Reliable from night 1.

  Phase 2 — ML personalisation (activates after STAGING_MIN_NIGHTS_ML labelled
    nights):
    Random Forest trained on heuristic labels from prior sessions, using the
    signals around each window rather than the window alone.  It smooths and
    generalises the heuristic; it cannot be more correct than the heuristic,
    because it has never seen EEG ground truth (see ADR-010 for that plan).

Expected accuracy (population average, not personalised):
  WAKE      ~88 %   (clearest signal: elevated / irregular movement)
  DEEP      ~75 %   (most diagnostic: slow movement + slow regular breathing)
  LIGHT_REM ~65 %   (residual class)

This module outputs a sleep depth index, not clinical PSG staging.
"""

import os
import pickle
import sys
from bisect import bisect_left
from collections import Counter
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline.csi import load_csi_windows
from server import config
from server.config import (
    MOVEMENT_THRESHOLD_LOW,
    MOVEMENT_THRESHOLD_HIGH,
    DEEP_BREATHING_MIN,
    DEEP_BREATHING_MAX,
    REGULARITY_THRESHOLD_HIGH,
    REGULARITY_THRESHOLD_LOW,
    DEEP_RUN_MIN_WINDOWS,
    STAGING_MIN_NIGHTS_ML,
)
from server.daemon import setup_logging
from server.db import connect
from server.timeutil import to_unix

log = setup_logging("staging")

# ── Stage labels ───────────────────────────────────────────────────────────────
WAKE      = "WAKE"
DEEP      = "DEEP"
LIGHT_REM = "LIGHT_REM"

STAGE_ENCODE = {WAKE: 0, LIGHT_REM: 1, DEEP: 2}
AUDIO_ENCODE = {"silence": 0, "ambient": 1, "snore": 2}

WINDOW_S = 30.0
ONSET_WINDOWS = 10     # 5 minutes of continuous sleep
SUSTAINED_WAKE = 0.8   # share of the wake threshold that counts when it lasts

# Raise this when _build_ml_features changes; older saved models are then ignored
MODEL_VERSION = 2


def _model_path():
    return os.path.join(config.MODEL_DIR, "staging_model.pkl")


# ── Data loading ───────────────────────────────────────────────────────────────

def _load_windows(session_id, db_path):
    """
    Load and align all sensor data for a session into 30-second window dicts.
    Returns [] if insufficient data.
    """
    with connect(db_path) as conn:
        session = conn.execute(
            "SELECT bed_entry, bed_exit FROM sleep_sessions WHERE id=?", (session_id,),
        ).fetchone()
        if session is None or not session["bed_exit"]:
            return []
        bounds = (session["bed_entry"], session["bed_exit"])
        csi_rows = load_csi_windows(conn, *bounds)
        # Audio events share this table with presence NULL; they say nothing about presence
        radar_rows = conn.execute(
            "SELECT timestamp, presence, still_distance, moving_distance FROM radar_events "
            "WHERE timestamp >= ? AND timestamp <= ? AND presence IS NOT NULL ORDER BY timestamp",
            bounds,
        ).fetchall()
        audio_rows = conn.execute(
            "SELECT timestamp, tier FROM audio_chunks "
            "WHERE timestamp >= ? AND timestamp <= ? ORDER BY timestamp", bounds,
        ).fetchall()

    if not csi_rows:
        return []

    radar_t = [to_unix(r["timestamp"]) for r in radar_rows]
    audio_t = [to_unix(r["timestamp"]) for r in audio_rows]
    movement = np.nan_to_num(
        np.array([r["mp"] for r in csi_rows], dtype=float), nan=0.0)

    windows = []
    for i, row in enumerate(csi_rows):
        start = to_unix(row["timestamp"])
        end = start + WINDOW_S
        lo, hi = bisect_left(radar_t, start), bisect_left(radar_t, end)
        if hi > lo:
            # A single dropout must not decide the window: most readings win
            inside = radar_rows[lo:hi]
            presence = sum(r["presence"] for r in inside) * 2 >= len(inside)
            latest = inside[-1]
        else:
            latest = radar_rows[lo - 1] if lo else None
            presence = bool(latest["presence"]) if latest else True

        # The chunk whose start is closest to this window's, if it overlaps at all
        j = bisect_left(audio_t, start)
        near = min((k for k in (j - 1, j) if 0 <= k < len(audio_t)),
                   key=lambda k: abs(audio_t[k] - start), default=None)
        tier = "silence"
        if near is not None and abs(audio_t[near] - start) < WINDOW_S:
            tier = audio_rows[near]["tier"] or "silence"

        windows.append({
            "window_start": start,
            "window_end":   end,
            "br":           float("nan") if row["br"] is None else float(row["br"]),
            "mp":           float(movement[i]),
            "mp_smooth":    float(np.median(movement[max(0, i - 2):i + 3])),
            "presence":     bool(presence),
            "still_dist":   float(latest["still_distance"] or 0) if latest else 0.5,
            "moving_dist":  float(latest["moving_distance"] or 0) if latest else 0.0,
            "audio_tier":   tier,
        })
    return windows


# ── Personal thresholds ────────────────────────────────────────────────────────

def load_thresholds(db_path):
    """
    Return the active personal_thresholds row as a SimpleNamespace, or None if
    this database has not been calibrated yet.
    """
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT computed_at, movement_low, movement_high, "
            "       breathing_low, breathing_high, breathing_mean "
            "FROM personal_thresholds WHERE is_active = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return SimpleNamespace(**dict(row)) if row else None


# ── Heuristic ──────────────────────────────────────────────────────────────────

def _compute_regularity(br_array, idx, half_window=5):
    lo      = max(0, idx - half_window)
    hi      = min(len(br_array), idx + half_window + 1)
    segment = br_array[lo:hi]
    valid   = segment[~np.isnan(segment)]
    if len(valid) < 2:
        return 0.5
    return float(1.0 / (1.0 + np.var(valid)))


def _heuristic_single(w, regularity, thr=None):
    """Return (stage, probable_rem, deep_candidate).

    thr: SimpleNamespace from load_thresholds(), or None to use config constants.
    """
    mp = w["mp"]
    br = w["br"]

    mp_low  = thr.movement_low  if thr is not None else MOVEMENT_THRESHOLD_LOW
    mp_high = thr.movement_high if thr is not None else MOVEMENT_THRESHOLD_HIGH
    br_min  = thr.breathing_low  if thr is not None else DEEP_BREATHING_MIN
    br_max  = thr.breathing_high if thr is not None else DEEP_BREATHING_MAX

    # Step 1: presence check
    if not w["presence"] and mp < mp_low:
        return WAKE, False, False

    # Step 2: movement gate. Restless for minutes on end is awake at a lower level
    # than a single movement, which is often just turning over.
    if mp > mp_high or w.get("mp_smooth", 0.0) > SUSTAINED_WAKE * mp_high:
        return WAKE, False, False

    # Step 3: breathing validity
    if np.isnan(br) or br < 5.0 or br > 35.0:
        # Breathing unavailable — inconclusive for breathing-based rules.
        # Movement and audio tier rules still apply; do not force WAKE.
        probable_rem = w["audio_tier"] == "snore"
        return LIGHT_REM, probable_rem, False

    # Step 4: deep candidate (run enforcement applied by caller). Uses movement
    # smoothed over 2.5 min: one twitch does not end deep sleep.
    calm = w.get("mp_smooth", mp) < mp_low
    deep_candidate = (
        calm
        and br_min <= br <= br_max
        and regularity > REGULARITY_THRESHOLD_HIGH
        and w["audio_tier"] in ("silence", "ambient")
    )

    # Step 5: REM indicator
    probable_rem = (
        w["audio_tier"] == "snore"
        or (regularity < REGULARITY_THRESHOLD_LOW and calm)
    )

    return LIGHT_REM, probable_rem, deep_candidate


def _apply_deep_run(raw_stages, deep_candidates):
    stages = list(raw_stages)
    n      = len(stages)
    i      = 0
    while i < n:
        if deep_candidates[i]:
            j = i
            while j < n and deep_candidates[j]:
                j += 1
            if (j - i) >= DEEP_RUN_MIN_WINDOWS:
                for k in range(i, j):
                    stages[k] = DEEP
            i = j
        else:
            i += 1
    return stages


def _apply_smoothing(stages, k=5):
    n      = len(stages)
    result = list(stages)
    half   = k // 2
    for i in range(n):
        lo = max(0, i - half)
        hi = min(n, i + half + 1)
        result[i] = Counter(stages[lo:hi]).most_common(1)[0][0]
    return result


def _apply_min_duration(stages, probable_rem):
    stages       = list(stages)
    probable_rem = list(probable_rem)
    n            = len(stages)

    # Merge short WAKE bursts surrounded by sleep
    i = 0
    while i < n:
        if stages[i] == WAKE:
            j = i
            while j < n and stages[j] == WAKE:
                j += 1
            if (j - i) < 2:
                before = stages[i - 1] if i > 0 else None
                after  = stages[j]     if j < n else None
                if before in (DEEP, LIGHT_REM) and after in (DEEP, LIGHT_REM):
                    fill = after
                    for k in range(i, j):
                        stages[k] = fill
            i = j
        else:
            i += 1

    # Downgrade short DEEP bursts
    i = 0
    while i < n:
        if stages[i] == DEEP:
            j = i
            while j < n and stages[j] == DEEP:
                j += 1
            if (j - i) < DEEP_RUN_MIN_WINDOWS:
                for k in range(i, j):
                    stages[k]       = LIGHT_REM
                    probable_rem[k] = True
            i = j
        else:
            i += 1

    return stages, probable_rem


# ── ML layer ───────────────────────────────────────────────────────────────────

def _sleep_onset(stages):
    """
    Index of the first sleep that lasts ONSET_WINDOWS; without any, of the first sleep.

    Lying still for half a minute right after lights-out looks like sleep. Counting
    that as the onset gave a latency of 0 minutes on one night in five.
    """
    asleep = [s != WAKE for s in stages]
    for i in range(len(asleep) - ONSET_WINDOWS + 1):
        if all(asleep[i:i + ONSET_WINDOWS]):
            return i
    return asleep.index(True) if True in asleep else len(asleep)


def _build_ml_features(windows, sleep_onset_idx):
    """
    Signal features per window. The heuristic stage itself is left out: it is the
    training label, and a model given its own label just copies it.
    """
    n          = len(windows)
    mp_arr     = np.array([w["mp"] for w in windows])
    br_arr     = np.array([w["br"] for w in windows], dtype=float)
    total_dur  = max(1.0, windows[-1]["window_end"] - windows[0]["window_start"])

    X          = []

    for i, w in enumerate(windows):
        lo5 = max(0, i - 2)
        hi5 = min(n, i + 3)
        mp_roll  = mp_arr[lo5:hi5]
        br_roll  = br_arr[lo5:hi5]
        br_valid = br_roll[~np.isnan(br_roll)]

        reg          = _compute_regularity(br_arr, i)
        hour_of_nite = (w["window_start"] - windows[0]["window_start"]) / total_dur
        onset_hr     = max(0.0, i - sleep_onset_idx) * 30.0 / 3600.0

        feat = [
            w["mp"],
            float(w["br"]) if not np.isnan(w["br"]) else 14.0,
            reg,
            w["moving_dist"],
            float(AUDIO_ENCODE.get(w["audio_tier"], 1)),
            float(hour_of_nite),
            float(onset_hr),
            float(np.mean(mp_roll)),
            float(np.std(mp_roll)),
            float(np.mean(br_valid)) if len(br_valid) else 14.0,
            float(np.std(br_valid))  if len(br_valid) else 1.0,
            float(w["presence"]),
        ]
        X.append(feat)

    return np.array(X)


def _load_model():
    """The saved staging model, or None if missing, unreadable or outdated."""
    try:
        with open(_model_path(), "rb") as f:
            saved = pickle.load(f)
        if isinstance(saved, dict) and saved.get("version") == MODEL_VERSION:
            return saved["model"]
        log.info("Ignoring a staging model from an older version")
    except FileNotFoundError:
        pass
    except Exception as e:
        log.warning(f"Staging model unreadable: {e}")
    return None


def _apply_ml_layer(windows, heuristic_stages, db_path):
    """Blend ML predictions with heuristic. Returns (final, ml_labels, ml_conf, source)."""
    blank = [None] * len(windows)
    heuristic_only = (list(heuristic_stages), blank, blank, "heuristic")

    with connect(db_path) as conn:
        nights = conn.execute(
            "SELECT COUNT(DISTINCT session_id) FROM sleep_stages").fetchone()[0]
    model = _load_model() if nights >= STAGING_MIN_NIGHTS_ML else None
    if model is None:
        return heuristic_only

    onset = _sleep_onset(heuristic_stages)
    try:
        partial = model.predict_proba(_build_ml_features(windows, onset))
    except Exception as e:
        log.warning(f"Staging model failed, using the heuristic: {e}")
        return heuristic_only
    # A model that never saw a class has no column for it
    proba = np.zeros((len(windows), 3))
    proba[:, [int(c) for c in model.classes_]] = partial

    stages = [WAKE, LIGHT_REM, DEEP]
    heuristic_w = 0.40 if nights >= 30 else 0.60
    votes = (1.0 - heuristic_w) * proba
    votes[np.arange(len(windows)), [STAGE_ENCODE[s] for s in heuristic_stages]] += heuristic_w
    return (
        [stages[k] for k in votes.argmax(axis=1)],
        [stages[k] for k in proba.argmax(axis=1)],
        [float(p) for p in proba.max(axis=1)],
        "ml_weighted",
    )


# ── DB write ───────────────────────────────────────────────────────────────────

def _write_stages(session_id, windows, final_stages, heuristic_stages,
                  probable_rem, ml_stages, ml_conf, source, db_path):
    with connect(db_path) as conn:
        conn.execute("DELETE FROM sleep_stages WHERE session_id=?", (session_id,))
        rows = [
            (
                session_id,
                w["window_start"],
                w["window_end"],
                final_stages[i],
                int(probable_rem[i]),
                heuristic_stages[i],
                ml_stages[i] if ml_stages[i] else None,
                ml_conf[i]   if ml_conf[i]   is not None else None,
                source,
            )
            for i, w in enumerate(windows)
        ]
        conn.executemany(
            """
            INSERT INTO sleep_stages
              (session_id, window_start, window_end, stage, probable_rem,
               heuristic_stage, ml_stage, ml_confidence, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )


# ── Metrics ────────────────────────────────────────────────────────────────────

def _derive_metrics(windows, final_stages, probable_rem):
    n          = len(windows)
    WIN_MIN    = WINDOW_S / 60

    onset_idx  = _sleep_onset(final_stages)
    onset_t    = windows[onset_idx]["window_start"] if onset_idx < n else windows[-1]["window_end"]
    deep_cnt   = sum(1 for s in final_stages if s == DEEP)
    light_cnt  = sum(1 for s in final_stages if s == LIGHT_REM)
    wake_post  = sum(1 for i, s in enumerate(final_stages)
                     if s == WAKE and i > onset_idx)
    total_slp  = deep_cnt + light_cnt

    rem_cnt    = sum(1 for i, pr in enumerate(probable_rem)
                     if pr and final_stages[i] == LIGHT_REM)

    # Awakening count: distinct WAKE segments after sleep onset
    awakenings = 0
    in_wake    = False
    for i in range(onset_idx, n):
        if final_stages[i] == WAKE:
            if not in_wake:
                awakenings += 1
            in_wake = True
        else:
            in_wake = False

    # Longest DEEP run
    best_deep = cur = 0
    for s in final_stages:
        if s == DEEP:
            cur += 1
            best_deep = max(best_deep, cur)
        else:
            cur = 0

    return {
        "deep_sleep_minutes":          deep_cnt  * WIN_MIN,
        "light_rem_minutes":           light_cnt * WIN_MIN,
        "wake_minutes":                wake_post * WIN_MIN,
        "deep_sleep_proportion":       round(deep_cnt  / total_slp, 4) if total_slp else 0.0,
        # Share of sleep, like deep_sleep_proportion: that is what the 25 % target means
        "rem_proportion":              round(rem_cnt   / total_slp, 4) if total_slp else 0.0,
        "sleep_onset_window":          onset_idx,
        "sleep_onset_latency_minutes": round((onset_t - windows[0]["window_start"]) / 60, 2),
        "awakening_count":             awakenings,
        "longest_deep_block_minutes":  best_deep * WIN_MIN,
        "sleep_efficiency":            round(total_slp / n, 4) if n else 0.0,
    }


# ── Public API ─────────────────────────────────────────────────────────────────

def classify_session(session_id, db_path):
    """
    Classify all 30-second windows of a sleep session.
    Writes to sleep_stages table.  Returns dict of derived metrics (empty on failure).
    """
    thr = load_thresholds(db_path)
    if thr is not None:
        log.info(
            f"Using personal thresholds from {thr.computed_at}: "
            f"movement=[{thr.movement_low:.3f}, {thr.movement_high:.3f}]  "
            f"breathing=[{thr.breathing_low:.1f}, {thr.breathing_high:.1f}] BPM"
        )
    else:
        log.info("Using default thresholds (no personal calibration active)")

    windows = _load_windows(session_id, db_path)
    if not windows:
        return {}

    n      = len(windows)
    br_arr = np.array([w["br"] for w in windows], dtype=float)

    # Phase 1: heuristic
    raw_stages, deep_cands, prob_rem = [], [], []
    for i, w in enumerate(windows):
        reg  = _compute_regularity(br_arr, i)
        stg, pr, dc = _heuristic_single(w, reg, thr)
        raw_stages.append(stg)
        deep_cands.append(dc)
        prob_rem.append(pr)

    heuristic = _apply_deep_run(raw_stages, deep_cands)
    heuristic = _apply_smoothing(heuristic)
    heuristic, prob_rem = _apply_min_duration(heuristic, prob_rem)

    # Phase 2: ML blend
    final, ml_labels, ml_conf, source = _apply_ml_layer(
        windows, heuristic, db_path
    )

    # Restrict probable_rem to LIGHT_REM windows only
    for i in range(n):
        if final[i] != LIGHT_REM:
            prob_rem[i] = False

    _write_stages(session_id, windows, final, heuristic,
                  prob_rem, ml_labels, ml_conf, source, db_path)

    return _derive_metrics(windows, final, prob_rem)


def retrain_staging_model(db_path):
    """
    Train a Random Forest on historical heuristic stage labels.

    Training labels are heuristic results, not EEG ground truth.
    The model learns user-specific deviations from generic thresholds.
    Saves to data/staging_model.pkl.  Returns True on success.
    """
    try:
        from sklearn.ensemble import RandomForestClassifier
    except ImportError:
        return False

    with connect(db_path) as conn:
        labels = {}
        for r in conn.execute(
                "SELECT session_id, window_start, heuristic_stage FROM sleep_stages"):
            labels.setdefault(r["session_id"], {})[round(r["window_start"])] = r["heuristic_stage"]

    X_all, y_all = [], []
    for sid, by_time in labels.items():
        windows = [w for w in _load_windows(sid, db_path) if round(w["window_start"]) in by_time]
        if len(windows) < 10:
            continue
        stages = [by_time[round(w["window_start"])] for w in windows]
        onset = _sleep_onset(stages)
        X_all.extend(_build_ml_features(windows, onset))
        y_all.extend(STAGE_ENCODE.get(s, 1) for s in stages)

    if len(X_all) < 50:
        return False

    X_arr = np.array(X_all, dtype=float)
    y_arr = np.array(y_all)

    if len(np.unique(y_arr)) < 2:
        return False

    model = RandomForestClassifier(
        n_estimators=100, max_depth=8, random_state=42, class_weight="balanced"
    )
    model.fit(X_arr, y_arr)

    os.makedirs(config.MODEL_DIR, exist_ok=True)
    temporary = _model_path() + ".tmp"
    with open(temporary, "wb") as f:
        pickle.dump({"version": MODEL_VERSION, "model": model}, f)
    os.replace(temporary, _model_path())
    return True
