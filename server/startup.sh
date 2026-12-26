#!/bin/bash
# Run every Basecamp service in this terminal; Ctrl-C stops them all.
# On the Pi use the systemd services instead (pi_setup.sh installs them).
set -u
cd "$(dirname "$0")/.." || exit 1

PYTHON=python3
[ -x venv/bin/python3 ] && PYTHON=venv/bin/python3

pids=()
stop() { trap - INT TERM; kill "${pids[@]}" 2>/dev/null; wait; }
trap 'stop; exit 0' INT TERM

for script in server/logger.py server/presence.py server/audio.py server/csi_ingest.py \
              server/sleepmode.py morning/app.py; do
    "$PYTHON" "$script" &
    pids+=($!)
done
echo "Started ${#pids[@]} services; logs are in logs/. Ctrl-C to stop."

# One service ending by itself is an error: stop the rest, so it does not go unnoticed
wait -n
echo "A service ended unexpectedly; stopping the others." >&2
stop
exit 1
