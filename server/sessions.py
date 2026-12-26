"""Sleep-session queries shared by the daemons and the web app."""
from server.timeutil import night_date, parse_ts, to_local


def link_evening_log(conn, session_id, bed_entry):
    """Attach that evening's log to a session, if one was filled in."""
    conn.execute(
        "UPDATE evening_log SET session_id=? WHERE date=? AND session_id IS NULL",
        (session_id, night_date(to_local(bed_entry))),
    )


def session_for_night(conn, date):
    """Id of the longest session whose bed entry falls in the night of `date`, or None."""
    rows = conn.execute(
        "SELECT id, bed_entry, duration_hours FROM sleep_sessions "
        "WHERE bed_entry >= date(?, '-1 day') AND bed_entry < date(?, '+3 day')",
        (date, date),
    ).fetchall()
    matches = [r for r in rows if night_date(to_local(r["bed_entry"])) == date]
    if not matches:
        return None
    return max(matches, key=lambda r: (r["duration_hours"] or 0, r["id"]))["id"]


def last_radar(conn, since, until=None, present_only=False):
    """
    Newest radar reading after `since` (UTC ISO) as (timestamp, present), or None.

    Rows without a presence value (audio events) are not radar readings.
    """
    sql = "SELECT timestamp, presence FROM radar_events WHERE timestamp >= ?"
    params = [since]
    if until:
        sql += " AND timestamp <= ?"
        params.append(until)
    sql += " AND presence = 1" if present_only else " AND presence IS NOT NULL"
    row = conn.execute(sql + " ORDER BY timestamp DESC, id DESC LIMIT 1", params).fetchone()
    return (row["timestamp"], bool(row["presence"])) if row else None


def absence_started(conn, bed_entry):
    """
    When the current unbroken absence began, as a UTC datetime.

    None if the newest reading says someone is in bed, or there are no readings.
    """
    newest = last_radar(conn, bed_entry)
    if newest is None or newest[1]:
        return None
    seen = last_radar(conn, bed_entry, present_only=True)
    row = conn.execute(
        "SELECT MIN(timestamp) AS ts FROM radar_events WHERE timestamp > ? AND presence = 0",
        (seen[0] if seen else bed_entry,),
    ).fetchone()
    return parse_ts(row["ts"])
