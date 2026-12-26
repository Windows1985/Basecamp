"""
Timestamp convention (ADR-013): the database stores naive ISO-8601 strings in
UTC. Convert to local time only when showing something to a person.
"""
from datetime import datetime, timedelta, timezone


def utcnow():
    """Current time as a naive UTC datetime."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_iso(dt=None):
    """Naive UTC ISO string for dt (default: now)."""
    return (dt or utcnow()).isoformat()


def parse_ts(value):
    """
    Parse a stored timestamp to a naive UTC datetime.

    Accepts a trailing 'Z' or an explicit offset. Returns None for None, empty or
    malformed input.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def to_local(value):
    """Stored UTC timestamp -> naive datetime in the machine's local zone."""
    dt = parse_ts(value)
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def local_to_utc(dt):
    """Naive local datetime -> naive UTC datetime."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def local_hhmm(value, default="--:--"):
    """Stored UTC timestamp -> 'HH:MM' local, for screens and notifications."""
    dt = to_local(value)
    return dt.strftime("%H:%M") if dt else default


def to_api(value):
    """Stored UTC timestamp -> ISO string with 'Z', so browsers convert it correctly."""
    dt = parse_ts(value)
    return dt.isoformat() + "Z" if dt else None


def night_date(local_dt=None):
    """
    Calendar date of the evening a local time belongs to.

    Noon to noon counts as one night, so 23:30 on the 5th and 00:40 on the 6th
    are both the night of the 5th.
    """
    return ((local_dt or datetime.now()) - timedelta(hours=12)).date().isoformat()


def to_unix(value):
    """Stored UTC timestamp -> Unix seconds."""
    dt = parse_ts(value)
    return dt.replace(tzinfo=timezone.utc).timestamp() if dt else None


def from_unix(seconds):
    """Unix seconds -> naive UTC datetime."""
    return datetime.fromtimestamp(seconds, timezone.utc).replace(tzinfo=None)
