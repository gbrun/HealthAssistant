#!/usr/bin/env python3
"""
review — walk records flagged needs_review, show them, accept or edit.

The correction loop from the design: nothing an extractor produced is trusted
(or visible to `ask`) until a human clears its flag. No LLM, no network — runs
today. Accepting flips `needs_review: false` and stamps `reviewed_at`; the
original PDF and the raw text are never touched.

LOOP
====
  find records with needs_review: true
        │
        ▼   for each:  show digest (flags / conclusions / confidence)
        │             ┌───────────────────────────────────────────┐
        │             │ [a]ccept  → needs_review:false + reviewed_at │
        │             │ [e]dit    → open record in $EDITOR, re-show   │
        │             │ [o]pen    → open source PDF + record          │
        │             │ [s]kip    │ [q]uit                            │
        │             └───────────────────────────────────────────┘
        ▼
  accepted records become visible to `ask`

USAGE
=====
  python3 review.py            # interactive: walk every pending record
  python3 review.py list       # just list what's pending
  python3 review.py <file.md>  # review one record
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RECORDS = ROOT / "data" / "records"


# --- minimal frontmatter parsing (we control the format: `key: value`) --------

def split_frontmatter(text: str) -> tuple[dict, str]:
    """Return (top-level scalar fields, full text). List items are ignored."""
    fields: dict[str, str] = {}
    if not text.startswith("---"):
        return fields, text
    end = text.find("\n---", 3)
    if end == -1:
        return fields, text
    for line in text[3:end].splitlines():
        m = re.match(r"^([a-z_]+):\s*(.*)$", line)
        if m and m.group(2) != "":
            fields[m.group(1)] = m.group(2).strip()
    return fields, text


def is_pending(text: str) -> bool:
    fields, _ = split_frontmatter(text)
    return fields.get("needs_review", "").lower() == "true"


def digest(text: str) -> list[str]:
    """A few human-useful lines: flagged values + conclusion/summary bullets."""
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        m = re.search(r"name:\s*(\w+).*flag:\s*(\w+)", s)
        if m:
            out.append(f"⚑ {m.group(1)} → {m.group(2)}")
        elif re.search(r"status:\s*abnormal", s):
            org = re.search(r"(organ|vessel|structure):\s*(\w+)", s)
            desc = re.search(r'description:\s*"([^"]+)"', s)
            label = org.group(2) if org else "finding"
            out.append(f"⚑ {label}" + (f": {desc.group(1)}" if desc else ""))
        elif re.match(r'-\s+".+"$', s):  # quoted bullets (conclusion/impression/summary)
            out.append(f"• {s[3:-1]}")
    return out


# --- actions ------------------------------------------------------------------

def accept(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if "needs_review: true" not in text:
        print("  (already reviewed)")
        return
    today = date.today().isoformat()
    text = text.replace("needs_review: true",
                        f"needs_review: false\nreviewed_at: {today}", 1)
    path.write_text(text, encoding="utf-8")
    print(f"  ✓ accepted — needs_review: false, reviewed_at: {today}")


def open_files(record: Path) -> None:
    source = record.with_name(record.name.replace(".md", ".source.pdf"))
    for f in (source, record):
        if f.exists():
            subprocess.run(["open", str(f)], check=False)  # macOS
    print(f"  opened: {source.name}  +  {record.name}")


def edit(record: Path) -> None:
    editor = os.environ.get("EDITOR")
    if editor:
        subprocess.run([editor, str(record)], check=False)
    else:
        subprocess.run(["open", "-t", str(record)], check=False)  # macOS TextEdit


# --- interactive review -------------------------------------------------------

def review_one(record: Path) -> str:
    """Return 'quit' to stop the whole loop, else '' to continue."""
    while True:
        text = record.read_text(encoding="utf-8")
        f, _ = split_frontmatter(text)
        try:
            rel = record.resolve().relative_to(ROOT)
        except ValueError:
            rel = record  # path outside the project — show it as given
        print("\n" + "=" * 72)
        print(f"{f.get('type','?'):14} {f.get('date','?')}   {f.get('provider','')}")
        print(f"  {rel}")
        print(f"  extraction: {f.get('extraction_method','?')}  "
              f"confidence: {f.get('extraction_confidence','n/a')}")
        notable = digest(text)
        if notable:
            print("  notable:")
            for line in notable[:14]:
                print(f"    {line}")
            if len(notable) > 14:
                print(f"    … +{len(notable)-14} more (open the record to see all)")
        else:
            print("  notable: (nothing flagged)")

        try:
            choice = input("  [a]ccept  [e]dit  [o]pen source+record  [s]kip  [q]uit > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return "quit"

        if choice in ("a", "accept"):
            accept(record)
            return ""
        if choice in ("e", "edit"):
            edit(record)
            continue  # re-show, likely to accept next
        if choice in ("o", "open"):
            open_files(record)
            continue
        if choice in ("s", "skip", ""):
            print("  skipped (still needs review)")
            return ""
        if choice in ("q", "quit"):
            return "quit"
        print("  ? unknown choice")


def pending_records(args: list[str]) -> list[Path]:
    if args and args[0] != "list":
        return [Path(a) for a in args]
    return sorted(p for p in RECORDS.rglob("*.md") if is_pending(p.read_text(encoding="utf-8")))


def main() -> None:
    args = sys.argv[1:]
    listing = bool(args) and args[0] == "list"
    records = pending_records([a for a in args if a != "list"])

    if not records:
        print("Nothing pending review. All records are cleared for `ask`. ✓")
        return

    if listing:
        print(f"{len(records)} record(s) pending review:\n")
        for r in records:
            f, _ = split_frontmatter(r.read_text(encoding="utf-8"))
            print(f"  {f.get('date','?')}  {f.get('type','?'):14} {r.relative_to(ROOT)}")
        print("\nRun `python3 review.py` to walk them interactively.")
        return

    print(f"{len(records)} record(s) pending review.")
    for r in records:
        if not is_pending(r.read_text(encoding="utf-8")):
            continue  # may have been accepted mid-session
        if review_one(r) == "quit":
            print("\nStopped. Re-run any time; accepted records won't reappear.")
            return
    print("\nAll pending records handled. ✓")


if __name__ == "__main__":
    main()
