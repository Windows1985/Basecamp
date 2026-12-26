"""
Master pipeline orchestrator — runs the full morning analysis in sequence.
Started by the sleep-mode daemon after bed exit.

    python pipeline/batch.py                # most recent finished session
    python pipeline/batch.py --session 3
    python pipeline/batch.py --all          # re-process every night, no notifications
"""
import argparse
import os
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server import config
from server.db import connect, get_latest_session_id, init_db
from server.timeutil import local_hhmm, utc_iso, utcnow

_PRUNE_BATCH = 50_000


def _step_calibrate(db_path):
    from pipeline.calibrate import calibration_due, compute_thresholds
    if not calibration_due(db_path):
        return "thresholds are up to date"
    thresholds = compute_thresholds(db_path)
    if thresholds is None:
        return "default thresholds (fewer than 7 nights)"
    return (f"thresholds updated from {thresholds.nights_used} nights: "
            f"movement [{thresholds.movement_low:.3f}, {thresholds.movement_high:.3f}], "
            f"breathing [{thresholds.breathing_low:.1f}, {thresholds.breathing_high:.1f}] BPM")


def _step_backup(db_path):
    """One backup a day, taken before anything is changed."""
    from server.backup import run_backup
    backups = Path(db_path).resolve().parent / "backups"
    if any(backups.glob(f"basecamp_{datetime.now():%Y%m%d}_*.db")):
        return "already done today"
    if not run_backup(db_path=db_path):
        raise RuntimeError("backup failed, see logs/backup.log")
    return "created"


def _step_retrain(db_path):
    from pipeline.staging import MODEL_VERSION, _load_model, retrain_staging_model
    with connect(db_path) as conn:
        nights = conn.execute(
            "SELECT COUNT(DISTINCT session_id) FROM sleep_stages").fetchone()[0]
    if nights < config.STAGING_MIN_NIGHTS_ML:
        return f"staging model needs {config.STAGING_MIN_NIGHTS_ML} nights, have {nights}"
    if nights % 7 and _load_model() is not None:
        return f"staging model v{MODEL_VERSION} is up to date"
    return ("staging model trained" if retrain_staging_model(db_path)
            else "not enough staged data for the staging model")


def _delete_old_rows(db_path, table, days):
    """Delete in slices: one huge DELETE would lock out the overnight daemons."""
    cutoff, deleted = utc_iso(utcnow() - timedelta(days=days)), 0
    while True:
        with connect(db_path) as conn:
            count = conn.execute(
                f"DELETE FROM {table} WHERE id IN "
                f"(SELECT id FROM {table} WHERE timestamp < ? LIMIT {_PRUNE_BATCH})", (cutoff,),
            ).rowcount
        deleted += count
        if count < _PRUNE_BATCH:
            return deleted


def _step_prune(db_path):
    """Drop raw data past its retention. Features, stages and scores are kept forever."""
    csi = _delete_old_rows(db_path, "csi_variance", config.CSI_RAW_RETENTION_DAYS)
    radar = _delete_old_rows(db_path, "radar_events", config.RADAR_RETENTION_DAYS)

    cutoff = utcnow() - timedelta(days=config.AUDIO_RETENTION_DAYS)
    files = 0
    for path in Path(config.AUDIO_DIR).glob("*"):
        try:
            if (path.suffix in (".opus", ".npz")
                    and path.stat().st_mtime < (datetime.now() - timedelta(
                        days=config.AUDIO_RETENTION_DAYS)).timestamp()):
                path.unlink()
                files += 1
        except OSError:
            pass
    with connect(db_path) as conn:
        conn.execute("UPDATE audio_chunks SET file_path = NULL "
                     "WHERE file_path IS NOT NULL AND timestamp < ?", (utc_iso(cutoff),))
    return f"removed {csi} raw CSI rows, {radar} radar rows, {files} audio files"


