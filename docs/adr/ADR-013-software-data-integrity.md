# ADR-013: Session ownership, missing data, and time

## Context
Reviewing the software before the first real night showed that several modules made different assumptions about the same thing. Two daemons both created sleep sessions. Failed sensors were replaced by typical values, which then counted towards the score. Some timestamps were local and some UTC. Each of these gives a believable but wrong morning report, which is worse than no report.

## Decision

**One owner per night.** `server/sleepmode.py` starts and ends sessions and fires the batch. `server/presence.py` only records radar readings, and takes over session handling when sleep mode has no recent heartbeat. An unfinished night is resumed after a restart, and ends at the time the bed emptied, not the time that was noticed.

**Missing means missing.** With real hardware, nothing writes made-up readings. An unmeasured value is NULL in the database and None in Python. The score is computed over the components that were measured. Below half of the total weight there is no score.

**UTC in storage, local time for display.** All timestamps are UTC, written by `server/timeutil.py`. The API adds a `Z`. A night is named after the local date 12 hours before the moment in question, so 23:00 and 02:00 belong to the same night.

**Raw signals expire, results do not.** Audio and 20 Hz CSI are kept for 7 days and radar for 60. Features, stages and scores are kept forever and backed up daily. The backup leaves out raw CSI, which is about 1.1 million rows a night.

**Settings live outside the code.** Every constant in `server/config.py` can be overridden in `basecamp.env`, so the notification topic and passwords stay out of git and an update does not overwrite them.

**One password for the web app.** Other devices give `APP_PASSWORD` (HTTP basic auth), which `pi_setup.sh` generates; without the setting there is no login. The app is one process on a home network, sends no CORS headers, and also serves the built dashboard. The password travels unencrypted, so the port must not be forwarded to the internet.

## Consequences
- Nights with a broken sensor score on less evidence. The dashboard shows a dash for what was not measured.
- A database written by an earlier version holds local timestamps. No real data existed when this changed, so there is no conversion.
- Thresholds or formulas can change later: `python pipeline/batch.py --all` recomputes every stored night, using raw data where it still exists.
