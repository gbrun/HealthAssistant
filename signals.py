#!/usr/bin/env python3
"""
signals — build a queryable time-series store from the records.

signals.db is a DERIVED CACHE: it is rebuilt from the Markdown+YAML records
(the source of truth) every run, so a schema change is just "rebuild", never a
migration. Right now it ingests the lab panel (current values + the trend-graph
history) and the InBody (composition + the embedded history series), and Garmin (daily sleep,
HRV, activity summary, body composition, and logged-workout aggregates, reconstructed
from the raw JSON cache that garmin_sync.py writes to data/garmin_raw/).

Tidy long format — one row per (metric, date):
  metric | date | value | unit | source | source_ref | confidence
This is the join target for the meds spine: `ask` can window a metric against a
medication's start_date. It's also BI-tool-ready (point Metabase/Grafana at it).

USAGE
=====
  python3 signals.py                 # rebuild signals.db from records, print summary
  python3 signals.py list            # list metrics + point counts
  python3 signals.py <metric>        # print one series (e.g. gama_gt, weight)
  python3 signals.py activities      # per-session view: workouts by type + recent
  python3 signals.py activities <type>   # filter (e.g. virtual_ride, strength_training)

TWO TABLES: `signals` (daily tidy time-series) + `activities` (one row per logged
workout, keyed by activityId — the per-session detail the daily aggregates can't hold).
Both are DERIVED: rebuilt from records + data/garmin_raw/ on every run.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RECORDS = ROOT / "data" / "records"
GARMIN_RAW = ROOT / "data" / "garmin_raw"
DB = ROOT / "data" / "signals.db"

# canonical names so a metric is one series across sources
ALIAS = {
    "peso": "weight",
    "massa_muscular": "skeletal_muscle_mass",
    "massa_muscular_esqueletica": "skeletal_muscle_mass",
    "pgc": "body_fat_pct",
    "percentual_gordura": "body_fat_pct",
    "massa_de_gordura": "fat_mass",
    "imc": "bmi",
    # lipid keys: panels up to 2025 used the *_colesterol form, 2026 the short one
    "ldl_colesterol": "ldl",
    "hdl_colesterol": "hdl",
    "nao_hdl_colesterol": "nao_hdl",
    "vldl_colesterol": "vldl",
}

FLOW = re.compile(
    r"name:\s*([a-z0-9_]+).*?value:\s*(-?\d+(?:\.\d+)?|null)"
    r"(?:.*?unit:\s*\"?([^,}\"]+?)\"?\s*[,}])?", re.I)
HIST_POINT = re.compile(r"date:\s*\"?([\d-]+)\"?,\s*value:\s*(-?\d+(?:\.\d+)?)")
INBODY_HIST = re.compile(
    r'date:\s*"?([\d-]+)"?,\s*peso:\s*([\d.]+),\s*massa_muscular:\s*([\d.]+),'
    r'\s*pgc:\s*([\d.]+)')


def canon(name: str) -> str:
    return ALIAS.get(name, name)


def frontmatter_date(text: str) -> str:
    m = re.search(r"^date:\s*(\S+)", text, re.M)
    return m.group(1) if m else "unknown"


def section(text: str, header: str) -> str:
    m = re.search(rf"## {re.escape(header)}\n(.*?)(?:\n## |\Z)", text, re.S)
    return m.group(1) if m else ""


def rows_from_lab(path: Path) -> list[tuple]:
    text = path.read_text(encoding="utf-8")
    d = frontmatter_date(text)
    ref = str(path.relative_to(ROOT))
    out = []
    # current values (tabular, high confidence)
    for m in FLOW.finditer(section(text, "Structured")):
        name, val, unit = m.group(1), m.group(2), (m.group(3) or "").strip()
        if val == "null":
            continue
        out.append((canon(name), d, float(val), unit or None, "lab", ref, 0.9))
    # trend-graph history (visual, lower confidence)
    metric = None
    for line in section(text, "History (from trend graphs)").splitlines():
        km = re.match(r"^  ([a-z0-9_]+):\s*$", line)
        if km:
            metric = canon(km.group(1))
            continue
        pm = HIST_POINT.search(line)
        if pm and metric:
            out.append((metric, pm.group(1), float(pm.group(2)), None,
                        "lab-graph", ref, 0.6))
    return out


def rows_from_inbody(path: Path) -> list[tuple]:
    text = path.read_text(encoding="utf-8")
    d = frontmatter_date(text)
    ref = str(path.relative_to(ROOT))
    struct = section(text, "Structured")
    out = []
    # current composition
    comp = re.search(r"composition:\n(.*?)(?:\n\w|\Z)", struct, re.S)
    if comp:
        for m in FLOW.finditer(comp.group(1)):
            name, val, unit = m.group(1), m.group(2), (m.group(3) or "").strip()
            if val == "null":
                continue
            out.append((canon(name), d, float(val), unit or None, "inbody", ref, 0.8))
    # embedded history series (weight / muscle / body-fat over time)
    for m in INBODY_HIST.finditer(struct):
        dt, peso, mm, pgc = m.groups()
        out.append(("weight", dt, float(peso), "kg", "inbody", ref, 0.8))
        out.append(("skeletal_muscle_mass", dt, float(mm), "kg", "inbody", ref, 0.8))
        out.append(("body_fat_pct", dt, float(pgc), "%", "inbody", ref, 0.8))
    return out


def rows_from_bioimpedance(path: Path) -> list[tuple]:
    """Non-InBody bioimpedance scans (e.g. the endocrinologist's Bioeasy X550).
    A DIFFERENT DEVICE from the InBody, so its readings go into their own
    device-prefixed series (bioeasy_weight, bioeasy_body_fat_pct, …) and never
    into the InBody series: cross-device bias would read as body change."""
    text = path.read_text(encoding="utf-8")
    d = frontmatter_date(text)
    ref = str(path.relative_to(ROOT))
    dev = re.search(r"^device_series:\s*([a-z0-9_]+)", text, re.M)
    prefix = (dev.group(1) if dev else "bioimpedance") + "_"
    out = []
    comp = re.search(r"composition:\n(.*?)(?:\n\w|\Z)", section(text, "Structured"), re.S)
    if comp:
        for m in FLOW.finditer(comp.group(1)):
            name, val, unit = m.group(1), m.group(2), (m.group(3) or "").strip()
            if val == "null":
                continue
            out.append((prefix + canon(name), d, float(val), unit or None,
                        prefix.rstrip("_"), ref, 0.75))
    return out


# ── Garmin ────────────────────────────────────────────────────────────────────
# Reconstructed from data/garmin_raw/<endpoint>/<date>.json (written by
# garmin_sync.py). The raw cache is the durable source of truth; this rebuilds the
# tidy rows from it, so a schema change here is just a re-run, never a migration.
#
# Confidence tiers: DEVICE-MEASURED quantities (steps, resting HR, scale weight)
# ~0.95; ALGORITHMIC ESTIMATES (sleep stages, HRV, stress, body-fat, body battery)
# ~0.85 — a triage hint for `ask`, not a calibrated probability.
_MEASURED, _ESTIMATE = 0.95, 0.85


def _num(x):
    """Coerce to float, or None for missing/non-numeric (so a row is skipped)."""
    if isinstance(x, bool) or x is None:
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _dig(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _emit(rows, metric, dt, raw, unit, ref, conf, scale=1.0):
    v = _num(raw)
    if v is not None and dt:
        rows.append((metric, dt, v * scale, unit, "garmin", ref, conf))


def rows_from_garmin() -> list[tuple]:
    rows: list[tuple] = []
    if not GARMIN_RAW.exists():
        return rows

    def load(subdir):
        for p in sorted((GARMIN_RAW / subdir).glob("*.json")):
            try:
                payload = json.loads(p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if payload is None:  # Garmin returns null for a day with no data
                continue
            yield p.stem, str(p.relative_to(ROOT)), payload

    # sleep — durations in SECONDS → hours; sleep score is 0-100
    for stem, ref, pl in load("sleep"):
        dto = pl.get("dailySleepDTO") or {}
        dt = dto.get("calendarDate") or stem
        H = 1 / 3600.0
        _emit(rows, "sleep_duration_h", dt, dto.get("sleepTimeSeconds"), "h", ref, _ESTIMATE, H)
        _emit(rows, "deep_sleep_h", dt, dto.get("deepSleepSeconds"), "h", ref, _ESTIMATE, H)
        _emit(rows, "light_sleep_h", dt, dto.get("lightSleepSeconds"), "h", ref, _ESTIMATE, H)
        _emit(rows, "rem_sleep_h", dt, dto.get("remSleepSeconds"), "h", ref, _ESTIMATE, H)
        _emit(rows, "awake_h", dt, dto.get("awakeSleepSeconds"), "h", ref, _ESTIMATE, H)
        _emit(rows, "sleep_score", dt, _dig(dto, "sleepScores", "overall", "value"),
              "points", ref, _ESTIMATE)

    # hrv — milliseconds
    for stem, ref, pl in load("hrv"):
        s = pl.get("hrvSummary") or {}
        dt = s.get("calendarDate") or stem
        _emit(rows, "hrv_last_night", dt, s.get("lastNightAvg"), "ms", ref, _ESTIMATE)
        _emit(rows, "hrv_weekly_avg", dt, s.get("weeklyAvg"), "ms", ref, _ESTIMATE)

    # daily activity summary
    for stem, ref, pl in load("summary"):
        dt = pl.get("calendarDate") or stem
        _emit(rows, "steps", dt, pl.get("totalSteps"), "count", ref, _MEASURED)
        _emit(rows, "resting_hr", dt, pl.get("restingHeartRate"), "bpm", ref, _MEASURED)
        _emit(rows, "floors_climbed", dt, pl.get("floorsAscended"), "count", ref, _MEASURED)
        _emit(rows, "active_calories", dt, pl.get("activeKilocalories"), "kcal", ref, _MEASURED)
        _emit(rows, "total_calories", dt, pl.get("totalKilocalories"), "kcal", ref, _MEASURED)
        _emit(rows, "stress_avg", dt, pl.get("averageStressLevel"), "level", ref, _ESTIMATE)
        _emit(rows, "moderate_intensity_min", dt, pl.get("moderateIntensityMinutes"),
              "min", ref, _MEASURED)
        _emit(rows, "vigorous_intensity_min", dt, pl.get("vigorousIntensityMinutes"),
              "min", ref, _MEASURED)
        _emit(rows, "body_battery_high", dt, pl.get("bodyBatteryHighestValue"),
              "level", ref, _ESTIMATE)
        _emit(rows, "body_battery_low", dt, pl.get("bodyBatteryLowestValue"),
              "level", ref, _ESTIMATE)

    # body composition — Garmin's consumer-scale BIOIMPEDANCE estimates (muscle,
    # bone, fat, water) are far noisier than the InBody, so we DELIBERATELY do not
    # promote them: InBody owns those series (a precision call — mixing them would
    # let a rough estimate outrank a lab-grade one). We keep only WEIGHT, which is a
    # direct scale reading (grams → kg — the creatine-style unit trap), accurate and
    # daily. The raw JSON still holds every dropped field, so re-promoting later is
    # a one-line change + rebuild — never a re-fetch.
    for stem, ref, pl in load("body"):
        for e in (pl.get("dateWeightList") or []):
            dt = e.get("calendarDate") or stem
            _emit(rows, "weight", dt, e.get("weight"), "kg", ref, _MEASURED, 1 / 1000.0)

    # activities — each day's JSON is a LIST of logged workouts. signals.db is a
    # daily tidy store, so a day's sessions fold into DAILY aggregates: count, total
    # duration/distance/calories, and the day's peak aerobic training effect. Units
    # verified on real payloads: duration is SECONDS, distance METERS, calories kcal
    # (same unit-trap check as grams→kg). A rest day caches as [] and contributes
    # nothing. Full per-session detail (type, HR, splits) stays in the raw JSON — a
    # per-session view is a later add, not a signals.db row.
    for stem, ref, pl in load("activities"):
        acts = pl if isinstance(pl, list) else []
        if not acts:
            continue
        dur_s = sum(_num(a.get("duration")) or 0 for a in acts)
        dist_m = sum(_num(a.get("distance")) or 0 for a in acts)
        cals = sum(_num(a.get("calories")) or 0 for a in acts)
        tes = [t for t in (_num(a.get("aerobicTrainingEffect")) for a in acts) if t]
        _emit(rows, "activity_count", stem, len(acts), "count", ref, _MEASURED)
        _emit(rows, "activity_duration_min", stem, dur_s, "min", ref, _MEASURED, 1 / 60.0)
        if dist_m:
            _emit(rows, "activity_distance_km", stem, dist_m, "km", ref, _MEASURED, 1 / 1000.0)
        if cals:
            _emit(rows, "activity_calories", stem, cals, "kcal", ref, _MEASURED)
        if tes:
            _emit(rows, "activity_training_effect", stem, max(tes), "TE", ref, _ESTIMATE)
    return rows


# ── Per-session view ────────────────────────────────────────────────────────────
# The `signals` table is DAILY-grain (PK metric,date,source) so it can only hold a
# day's workout AGGREGATES. The per-session detail — each logged workout, keyed by
# its stable activityId — lives in a second table, `activities`, rebuilt from the
# same raw JSON cache. Same derived-cache rule: a schema change here is a rebuild,
# never a migration. NB the type is Garmin's raw typeKey, kept faithful (e.g. the
# maintainer logs surfing as `open_water_swimming` — see memory; we don't rewrite it).
def _session_date(a: dict) -> str | None:
    s = a.get("startTimeLocal") or ""
    return s[:10] if len(s) >= 10 else None


def sessions_from_garmin() -> list[tuple]:
    """One row per logged workout. Units verified on real payloads: duration
    SECONDS→min, distance METERS→km, calories kcal, HR bpm, training-effect 0–5."""
    out: list[tuple] = []
    if not GARMIN_RAW.exists():
        return out
    for p in sorted((GARMIN_RAW / "activities").glob("*.json")):
        try:
            acts = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(acts, list):
            continue
        ref = str(p.relative_to(ROOT))
        for a in acts:
            aid = a.get("activityId")
            if aid is None:
                continue
            dur, dist = _num(a.get("duration")), _num(a.get("distance"))
            out.append((
                int(aid), _session_date(a) or p.stem, a.get("startTimeLocal"),
                _dig(a, "activityType", "typeKey"), a.get("activityName"),
                (dur / 60.0) if dur is not None else None,
                (dist / 1000.0) if dist is not None else None,
                _num(a.get("calories")), _num(a.get("averageHR")), _num(a.get("maxHR")),
                _num(a.get("aerobicTrainingEffect")), _num(a.get("anaerobicTrainingEffect")),
                ref,
            ))
    return out


def build() -> int:
    rows: list[tuple] = []
    for p in (RECORDS / "labs").rglob("*.md"):
        rows += rows_from_lab(p)
    for p in (RECORDS / "inbody").rglob("*.md"):
        rows += rows_from_inbody(p)
    for p in (RECORDS / "bioimpedance").rglob("*.md"):
        rows += rows_from_bioimpedance(p)
    rows += rows_from_garmin()
    sessions = sessions_from_garmin()

    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.executescript("""
        DROP TABLE IF EXISTS signals;
        CREATE TABLE signals (
          metric TEXT NOT NULL, date TEXT NOT NULL, value REAL,
          unit TEXT, source TEXT, source_ref TEXT, confidence REAL,
          PRIMARY KEY (metric, date, source)
        );
        CREATE INDEX idx_signals_metric_date ON signals(metric, date);
        DROP TABLE IF EXISTS activities;
        CREATE TABLE activities (
          activity_id INTEGER PRIMARY KEY, date TEXT NOT NULL, start_time TEXT,
          type TEXT, name TEXT, duration_min REAL, distance_km REAL, calories REAL,
          avg_hr REAL, max_hr REAL, aerobic_te REAL, anaerobic_te REAL, source_ref TEXT
        );
        CREATE INDEX idx_activities_date ON activities(date);
    """)
    con.executemany(
        "INSERT OR REPLACE INTO signals VALUES (?,?,?,?,?,?,?)", rows)
    con.executemany(
        "INSERT OR REPLACE INTO activities VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", sessions)
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    con.close()
    return n


def _con() -> sqlite3.Connection:
    if not DB.exists():
        build()
    return sqlite3.connect(DB)


def _collapse(rows: list[tuple]) -> dict:
    """rows: (date, value, unit, source, confidence) pre-sorted date, conf DESC.
    Keep one point per date — the highest-confidence source (rows[0] within a date)."""
    best: dict[str, tuple] = {}
    for dt, val, unit, source, conf in rows:
        if dt not in best:
            best[dt] = (val, unit, source, conf)
    return best


def load_series(metric: str) -> list[tuple]:
    """Public API (used by ask.py): one point per date, best source, ascending.
    Returns [(date, value, unit, source, confidence), …]."""
    con = _con()
    rows = con.execute(
        "SELECT date, value, unit, source, confidence FROM signals "
        "WHERE metric = ? ORDER BY date, confidence DESC", (metric,)).fetchall()
    con.close()
    best = _collapse(rows)
    return [(dt, *best[dt]) for dt in sorted(best)]


def all_metrics() -> list[str]:
    """Distinct metric names present in the store (for relevance matching)."""
    con = _con()
    rows = con.execute("SELECT DISTINCT metric FROM signals ORDER BY metric").fetchall()
    con.close()
    return [r[0] for r in rows]


def load_sessions(type_filter: str | None = None, since: str | None = None,
                  limit: int | None = None) -> list[tuple]:
    """Per-session rows from the `activities` table, most-recent first. Returns
    (date, start_time, type, name, duration_min, distance_km, calories,
    avg_hr, max_hr, aerobic_te). Empty list if the table isn't built yet."""
    con = _con()
    where, params = [], []
    if type_filter:
        where.append("type = ?"); params.append(type_filter)
    if since:
        where.append("date >= ?"); params.append(since)
    q = ("SELECT date, start_time, type, name, duration_min, distance_km, calories, "
         "avg_hr, max_hr, aerobic_te FROM activities")
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY date DESC, start_time DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    try:
        rows = con.execute(q, params).fetchall()
    except sqlite3.OperationalError:  # old DB built before the activities table
        rows = []
    con.close()
    return rows


def cmd_list() -> None:
    con = _con()
    rows = con.execute(
        "SELECT metric, COUNT(*), MIN(date), MAX(date) FROM signals "
        "GROUP BY metric ORDER BY COUNT(*) DESC, metric").fetchall()
    print(f"\n{len(rows)} metrics in signals.db:\n")
    multi = [r for r in rows if r[1] > 1]
    print("  — with history (>1 point):")
    for metric, c, lo, hi in multi:
        print(f"    {metric:24} {c} pts  {lo} … {hi}")
    print(f"  — single-point (current only): {len(rows) - len(multi)} metrics "
          "(grow as new panels arrive)")
    con.close()


def cmd_series(metric: str) -> None:
    pts = load_series(metric)
    if not pts:
        print(f"No series '{metric}'. Try `python3 signals.py list`.")
        return
    print(f"\n{metric} over time:")
    for dt, val, unit, source, conf in pts:
        # trim float noise: 5.333333 → 5.33, 7358.0 → 7358 (values are stored REAL)
        sval = f"{val:.2f}".rstrip("0").rstrip(".") if val is not None else ""
        print(f"  {dt}   {sval:>8}  {unit or '':6} [{source}"
              + (f", conf {conf}" if conf < 0.8 else "") + "]")


def cmd_activities(type_filter: str | None = None) -> None:
    """Per-session view: a by-type summary over all history + the recent sessions."""
    con = _con()
    try:
        tq = ("SELECT type, COUNT(*), SUM(duration_min), SUM(distance_km), "
              "MIN(date), MAX(date) FROM activities")
        params = []
        if type_filter:
            tq += " WHERE type = ?"; params = [type_filter]
        tq += " GROUP BY type ORDER BY SUM(duration_min) DESC"
        summ = con.execute(tq, params).fetchall()
    except sqlite3.OperationalError:
        con.close()
        print("No activities table yet — rebuild first: python3 signals.py")
        return
    con.close()
    if not summ:
        where = f" of type '{type_filter}'" if type_filter else ""
        print(f"No logged activities{where}. "
              "Sync: uv run python garmin_sync.py --days 90  →  python3 signals.py")
        return
    print("\nlogged workouts by type" + (f" ({type_filter})" if type_filter else "") + ":")
    for t, c, mins, km, lo, hi in summ:
        line = f"  {t or '?':22} {c:>3}×  {(mins or 0) / 60:6.1f} h"
        line += f"  {km:7.1f} km" if km else " " * 11
        print(line + f"   {lo} … {hi}")
    rows = load_sessions(type_filter=type_filter, limit=25)
    print(f"\nmost recent {len(rows)} sessions:")
    print(f"  {'date':10} {'type':20} {'dur':>5} {'dist':>6} {'kcal':>5} "
          f"{'aHR':>4} {'mHR':>4} {'aTE':>4}")
    for d, st, typ, name, dur, dist, cals, ahr, mhr, ate in rows:
        f = lambda v, p="{:.0f}": "" if v in (None, 0) else p.format(v)  # noqa: E731
        print(f"  {d:10} {(typ or '?'):20} {f(dur):>5} {f(dist,'{:.1f}'):>6} "
              f"{f(cals):>5} {f(ahr):>4} {f(mhr):>4} {f(ate,'{:.1f}'):>4}")


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] == "build":
        n = build()
        con = sqlite3.connect(DB)
        metrics = con.execute("SELECT COUNT(DISTINCT metric) FROM signals").fetchone()[0]
        nsess = con.execute("SELECT COUNT(*) FROM activities").fetchone()[0]
        con.close()
        print(f"Built signals.db → {n} points across {metrics} metrics; "
              f"{nsess} logged workouts ({DB.relative_to(ROOT)}, git-ignored).")
        print("Try: python3 signals.py list | signals.py gama_gt | signals.py activities")
    elif args[0] == "list":
        cmd_list()
    elif args[0] in ("activities", "sessions"):
        cmd_activities(args[1] if len(args) > 1 else None)
    else:
        cmd_series(args[0])


if __name__ == "__main__":
    main()