def _load_session(session_id, db_path):
    if session_id is None:
        session_id = get_latest_session_id(db_path, finished_only=True)
    if session_id is None:
        raise RuntimeError("No finished sleep sessions in the database")
    with connect(db_path) as conn:
        session = conn.execute(
            "SELECT id, bed_entry, bed_exit, duration_hours FROM sleep_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
    if session is None:
        raise RuntimeError(f"Session {session_id} not found")
    if session["bed_exit"] is None or session["duration_hours"] is None:
        raise RuntimeError(f"Session {session_id} is still being recorded")
    if session["duration_hours"] < config.MIN_SLEEP_HOURS:
        raise RuntimeError(
            f"Session {session_id} lasted {session['duration_hours']:.1f}h, below the "
            f"{config.MIN_SLEEP_HOURS}h minimum")
    return session


def _show(value, spec):
    return "n/a" if value is None else format(value, spec)


def run_pipeline(session_id=None, db_path=None, notify=True, maintenance=True):
    """
    Run the full morning pipeline for a sleep session.

    session_id  : int or None (defaults to the most recent finished session)
    db_path     : path to SQLite database
    notify      : push the report to the phone
    maintenance : also back up, retrain and prune old raw data

    A failing step is recorded and the rest still runs.
    Returns a summary dict with step results and any errors encountered.
    """
    db_path = db_path or config.DB_PATH
    init_db(db_path)

    summary = {
        "session_id":         None,
        "features":           None,
        "staging":            None,
        "scores":             None,
        "positives":          [],
        "negatives":          [],
        "persistent_factors": [],
        "anomaly":            None,
        "report":             None,
        "errors":             [],
    }

    def step(name, function):
        """Run one step; print its message, or record the error."""
        try:
            print(f"[{name}] {function()}")
        except Exception as e:
            summary["errors"].append(f"{name}: {e}")
            print(f"[{name}] FAILED: {e}")
            traceback.print_exc()

    try:
        session = _load_session(session_id, db_path)
    except Exception as e:
        summary["errors"].append(f"session: {e}")
        print(f"[session] FAILED: {e}")
        return summary
    session_id = summary["session_id"] = session["id"]
    print(f"[session] {session_id}: {local_hhmm(session['bed_entry'])} to "
          f"{local_hhmm(session['bed_exit'])} ({session['duration_hours']:.1f}h)")

    def features():
        from pipeline.features import extract_features
        f = summary["features"] = extract_features(session_id, db_path)
        return (f"breathing {_show(f['mean_breathing_rate'], '.1f')} BPM, "
                f"peak CO2 {_show(f['peak_co2'], '.0f')} ppm, "
                f"snoring {_show(f['snoring_duration_minutes'], '.0f')} min")

    def staging():
        from pipeline.features import STAGING_KEYS, save_features
        from pipeline.staging import classify_session
        result = classify_session(session_id, db_path)
        if result:
            summary["staging"] = result
            if summary["features"] is not None:
                summary["features"].update({k: result[k] for k in STAGING_KEYS})
                # Until now this was the time in bed
                summary["features"]["total_sleep_duration_hours"] *= result["sleep_efficiency"]
        if summary["features"] is not None:
            save_features(session_id, summary["features"], db_path)
        if not result:
            return "skipped (no CSI data)"
        return (f"deep {result['deep_sleep_proportion']:.0%}, "
                f"REM ~{result['rem_proportion']:.0%}, "
                f"{result['awakening_count']} awakenings, "
                f"asleep after {result['sleep_onset_latency_minutes']:.0f} min")

    def scoring():
        from pipeline.score import calculate_recovery_score
        if summary["features"] is None:
            raise RuntimeError("no features")
        s = summary["scores"] = calculate_recovery_score(
            summary["features"], session_id, db_path)
        return (f"{_show(s['total_score'], '.1f')}/100 "
                f"(architecture {_show(s['architecture_score'], '.0f')}, "
                f"continuity {_show(s['continuity_score'], '.0f')}, "
                f"breathing {_show(s['breathing_score'], '.0f')}, "
                f"environment {_show(s['environment_score'], '.0f')})")

    def attribution():
        from pipeline.attribution import generate_attribution
        if summary["scores"] is None:
            raise RuntimeError("no scores")
        positives, negatives, persistent = generate_attribution(
            session_id, summary["features"], summary["scores"], db_path)
        summary.update(positives=positives, negatives=negatives, persistent_factors=persistent)
        return (f"{len(positives)} positive, {len(negatives)} negative, "
                f"{len(persistent)} persistent trend(s)")

    def anomaly():
        from pipeline.anomaly import detect_anomaly
        is_anomaly, description = detect_anomaly(session_id, db_path)
        summary["anomaly"] = {"is_anomaly": is_anomaly, "description": description}
        return description or "skipped (needs 7 earlier nights)"

    def report():
        from pipeline.report import generate_report
        if summary["scores"] is None:
            raise RuntimeError("no scores")
        summary["report"] = generate_report(session_id, db_path, send=notify)
        return "sent" if notify else "built"

    def status():
        value = "COMPLETE" if summary["scores"] else "FAILED"
        with connect(db_path) as conn:
            conn.execute("UPDATE sleep_sessions SET status=? WHERE id=?", (value, session_id))
        return value

    if maintenance:
        step("backup", lambda: _step_backup(db_path))
    step("calibrate", lambda: _step_calibrate(db_path))
    step("features", features)
    step("staging", staging)
    step("score", scoring)
    step("attribution", attribution)
    step("anomaly", anomaly)
    step("report", report)
    step("status", status)
    if maintenance:
        step("retrain", lambda: _step_retrain(db_path))
        step("prune", lambda: _step_prune(db_path))

    if summary["errors"]:
        print(f"Completed with {len(summary['errors'])} error(s): " + "; ".join(summary["errors"]))
    else:
        print("Pipeline completed successfully.")
    return summary


def reprocess_all(db_path):
    """Run every finished night again, oldest first. Returns the number that failed."""
    init_db(db_path)
    with connect(db_path) as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM sleep_sessions WHERE duration_hours >= ? ORDER BY bed_entry",
            (config.MIN_SLEEP_HOURS,))]
    failed = 0
    for session_id in ids:
        summary = run_pipeline(session_id, db_path, notify=False, maintenance=False)
        failed += summary["scores"] is None
    print(f"Re-processed {len(ids)} nights, {failed} without a score")
    return failed


def main():
    parser = argparse.ArgumentParser(description="Run the Basecamp morning pipeline")
    parser.add_argument("--session", type=int, default=None, help="Session ID")
    parser.add_argument("--db", default=None, help="Database path")
    parser.add_argument("--all", action="store_true",
                        help="re-process every stored night without notifications")
    parser.add_argument("--no-notify", action="store_true", help="do not push the report")
    args = parser.parse_args()

    if args.all:
        return 1 if reprocess_all(args.db or config.DB_PATH) else 0
    summary = run_pipeline(args.session, args.db, notify=not args.no_notify)
    return 0 if summary["scores"] else 1


if __name__ == "__main__":
    sys.exit(main())
