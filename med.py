#!/usr/bin/env python3
"""
med — the spine. Record the medications and supplements you take, by hand.

Living state, authored by you (not LLM-extracted), so records are trusted
immediately (needs_review: false) and visible to `ask`. The start_date/stop_date
on each item are the join key: they let a future `ask` window your signals
("how did my resting HR change after I started magnesium?").

RULES
  • one file per item, in data/records/meds/
  • NEVER deleted — stopping sets stop_date, so the interval survives for
    correlations even after you quit the item
  • a meaningful dose change = stop the old + start a new one (`med change`),
    so each (item, dose) is its own interval

USAGE
=====
  python3 med.py add               # interactive — asks you for each field
  python3 med.py list              # what you're taking now (stop_date: null)
  python3 med.py list --all        # full history, including stopped
  python3 med.py stop  [name]      # set stop_date (asks if name omitted)
  python3 med.py change [name]     # stop old + add new at a new dose
"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MEDS = ROOT / "data" / "records" / "meds"
SCHEMA_VERSION = 1


# --- input helpers ------------------------------------------------------------

def ask(label: str, default: str | None = None, required: bool = False) -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            val = input(f"  {label}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted — nothing written.")
            sys.exit(1)
        if not val and default is not None:
            return default
        if val or not required:
            return val
        print("    (required)")


def ask_type() -> str:
    while True:
        v = ask("type — [s]upplement or [m]edication", "s").lower()
        if v in ("s", "sup", "supplement"):
            return "supplement"
        if v in ("m", "med", "medication"):
            return "medication"
        print("    enter s or m")


def norm_date(s: str) -> str:
    """'' or 'today' -> today. Accepts YYYY-MM-DD or dd/mm/yyyy (pt-BR)."""
    s = s.strip().lower()
    if s in ("", "today", "hoje"):
        return date.today().isoformat()
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})$", s)
        if not m:
            print("    (unrecognized date — using today)")
            return date.today().isoformat()
        d, mo, y = (int(x) for x in m.groups())
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        print("    (invalid date — using today)")
        return date.today().isoformat()


# --- record io ----------------------------------------------------------------

def slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip()).strip("-").lower()
    return s or "item"


def yaml_scalar(v: str | None) -> str:
    if v is None or v == "":
        return "null"
    if re.search(r"[:#\[\]{},]|^\s|\s$", v):
        return '"' + v.replace('"', '\\"') + '"'
    return v


def split_frontmatter(text: str) -> dict:
    fields: dict[str, str] = {}
    if not text.startswith("---"):
        return fields
    end = text.find("\n---", 3)
    for line in text[3:end if end != -1 else None].splitlines():
        m = re.match(r'^([a-z_]+):\s*"?(.*?)"?\s*$', line)
        if m:
            fields[m.group(1)] = m.group(2)
    return fields


def load_meds() -> list[dict]:
    out = []
    if not MEDS.exists():
        return out
    for p in sorted(MEDS.glob("*.md")):
        f = split_frontmatter(p.read_text(encoding="utf-8"))
        f["_path"] = p
        f["_active"] = f.get("stop_date", "null") in ("", "null")
        out.append(f)
    return out


def unique_path(slug: str, start: str) -> Path:
    p = MEDS / f"{slug}.md"
    if not p.exists():
        return p
    p = MEDS / f"{slug}-{start}.md"          # add start-date on collision (e.g. dose change)
    n = 2
    while p.exists():
        p = MEDS / f"{slug}-{start}-{n}.md"
        n += 1
    return p


def write_record(fields: dict, notes: str) -> Path:
    MEDS.mkdir(parents=True, exist_ok=True)
    path = unique_path(slugify(fields["name"]), fields["start_date"])
    order = ["schema_version", "type", "name", "dose", "schedule",
             "start_date", "stop_date", "reason", "prescriber", "source",
             "needs_review"]
    lines = ["---"]
    for k in order:
        v = fields.get(k)
        if isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        elif isinstance(v, int):
            lines.append(f"{k}: {v}")
        else:
            lines.append(f"{k}: {yaml_scalar(v)}")
    lines.append("---")
    lines.append("")
    lines.append(notes or "_(no notes)_")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# --- commands -----------------------------------------------------------------

def cmd_add(prefill: dict | None = None) -> Path:
    p = prefill or {}
    print("\nAdd an item (press Enter to accept a [default]).")
    name = p.get("name") or ask("name (e.g. magnesium glycinate)", required=True)
    rtype = p.get("type") or ask_type()
    dose = ask("dose (e.g. 400 mg)", p.get("dose", ""))
    schedule = ask("schedule (e.g. 1x/day, night)", p.get("schedule", ""))
    start_date = norm_date(ask("start date (YYYY-MM-DD, dd/mm/yyyy, or blank=today)",
                               p.get("start_date", "")))
    reason = ask("reason (why you take it)", p.get("reason", ""))
    prescriber = ask("prescriber (doctor, or blank if OTC)", p.get("prescriber", ""))
    notes = ask("notes (brand / free text, optional)", "")

    fields = {
        "schema_version": SCHEMA_VERSION, "type": rtype, "name": name,
        "dose": dose or None, "schedule": schedule or None,
        "start_date": start_date, "stop_date": None,
        "reason": reason or None, "prescriber": prescriber or None,
        "source": "manual", "needs_review": False,
    }
    path = write_record(fields, notes)
    print(f"\n  ✓ added {rtype}: {name}  →  {path.relative_to(ROOT)}")
    return path


def _pick_active(name: str | None, verb: str) -> dict | None:
    actives = [m for m in load_meds() if m["_active"]]
    if not actives:
        print("Nothing currently active.")
        return None
    if name:
        hits = [m for m in actives if name.lower() in m.get("name", "").lower()]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            print(f"No active item matches '{name}'.")
        actives = hits or actives
    print(f"\nWhich item to {verb}?")
    for i, m in enumerate(actives, 1):
        print(f"  {i}. {m.get('name','?')}  ({m.get('dose','?')}, since {m.get('start_date','?')})")
    sel = ask("number (or blank to cancel)")
    if not sel.isdigit() or not (1 <= int(sel) <= len(actives)):
        print("Cancelled.")
        return None
    return actives[int(sel) - 1]


def cmd_stop(name: str | None) -> None:
    m = _pick_active(name, "stop")
    if not m:
        return
    stop = norm_date(ask(f"stop date for '{m['name']}' (blank=today)", ""))
    text = m["_path"].read_text(encoding="utf-8")
    if "stop_date: null" not in text:
        print("  (already stopped)")
        return
    text = text.replace("stop_date: null", f"stop_date: {stop}", 1)
    m["_path"].write_text(text, encoding="utf-8")
    print(f"  ✓ stopped '{m['name']}' on {stop} (record kept for history).")


def cmd_change(name: str | None) -> None:
    m = _pick_active(name, "change")
    if not m:
        return
    today = date.today().isoformat()
    print(f"\nChanging '{m['name']}' (currently {m.get('dose','?')}). "
          "Old record is stopped today; a new one starts today.")
    # stop the old
    text = m["_path"].read_text(encoding="utf-8").replace("stop_date: null",
                                                          f"stop_date: {today}", 1)
    m["_path"].write_text(text, encoding="utf-8")
    # start the new, carrying prior fields as defaults
    cmd_add({"name": m.get("name"), "type": m.get("type"),
             "schedule": m.get("schedule", ""), "reason": m.get("reason", ""),
             "prescriber": m.get("prescriber", ""), "start_date": today})
    print(f"  ✓ '{m['name']}' change recorded (old interval ends {today}).")


def cmd_list(show_all: bool) -> None:
    meds = load_meds()
    if not meds:
        print("No meds/supplements recorded yet. Run `python3 med.py add`.")
        return
    rows = meds if show_all else [m for m in meds if m["_active"]]
    label = "all recorded" if show_all else "currently taking"
    print(f"\n{len(rows)} item(s) — {label}:\n")
    for m in rows:
        status = "active" if m["_active"] else f"stopped {m.get('stop_date','?')}"
        print(f"  {m.get('type','?'):11} {m.get('name','?')}")
        print(f"      {m.get('dose','?')} · {m.get('schedule','?')} · "
              f"since {m.get('start_date','?')} · {status}"
              + (f" · {m.get('reason')}" if m.get("reason") else ""))


def main() -> None:
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    rest = args[1:]
    if cmd == "add":
        cmd_add()
    elif cmd == "list":
        cmd_list("--all" in rest)
    elif cmd == "stop":
        cmd_stop(" ".join(a for a in rest if not a.startswith("-")) or None)
    elif cmd == "change":
        cmd_change(" ".join(a for a in rest if not a.startswith("-")) or None)
    else:
        print(__doc__.split("USAGE")[1].strip() if "USAGE" in __doc__ else __doc__)


if __name__ == "__main__":
    main()
