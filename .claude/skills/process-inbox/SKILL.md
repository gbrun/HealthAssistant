---
name: process-inbox
description: >-
  Process exactly ONE item from data/inbox/ end-to-end, then stop: ingest that
  one PDF/image into a classified record, structure its raw text into the
  `## Structured` YAML seam (the in-session LLM step), rebuild signals.db if it
  carries a time-series, and hand off to human review. Deliberately one-at-a-time
  for careful health-data handling — re-invoke to process the next item. Use when
  the user drops exams/laudos/InBody files in the inbox and says "process the
  inbox", "ingest my exam", "do the next one", or similar.
# model: sonnet
---

# process-inbox

Process a **single** inbox item to reviewed-ready, then STOP. The pipeline per
item is **ingest (deterministic script) → structure (you, in-session) → rebuild
signals → hand off to human review**. One item at a time is deliberate: health
data deserves careful, verifiable handling, and it lets the human review each
record before the next is touched (Prime Directive 3). Everything writes only
under `data/` (git-ignored). No network, no API key.

**The three prime directives govern this whole flow:**
1. **Privacy** — records + sources stay under `data/`. Never echo full PHI into
   commits, `CLAUDE.md`, or anywhere outside `data/`.
2. **No API key** — deterministic where possible; the LLM only *structures* text.
3. **Health-data safety** — you STRUCTURE, you never DIAGNOSE and never silently
   "correct" a value. Anything that looks wrong gets flagged, not fixed (the
   creatine mg→g episode). Nothing you write is trusted until the human clears
   `needs_review` via `review.py`. That gate is the real safety net — leave it on.

## Step 0 — pick the one item

List the inbox and choose a single target:
```bash
ls -1 data/inbox/ 2>/dev/null
```
- If the user named a specific file, use that one.
- Otherwise take the **first file** (the list above is the same alphabetical order
  `ingest.py` uses). Announce which file you're processing and how many remain, so
  it's clear this is one-of-N.
- If the inbox is empty, there may still be older `structured: pending` records from
  a prior run — `grep -rl "^structured: pending" data/records/` finds them; offer to
  finish structuring one of those instead. If nothing is pending anywhere, say so and
  stop.

## Step 1 — ingest just that item

```bash
python3 ingest.py "data/inbox/<the-one-file>"
```
Passing a path makes `ingest.py` process **only** that file (no args would drain the
whole inbox — don't do that here). It classifies **by content, not filename**,
content-hashes for idempotency, writes
`data/records/<type>/<year>/<date>-<slug>.md` with `needs_review: true` +
`structured: pending`, copies the source alongside, and archives the processed
inbox original to `data/archive/`. Re-running is safe: a re-dropped duplicate that's
already reviewed/structured prints `[SKIP-review]` and is archived, not clobbered.

Read the one output line: `[digital ]` (has a text layer → structurable now) or
`[PHOTO/scan]` (no text layer → structure from the image in Step 2). If it printed
`[SKIP-review]`, the item was already processed — report that and stop.

## Step 2 — structure that one record (THE LLM SEAM, your job)

Open the record just written and fill its `## Structured` section from the evidence:

- **Digital record** — extract from the `## Raw extracted text (pdftotext)` block in
  the file.
- **needs-vision record** (photo/scan) — there is no text block; **Read the
  `*.source.pdf` / `*.source.jpg` sibling directly** (the Read tool renders PDF pages
  and images) and extract from what you see. If it's illegible, leave
  `structured: pending`, add a `review_reasons` note, and say so — a pending record
  is fine; a wrong one is not.

Replace the `_(pending …)_` placeholder with a ```yaml block, then set front-matter
`structured: pending` → `structured: filled`. **Leave `needs_review: true`** —
accepting is the human's job (Step 4). Update `review_reasons` to a one-liner of
what you did, ending "verify against source".

Match the shapes already in the store — **read a reviewed record of the same `type`
first** and reuse its exact key conventions (this keeps `signals.py` series from
fragmenting):

- **`lab_panel`** — a `values:` list, one mapping per analyte:
  `{name: gama_gt, value: 71, unit: "U/L", ref: "Inferior a 60 U/L", flag: high}`.
  `flag:` (`high`/`low`) appears **only on out-of-range** values, computed
  arithmetically from the numeric bound in `ref:`. Analytes whose reference is a
  risk/age table (lipids, testosterone, Vit-D) get the `ref:` note but **no flag** —
  say so in the seam note. Keep raw pt-BR analyte keys, matching the existing store.
- **`imaging_report`** — `modality`, `indication`, a `findings:` list where each
  finding carries a label key (`vessel:` or `structure:`, whichever fits),
  `status: normal|abnormal`, and a faithful pt-BR `description`, plus `measurements:`
  and the `conclusion:` **quoted verbatim** from the laudo. Richer laudos add keys
  like `calcium_score`, `notable_for_followup`, `radiologist` — include what the
  document supports. Marking abnormal findings + quoting the conclusion is what lets
  review (and the watchtower) surface them.
- **`inbody_scan`** — the body-composition values (weight/muscle/fat%/water/BMR…).
  An InBody sheet often embeds a **history timeseries** of prior exams — capture each
  dated datapoint, add-only, never overwrite existing records.

**pt-BR extraction rules (every document is Brazilian Portuguese):**
- Decimal comma + thousands dot: `13,9` → 13.9, `3.820` → 3820, `191.000` → 191000.
  Normalize the structured numbers; keep the original prose in `ref:` strings.
- Dates `dd/mm/yyyy` (InBody filenames `yyyy.mm.dd`) → store ISO. Date from the
  **document body**, not the filename.
- A value that looks physiologically impossible or off by an order of magnitude:
  **do not correct it.** Extract it as-is and flag the anomaly in `review_reasons`
  for the human. Flag, don't fix.

## Step 3 — rebuild signals.db (only if it carries a time-series)

If the item was a `lab_panel` or `inbody_scan` (numeric series), fold its datapoints
in:
```bash
python3 signals.py
```
Skip this for `imaging_report` (no time-series). Never write `signals.db` directly —
it's a derived cache, rebuilt from records + `garmin_raw/`.

## Step 4 — hand off + STOP

You structured; the human accepts. Then STOP — do **not** loop to the next item.
```bash
python3 review.py list
```
Report concisely:
- Which one item was processed (type, date, path).
- **Anything you flagged** as anomalous or uncertain — surface it, don't bury it.
- **How many items remain in `data/inbox/`** and that re-invoking `/process-inbox`
  processes the next one.
- The nudge: **"Run `python3 review.py` to accept/edit this record; only then does
  `ask` fold it in."** Do not run the accept for them.

## Handling the common snags

- **`pdftotext: command not found`** — poppler isn't installed (`brew install
  poppler`), then re-invoke.
- **`[SKIP-review]` on the chosen file** — it was already processed and its record is
  protected; the duplicate is archived. Report and stop; suggest `--reprocess` only if
  the user explicitly wants to re-structure from source.
- **Filename disagrees with content** — trust `ingest.py`'s content classification and
  the document body. If they genuinely conflict, flag it for the human, don't override.
- **Deliberate re-structure** — `python3 ingest.py --reprocess "data/inbox/<file>"`
  wipes the existing record (kept in `data/archive/_replaced/`) and regenerates. The
  ONE intentional override of the anti-clobber guard.
