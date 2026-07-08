---
name: garmin-catchup
description: >-
  Fetch Garmin Connect data to fill the gap since the last sync, then rebuild
  signals.db. Use when the user wants to update / refresh / catch up their Garmin
  health data (sleep, HRV, activity, weight, logged workouts). Optional arg: a
  number of days to force a wider backfill window (e.g. "/garmin-catchup 90").
model: haiku
---

# garmin-catchup

Bring the local Garmin cache and `signals.db` up to date. The gap-sizing is
deterministic and already lives in `garmin_sync.py --catch-up` (it reads the last
cached day and fetches forward to today) — your job is to run it, fold the results
in, and report. **Do not compute dates yourself and do not touch `signals.db`
directly**; always rebuild via `signals.py` (it's a derived cache — a direct write
would be dropped on the next rebuild).

Everything writes under `data/` (git-ignored). Sync is incremental + idempotent, so
re-running is safe.

## Steps

1. **Fetch the gap** — from the project root:
   ```bash
   uv run python garmin_sync.py --catch-up
   ```
   If the user passed a number as an argument (e.g. `90`), force a wider window
   instead, to backfill history:
   ```bash
   uv run python garmin_sync.py --days <N>
   ```

2. **Fold new days into signals.db** — only if step 1 reported `N fetched` with
   N > 0 (if it fetched 0, everything was already cached; skip the rebuild and say
   so):
   ```bash
   python3 signals.py
   ```
   This rebuilds both tables (`signals` daily series + `activities` per-session).

3. **Report** concisely: the date span synced, the `fetched / cached / failed`
   counts, and the new latest data point. A quick way to show the latest day:
   ```bash
   python3 signals.py steps | tail -1        # newest daily metric
   python3 signals.py activities | head -8   # workouts by type + recent sessions
   ```

## Handling the common snags

- **MFA / non-interactive stdin** ("Garmin is asking for a 2FA/MFA code, but stdin
  isn't a terminal"): the cached token expired. Tell the user to run it **once in a
  real terminal** to re-mint the token, then re-invoke this skill:
  `uv run python garmin_sync.py --catch-up` (via the `!` prefix so it runs in their
  session with a TTY). After that, syncs are unattended again.
- **`garminconnect is not installed`**: it's the one optional dep. Tell the user to
  run `uv sync --group garmin` once, then re-invoke.
- **A few `failed`** on individual endpoint/days is non-fatal (Garmin backfills
  overnight); the raw cache keeps everything else. Mention it but don't treat the
  run as broken. Re-running later (or `--refresh 3`) usually clears transient gaps.
- **Nothing fetched, up to date**: report that plainly; no rebuild needed.
