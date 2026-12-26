# ADR-004: Bed exit trigger vs fixed time batch job

## Context
The morning batch job needs a trigger. The options are a fixed time (e.g. 7am) or a dynamic trigger based on detected wake time.

## Options considered
- Fixed 7am cron job
- Bed exit detected by radar triggers batch

## Decision
Radar-based bed exit trigger. Batch fires when radar detects bed exit after a minimum 4-hour sleep duration.

## Reasoning
A fixed time does not account for variable wake times. If I sleep until 9am, a 7am batch job runs on incomplete data. If I wake at 6am, I have to wait an hour for the report. The radar already runs overnight for presence detection, so bed exit is a zero-cost signal. The 4-hour minimum prevents bathroom trips at 3am from triggering the batch.

## Consequences
Requires the presence watcher daemon to remain running overnight. Adds a duration check before firing the trigger.

**Update:** The trigger now belongs to `server/sleepmode.py`; see ADR-013. A missed bed exit no longer needs a manual run: the night can be ended on the touchscreen, and a recording older than `MAX_SESSION_HOURS` is closed by itself.
