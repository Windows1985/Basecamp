"""
ntfy client used by every part of Basecamp. Standard library only, so the crash
notifier still works when the virtualenv is broken.

Messages go to the server root as JSON (ntfy's JSON API). HTTP headers can only
carry Latin-1, which is why titles used to be dropped when they held a dash.
"""
import json
import logging
import urllib.request

from server import config

log = logging.getLogger("notify")

DEFAULT_TOPIC = "basecamp-recovery"
_PRIORITY = {"min": 1, "low": 2, "default": 3, "high": 4, "max": 5}
_warned_topic = False


def enabled():
    """Mock data must not reach a real phone, so 'auto' means real hardware only."""
    if not config.NTFY_TOPIC or not config.NTFY_SERVER:
        return False
    if config.NTFY_ENABLED is None:
        return not config.MOCK_HARDWARE
    return bool(config.NTFY_ENABLED)


def push(title, message, tags=(), priority="default", click=None, timeout=10):
    """Send one notification. Returns True on success; never raises."""
    global _warned_topic
    if not enabled():
        log.debug("ntfy disabled, not sending: %s", title)
        return False
    if config.NTFY_TOPIC == DEFAULT_TOPIC and not _warned_topic:
        _warned_topic = True
        log.warning(
            "NTFY_TOPIC is the shared default '%s'; anyone can read it. "
            "Set BASECAMP_NTFY_TOPIC in basecamp.env.", DEFAULT_TOPIC,
        )

    payload = {
        "topic": config.NTFY_TOPIC,
        "title": title,
        "message": message,
        "priority": _PRIORITY.get(priority, 3),
        "tags": list(tags),
    }
    if click:
        payload["click"] = click
    try:
        request = urllib.request.Request(
            config.NTFY_SERVER,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status < 300
    except Exception as e:
        log.warning("ntfy push failed: %s", e)
        return False


def app_link(path="/"):
    """Absolute link into the web app, or None when APP_BASE_URL is unset."""
    return config.APP_BASE_URL.rstrip("/") + path if config.APP_BASE_URL else None
