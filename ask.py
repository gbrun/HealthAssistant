#!/usr/bin/env python3
"""
ask — assemble the relevant reviewed records into a bounded, cited slice.

This is the retrieval/assembly half of `ask` — the part the design calls "the
actual hard part." It does NOT call an LLM (you have no API key yet): it gathers
the slice, prints a transparent manifest of exactly what it pulled, and writes
the assembled context to data/.ask-slice.md for an LLM to answer from. On the
subscription, that LLM is Claude Code.

SAFETY CONTRACT (enforced here)
  • only records with needs_review: false are eligible (unreviewed = invisible)
  • every record carries a citation id (its path); the answer must cite them
  • the manifest shows what was pulled AND the date coverage, so a mis-parsed
    slice or a stale gap is visible before you trust any answer

SLICE ASSEMBLY
==============
  question ──► parse (optional) date window + type hints
             ► pull reviewed records that match (default: all — 5 records fits
               any context window; add a classifier only when you measurably
               overflow, not before)
             ► build slice: one cited block per record (structured YAML)
             ► manifest: records, dates, token estimate, coverage
             ► write data/.ask-slice.md  → hand to the LLM

USAGE
=====
  python3 ask.py "how have my liver enzymes changed over time?"
  python3 ask.py --explain "..."   # manifest only (what WOULD be sent), no body
"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

import signals  # sibling module: the derived time-series store (signals.db)

ROOT = Path(__file__).resolve().parent
RECORDS = ROOT / "data" / "records"
PROFILE = ROOT / "data" / "profile.md"  # static personal reference (singleton)
SLICE_OUT = ROOT / "data" / ".ask-slice.md"
DEFAULT_WINDOW_DAYS = 90  # design default when a question names no window (unused at this scale)

TYPE_HINTS = {
    "lab_panel": ("blood", "lab", "cholesterol", "colesterol", "glucose", "glicose",
                  "psa", "testosterone", "testosterona", "thyroid", "tireoide", "tsh",
                  "enzyme", "enzima", "liver", "fígado", "figado", "ggt", "kidney function",
                  "creatinine", "creatinina", "hemoglobin", "hemoglobina", "ferritin",
                  "ferritina", "vitamin", "vitamina", "hba1c", "diabetes"),
    "imaging_report": ("scan", "ct", "tomografia", "ultrasound", "ultrassom",
                       "ultrassonografia", "kidney", "rim", "cyst", "cisto", "prostate",
                       "próstata", "prostata", "coronary", "coronária", "coronaria",
                       "heart", "coração", "coracao", "liver", "fígado", "figado",
                       "gallbladder", "vesícula", "vesicula", "imaging"),
    "inbody_scan": ("weight", "peso", "body fat", "gordura", "muscle", "músculo",
                    "musculo", "bmi", "imc", "composition", "composição", "inbody",
                    "visceral"),
    "bioimpedance_scan": ("weight", "peso", "body fat", "gordura", "muscle", "músculo",
                          "musculo", "bmi", "imc", "composition", "composição",
                          "bioimpedância", "bioimpedancia", "bioeasy", "visceral"),
}

# Which SIGNAL series a question implicates. Metric names in signals.db are the raw
# analyte names (pt-BR labs: gama_gt, tgo_ast, …) or Garmin keys (sleep_duration_h,
# hrv_last_night, …) — a natural question won't say "gama_gt". So we map bilingual
# (EN/pt-BR) semantic terms → metric-name substrings, matched against the live metric
# list from signals.py. This mirrors TYPE_HINTS but for the dense numeric store; it is
# transparent and debuggable by design (no embeddings — design Premise for v1). A
# power user can also just type the metric name; select_metrics() matches that too.
SIGNAL_GROUPS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("liver", "enzyme", "enzima", "fígado", "figado", "ggt", "hepat"),
        ("gama_gt", "tgo", "tgp", "fosfatase_alcalina")),
    (("cholesterol", "colesterol", "lipid", "lipíd", "lipidi", "hdl", "ldl", "triglic"),
        ("colesterol", "hdl", "ldl", "vldl", "nao_hdl", "triglicerides")),
    (("kidney", "renal", "rim", "creatin", "ureia", "urea", "uric", "úrico", "urico"),
        ("creatinina", "ureia", "egfr", "acido_urico")),
    (("glucose", "glicose", "sugar", "açúcar", "acucar", "diabetes", "hba1c", "a1c"),
        ("glicose", "hba1c")),
    (("thyroid", "tireoide", "tsh"),
        ("tsh", "t3_livre", "t4_livre")),
    (("testosterone", "testosterona", "androgen", "shbg"),
        ("testosterona", "shbg")),
    (("prostate", "próstata", "prostata", "psa"),
        ("psa",)),
    (("iron", "ferro", "ferritin", "ferritina", "anemia", "hemoglob"),
        ("ferritina", "hemoglobina", "hematocrito")),
    (("vitamin", "vitamina", "b12", "vitamin d", "vitamina d"),
        ("vitamina",)),
    (("sleep", "sono", "dorm", "insomn", "insôn", "inson"),
        ("sleep", "deep_sleep", "light_sleep", "rem_sleep", "awake_h")),
    (("hrv", "variability", "variabilidade"),
        ("hrv",)),
    (("resting", "heart rate", "frequência", "frequencia", "batimento", "rhr", "pulse"),
        ("resting_hr",)),
    (("stress", "estresse"),
        ("stress",)),
    (("step", "activity", "exercise", "exercício", "exercicio", "atividade",
      "intensity", "intensidade", "workout", "treino", "training", "run", "walk",
      "cycl", "corrida", "caminhada", "session"),
        ("steps", "active_calories", "total_calories",
         "moderate_intensity_min", "vigorous_intensity_min", "floors_climbed",
         "activity_")),  # activity_ → count/duration/distance/calories/training_effect
    (("calorie", "caloria", "energy", "energia"),
        ("active_calories", "total_calories")),
    (("body battery", "bateria", "battery"),
        ("body_battery",)),
    (("weight", "peso"),
        ("weight",)),
    (("body fat", "gordura", "fat mass", "fat%", "fat percent"),
        ("body_fat_pct", "fat_mass", "nivel_gordura_visceral")),
    (("muscle", "músculo", "musculo", "lean", "massa magra"),
        ("skeletal_muscle_mass", "massa_livre_de_gordura")),
    (("bmi", "imc", "obes"),
        ("bmi", "grau_de_obesidade")),
    (("body composition", "composição", "composicao", "inbody", "body comp"),
        ("weight", "bmi", "body_fat_pct", "skeletal_muscle_mass", "fat_mass")),
)

# Metric-name tokens too generic to trust as a bare question-word match.
_NOISE_TOKENS = {"total", "de", "da", "do", "last", "night", "weekly", "avg",
                 "high", "low", "livre", "calc", "abs", "pct", "min"}


def split_frontmatter(text: str) -> dict:
    fields: dict[str, str] = {}
    if not text.startswith("---"):
        return fields
    end = text.find("\n---", 3)
    if end == -1:
        return fields
    for line in text[3:end].splitlines():
        m = re.match(r"^([a-z_]+):\s*(.*)$", line)
        if m and m.group(2) != "":
            fields[m.group(1)] = m.group(2).strip()
    return fields


def structured_block(text: str) -> str:
    """The `## Structured` section (drop the raw-text dump — too many tokens)."""
    m = re.search(r"## Structured\n(.*?)(?:\n## |\Z)", text, re.S)
    return (m.group(1).strip() if m else "").strip()


def load_reviewed() -> list[dict]:
    out = []
    for p in sorted(RECORDS.rglob("*.md")):
        text = p.read_text(encoding="utf-8")
        f = split_frontmatter(text)
        if f.get("needs_review", "").lower() != "false":
            continue  # SAFETY: unreviewed records are invisible to ask
        out.append({
            "cite": str(p.relative_to(ROOT)),
            "type": f.get("type", "?"),
            "date": f.get("date", "?"),
            "provider": f.get("provider", ""),
            "body": structured_block(text),
        })
    return out


def _age(dob: str) -> int | None:
    """Whole years from an ISO date of birth to today (computed, never stored)."""
    try:
        b = date.fromisoformat(dob)
    except ValueError:
        return None
    t = date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


def load_profile() -> dict | None:
    """The static personal profile (data/profile.md), if present and reviewed.
    Always prepended to a slice: age/sex/height are context for almost any
    health question (reference ranges and eGFR are sex- and age-specific)."""
    if not PROFILE.exists():
        return None
    text = PROFILE.read_text(encoding="utf-8")
    f = split_frontmatter(text)
    if f.get("needs_review", "").lower() != "false":
        return None  # SAFETY: same reviewed-only gate as records
    return {
        "cite": str(PROFILE.relative_to(ROOT)),
        "dob": f.get("date_of_birth", "?"),
        "age": _age(f.get("date_of_birth", "")),
        "body": structured_block(text),
    }


def parse_window(q: str) -> tuple[str, str] | None:
    years = sorted(set(re.findall(r"\b(20\d{2})\b", q)))
    if not years:
        if re.search(r"\b(over time|trend|history|hist[óo]rico|changed|evolu)", q, re.I):
            return None  # explicitly wants the full history → no window
        return None
    return (f"{years[0]}-01-01", f"{years[-1]}-12-31")


def parse_types(q: str) -> set[str]:
    ql = q.lower()
    hit = {t for t, kws in TYPE_HINTS.items() if any(k in ql for k in kws)}
    return hit  # empty = no filter (include all types)


def _fmt(v) -> str:
    """Trim float noise for display: 5.333333 → 5.33, 7358.0 → 7358."""
    return f"{v:.2f}".rstrip("0").rstrip(".") if v is not None else ""


def select_metrics(q: str, metrics: list[str]) -> set[str]:
    """Which signal series this question implicates (empty = none → documents only)."""
    ql = q.lower()
    chosen: set[str] = set()
    # 1. curated bilingual semantic groups
    for keys, subs in SIGNAL_GROUPS:
        if any(k in ql for k in keys):
            chosen.update(m for m in metrics if any(s in m for s in subs))
    # 2. power-user path: the exact metric name, or a distinctive name token, typed
    words = set(re.findall(r"[a-zà-ÿ0-9_]{4,}", ql))
    for m in metrics:
        if m in ql or ((set(m.split("_")) - _NOISE_TOKENS) & words):
            chosen.add(m)
    return chosen


def _weekly(pts: list[tuple]) -> list[tuple]:
    """Collapse a dense daily series to weekly means: [(rep_date, mean, n_days), …].
    Keeps token cost bounded for Garmin's ~90-day series (design's aggregate rule)."""
    buckets: dict[tuple, list[tuple]] = {}
    for dt, val, *_ in pts:
        if val is None:
            continue
        y, w, _ = date.fromisoformat(dt).isocalendar()
        buckets.setdefault((y, w), []).append((dt, val))
    out = []
    for key in sorted(buckets):
        items = buckets[key]
        out.append((items[0][0], sum(v for _, v in items) / len(items), len(items)))
    return out


def summarize_series(metric: str, pts: list[tuple]) -> dict:
    """One signal series → a cited, compact block. Raw points when short; weekly
    means when dense (>26 points). Citation is `signal:<metric>@<start>..<end>`."""
    dates = [p[0] for p in pts]
    vals = [p[1] for p in pts if p[1] is not None]
    unit = next((p[2] for p in pts if p[2]), "") or ""
    lo, hi = dates[0], dates[-1]
    n = len(pts)
    if vals:
        summary = (f"n={n}  {lo}→{hi}  first {_fmt(vals[0])}, latest {_fmt(vals[-1])}, "
                   f"min {_fmt(min(vals))}, mean {_fmt(sum(vals) / len(vals))}, "
                   f"max {_fmt(max(vals))} {unit}".rstrip())
    else:
        summary = f"n={n}  {lo}→{hi}  (no numeric values)"
    body: list[str] = []
    if n > 26:
        weekly = _weekly(pts)
        body.append(f"weekly means ({len(weekly)} weeks; raw daily in signals.db):")
        body += [f"  {rep}  {_fmt(mean):>8} {unit}  (n={k})" for rep, mean, k in weekly]
    else:
        for dt, val, u, source, conf in pts:
            note = f"  [{source}, conf {conf}]" if conf < 0.8 else ""
            body.append(f"  {dt}  {_fmt(val):>8} {unit}{note}")
    return {"metric": metric, "cite": f"signal:{metric}@{lo}..{hi}", "unit": unit,
            "n": n, "lo": lo, "hi": hi, "summary": summary, "body": body}


def build_signals(question: str, window: tuple[str, str] | None) -> list[dict]:
    """Relevant signal series for the question, window-filtered like the records.
    Never lets a signals.db problem break a documents-only answer."""
    try:
        metrics = signals.all_metrics()
    except Exception:  # noqa: BLE001 — signals is optional; degrade to documents only
        return []
    out = []
    for metric in sorted(select_metrics(question, metrics)):
        pts = signals.load_series(metric)
        if window:
            pts = [p for p in pts if window[0] <= p[0] <= window[1]]
        if pts:
            out.append(summarize_series(metric, pts))
    return out


def assemble(question: str) -> tuple[list[dict], dict]:
    recs = load_reviewed()
    window = parse_window(question)
    types = parse_types(question)

    picked = []
    for r in recs:
        if types and r["type"] not in types:
            continue
        if window and not (window[0] <= r["date"] <= window[1]):
            continue
        picked.append(r)
    if not picked:  # never answer from nothing — fall back to everything, and say so
        picked = recs

    sigs = build_signals(question, window)
    profile = load_profile()

    manifest = {
        "reviewed_total": len(recs),
        "window": window,
        "type_filter": sorted(types) or "all",
        "picked": len(picked),
        "coverage": (min(r["date"] for r in picked), max(r["date"] for r in picked)) if picked else None,
        "chars": sum(len(r["body"]) for r in picked) + (len(profile["body"]) if profile else 0),
        "signals": [(s["metric"], s["n"], s["lo"], s["hi"]) for s in sigs],
        "signal_chars": sum(len(s["summary"]) + sum(len(b) for b in s["body"]) for s in sigs),
        "profile": profile,
    }
    return picked, sigs, profile, manifest


def render_slice(question: str, picked: list[dict], sigs: list[dict],
                 profile: dict | None) -> str:
    lines = [f"# Assembled slice for: {question}", "",
             "Answer ONLY from the records and signals below. Cite each claim with "
             "its source: a document as its `CITE:` path, a time-series as "
             "`signal:<metric>@<start>..<end>`. If the slice doesn't cover the "
             "question, say so — do not use outside knowledge. Frame any pattern as "
             "a hypothesis to discuss with a doctor, never as a diagnosis or medical "
             "advice.", ""]
    if profile:
        agestr = f"{profile['age']} yrs" if profile["age"] is not None else "age unknown"
        lines += [f"## CITE: {profile['cite']}",
                  f"(profile · DOB {profile['dob']} · {agestr} as of today · "
                  "static demographic context for interpreting ranges)", "",
                  profile["body"], ""]
    for r in picked:
        lines += [f"## CITE: {r['cite']}",
                  f"({r['type']} · {r['date']} · {r['provider']})", "",
                  r["body"], ""]
    if sigs:
        lines += ["## Signals (time-series from signals.db, a derived cache)",
                  "Cite a series as `signal:<metric>@<start>..<end>`. Weekly means "
                  "are shown for dense series; the raw daily points live in "
                  "signals.db.", ""]
        for s in sigs:
            lines += [f"### CITE: {s['cite']}", s["summary"], ""]
            lines += s["body"]
            lines += [""]
    return "\n".join(lines)


def main() -> None:
    args = sys.argv[1:]
    explain = "--explain" in args
    args = [a for a in args if a != "--explain"]
    if not args:
        sys.exit('Usage: python3 ask.py [--explain] "your question"')
    question = " ".join(args)

    picked, sigs, profile, m = assemble(question)
    print(f'Question: "{question}"\n')
    print("SLICE MANIFEST (reviewed-only, transparent by design)")
    prof = m["profile"]
    print("  profile                    : "
          + (f"included (age {prof['age']}, {prof['cite']})" if prof else "not set"))
    print(f"  reviewed records available : {m['reviewed_total']}")
    print(f"  type filter                : {m['type_filter']}")
    print(f"  date window                : {m['window'] or 'none (full history)'}")
    print(f"  records pulled             : {m['picked']}")
    print(f"  date coverage              : {m['coverage'][0]} … {m['coverage'][1]}"
          if m["coverage"] else "  date coverage              : —")
    print(f"  signal series pulled       : {len(m['signals'])}")
    print(f"  approx tokens              : ~{(m['chars'] + m['signal_chars']) // 4}")
    print("  included records:")
    for r in picked:
        print(f"    • {r['date']}  {r['type']:14} {r['cite']}")
    if m["signals"]:
        print("  included signals:")
        for metric, n, lo, hi in m["signals"]:
            print(f"    • {metric:24} {n:>3} pts  {lo} … {hi}")

    if explain:
        print("\n--explain: manifest only. Re-run without --explain to write the slice.")
        return

    SLICE_OUT.write_text(render_slice(question, picked, sigs, profile), encoding="utf-8")
    print(f"\nSlice written → {SLICE_OUT.relative_to(ROOT)}  "
          f"({SLICE_OUT.stat().st_size} bytes)")
    print("Hand it to your LLM (on the subscription, that's Claude Code) to get a "
          "cited answer. No network call happens here.")


if __name__ == "__main__":
    main()
