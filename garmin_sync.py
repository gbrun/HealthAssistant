#!/usr/bin/env python3
"""
garmin_sync — pull Garmin Connect signals and cache every raw response to disk.

This script does ONE job: fetch and cache. It never touches signals.db. Parsing
the cached JSON into the signal store is signals.py's job (`rows_from_garmin`).
That split is deliberate and load-bearing:

    Garmin (fragile, reverse-engineered)  ──►  data/garmin_raw/*.json  (durable)
                                                       │
                                          signals.py rebuilds from here

signals.db is a DERIVED CACHE, rebuilt from source of truth on every run. If this
script wrote rows straight into it, the next `python3 signals.py` would DROP them.
So the raw JSON cache IS the source of truth for Garmin — "fragile-to-fetch,
durable-once-fetched" (design Premise 4). A library breakage costs new syncs until
it's patched, never a byte of accumulated history.

PRIVACY / RUNTIME-ARTIFACTS INVARIANT
=====================================
Everything this script writes lands under data/ (git-ignored):
  - raw responses ....... data/garmin_raw/<endpoint>/<YYYY-MM-DD>.json
  - auth tokens ......... data/.garmin_tokens/   (NOT ~/.garminconnect — keeps the
                          single `data/`-ignore line a real guarantee)
No Garmin data or credential ever escapes data/.

v1 SIGNAL SET (design Open Questions — "bound it")
==================================================
  sleep      get_sleep_data          duration + stages + sleep score
  hrv        get_hrv_data            last-night & weekly HRV, status
  summary    get_user_summary        steps, calories, resting HR, stress, floors, IM
  body       get_body_composition    weight, BMI, body-fat %, muscle mass  (grams!)
  activities get_activities_by_date  per-day list of logged workouts (→ daily
                                     training-volume aggregates in signals.db)
Everything else Garmin exposes (130+ methods) is a later add — the raw cache means
new metrics can be backfilled from re-fetched days without disturbing what's here.

DEPENDENCY (the one non-stdlib piece in this project)
=====================================================
Needs `garminconnect` (garth-based 0.2.x), isolated in a uv dependency-group so the
core live path stays stdlib-only:  `uv sync --group garmin`. Run this script inside
the venv (`uv run python garmin_sync.py …`). First login is INTERACTIVE (Garmin
2FA): you enter an emailed/authenticator MFA code once; the token is cached and
subsequent syncs run unattended until it expires.

USAGE (inside the uv venv)
==========================
  uv run python garmin_sync.py --catch-up      # fill the gap since the last sync
  uv run python garmin_sync.py                 # sync missing days in the last 30
  uv run python garmin_sync.py --days 90       # widen the window (backfill)
  uv run python garmin_sync.py --since 2026-01-01
  uv run python garmin_sync.py --date 2026-07-06    # one specific day
  uv run python garmin_sync.py --refresh 3     # also re-fetch the last 3 days
                                               #   (today's numbers settle overnight)
  uv run python garmin_sync.py --force         # re-fetch even already-cached days

Credentials: GARMIN_EMAIL / GARMIN_PASSWORD env vars, else interactive prompt.
After a sync, run `python3 signals.py` to fold the new days into signals.db.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "data" / "garmin_raw"
TOKENS = ROOT / "data" / ".garmin_tokens"

# (subdir, method name, call kind). "cdate" → method(date); "range" → method(date,
# date). Keep this list SMALL and explicit — it's the v1 signal set, and every
# entry is one API round-trip per day.
ENDPOINTS = [
    ("sleep", "get_sleep_data", "cdate"),
    ("hrv", "get_hrv_data", "cdate"),
    ("summary", "get_user_summary", "cdate"),
    ("body", "get_body_composition", "range"),
    # Per-activity: get_activities_by_date(day, day) returns a LIST of that day's
    # logged workouts (each a rich summary: type, duration, distance, HR, calories,
    # training effect). Fits the "range" call kind. A rest day caches as [] — which
    # records "checked, none" so it won't re-fetch. Full per-session detail lives in
    # this raw JSON; signals.py folds it into DAILY training-volume aggregates.
    ("activities", "get_activities_by_date", "range"),
]

PAUSE = 0.6  # seconds between calls — be a polite client of a service we don't own


def load_dotenv() -> None:
    """Load a git-ignored .env (KEY=VALUE lines) into os.environ, no override.

    Stdlib-only on purpose — no python-dotenv dependency. Real shell env vars win
    over the file (so `export GARMIN_EMAIL=…` still overrides). The design's
    "Secrets handling" note: Garmin creds live outside git, in .env.
    """
    envf = ROOT / ".env"
    if not envf.exists():
        return
    for line in envf.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def daterange(start: date, end: date):
    """Inclusive, oldest-first."""
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def last_cached_date() -> date | None:
    """Newest day already cached across every endpoint dir (the durable source of
    truth). Used by --catch-up to size the fetch window from the actual gap."""
    dates: list[date] = []
    if RAW.exists():
        for sub in RAW.iterdir():
            if not sub.is_dir():
                continue
            for f in sub.glob("*.json"):
                try:
                    dates.append(date.fromisoformat(f.stem))
                except ValueError:
                    continue  # non-date filename → ignore
    return max(dates) if dates else None


def resolve_dates(args) -> list[date]:
    today = date.today()
    if args.date:
        return [date.fromisoformat(args.date)]
    if args.catch_up:
        last = last_cached_date()
        # Anchor on the last cached day (re-fetched too, so its settling numbers
        # update) and fill forward to today. No cache at all → fall back to --days.
        start = last if last is not None else today - timedelta(days=args.days - 1)
    elif args.since:
        start = date.fromisoformat(args.since)
    else:
        start = today - timedelta(days=args.days - 1)
    return list(daterange(start, today))


def login():
    """Resume from cached tokens, or do a full (MFA-prompting) login and cache.

    Imported lazily so `--help` and the rest of the project work without the
    optional dependency installed.
    """
    try:
        from garminconnect import Garmin
    except ImportError:
        sys.exit(
            "garminconnect is not installed (the one optional dependency).\n"
            "  uv sync --group garmin      # then: uv run python garmin_sync.py …\n"
            "It's kept out of the core so the rest of the tool stays stdlib-only.")

    load_dotenv()
    TOKENS.mkdir(parents=True, exist_ok=True)
    tokenstore = str(TOKENS)

    # Fast path: reuse cached tokens, no network login, no creds, no MFA. Once the
    # first login below mints a token, every later sync takes this branch.
    try:
        g = Garmin()
        g.login(tokenstore)
        return g
    except Exception:
        pass  # no/expired token → fall through to a fresh login

    interactive = sys.stdin.isatty()
    email = os.environ.get("GARMIN_EMAIL") or (input("Garmin email: ").strip()
                                               if interactive else None)
    password = os.environ.get("GARMIN_PASSWORD") or (getpass.getpass("Garmin password: ")
                                                     if interactive else None)
    if not email or not password:
        sys.exit(
            "No cached Garmin token and no credentials. Put them in a .env at the\n"
            "project root (git-ignored — see .env.example):\n"
            "  GARMIN_EMAIL=you@example.com\n"
            "  GARMIN_PASSWORD=your-password\n"
            "If your account has 2FA, run the first login in a REAL terminal (the MFA\n"
            "code needs an interactive prompt):  uv run python garmin_sync.py --days 90")

    def prompt_mfa() -> str:
        # MFA is only asked on the first login of a 2FA account. Under the `!`
        # prefix / a captured shell there's no TTY to type it into — say so plainly
        # instead of dying on EOFError.
        if not interactive:
            sys.exit(
                "\nGarmin is asking for a 2FA/MFA code, but stdin isn't a terminal\n"
                "(you're likely under the `!` prefix). Run this ONCE in a normal\n"
                "terminal to enter the code and cache the token:\n"
                "  uv run python garmin_sync.py --days 90\n"
                "After that, syncs resume from the cached token with no prompt.")
        return input("MFA code (from email/authenticator): ").strip()

    g = Garmin(email=email, password=password, prompt_mfa=prompt_mfa)
    g.login()
    g.garth.dump(tokenstore)  # cache tokens under data/ for unattended re-syncs
    print(f"Logged in; tokens cached at {TOKENS.relative_to(ROOT)}/ (git-ignored).")
    return g


def fetch_one(g, method: str, kind: str, cdate: str):
    call = getattr(g, method)
    return call(cdate, cdate) if kind == "range" else call(cdate)


def sync(args) -> None:
    dates = resolve_dates(args)
    # Days recent enough that their numbers may still be settling get re-fetched
    # even if already cached (Garmin backfills sleep/stress overnight).
    refresh_floor = date.today() - timedelta(days=args.refresh) if args.refresh else None

    g = None  # lazy: only log in if there's actually something to fetch
    fetched = skipped = failed = 0

    for d in dates:
        cdate = d.isoformat()
        for subdir, method, kind in ENDPOINTS:
            out = RAW / subdir / f"{cdate}.json"
            stale = refresh_floor is not None and d >= refresh_floor
            if out.exists() and not args.force and not stale:
                skipped += 1
                continue
            if g is None:
                g = login()
            try:
                payload = fetch_one(g, method, kind, cdate)
            except Exception as e:  # one bad day/endpoint must not sink the run
                failed += 1
                print(f"  ! {subdir} {cdate}: {type(e).__name__}: {e}", file=sys.stderr)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload, indent=2, ensure_ascii=False),
                           encoding="utf-8")
            fetched += 1
            time.sleep(PAUSE)

    span = f"{dates[0].isoformat()} … {dates[-1].isoformat()}" if dates else "(none)"
    print(f"\nGarmin sync {span}: {fetched} fetched, {skipped} cached, {failed} failed.")
    print(f"Raw JSON under {RAW.relative_to(ROOT)}/ (git-ignored, source of truth).")
    if fetched:
        print("Next: python3 signals.py   # fold these days into signals.db")


def main() -> None:
    p = argparse.ArgumentParser(
        description="Fetch Garmin Connect signals and cache raw JSON under data/.")
    p.add_argument("--catch-up", action="store_true",
                   help="fill the gap: sync from the last cached day through today "
                        "(window sized from the actual gap; falls back to --days if "
                        "nothing is cached yet)")
    p.add_argument("--days", type=int, default=30,
                   help="sync the last N days (default 30)")
    p.add_argument("--since", metavar="YYYY-MM-DD",
                   help="sync from this date through today (overrides --days)")
    p.add_argument("--date", metavar="YYYY-MM-DD",
                   help="sync a single day only")
    p.add_argument("--refresh", type=int, default=1, metavar="N",
                   help="re-fetch the last N days even if cached (default 1; "
                        "today's numbers settle overnight)")
    p.add_argument("--force", action="store_true",
                   help="re-fetch every day in the window, ignoring the cache")
    sync(p.parse_args())


if __name__ == "__main__":
    main()
