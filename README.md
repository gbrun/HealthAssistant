# HealthAssistant

A local-only personal health data repository powered by **Claude Code**. Drop medical PDFs into an inbox, extract them into structured records, log your medications and supplements, sync Garmin wearable data, and ask plain-language questions answered from your own data with citations — all without your health data leaving your machine.

> **No API key required.** The LLM step runs through your Claude Code subscription, not the Anthropic API.

## What it does

- **Ingest** — drop a PDF (lab panel, imaging report, InBody scan) into `data/inbox/`; run `ingest.py` to extract it into a structured Markdown+YAML record with the original kept verbatim
- **Review** — interactively accept or edit each extracted record before it becomes queryable; nothing unreviewed reaches `ask`
- **Medications spine** — track current meds and supplements with start/stop dates; dose changes are versioned, never deleted
- **Garmin sync** — pull sleep, HRV, resting HR, steps, and workouts from Garmin Connect into a local SQLite time-series store
- **Ask** — ask questions about your own data and get answers cited to specific records and signal ranges

## How it works

```
data/inbox/*.pdf
       │
   ingest.py ──► data/records/<type>/<year>/*.md   (+ original PDF kept)
                        │
   med.py ─────────────┤   (medications & supplements, hand-authored)
                        │
                   review.py   (clear needs_review before anything is queryable)
                        │
   garmin_sync.py ──► data/garmin_raw/   (raw JSON cache — durable Garmin store)
                        │
   signals.py ────► data/signals.db   (SQLite, rebuilt from records + garmin_raw)
                        │
                   ask.py ──► data/.ask-slice.md   (assembled context slice)
                        │
                  Claude Code   (reads the slice, answers in-session with citations)
```

**Two stores, one pipeline.** Documents (sparse, rich) live as human-readable Markdown files with the original PDF alongside. Signals (dense, numeric) live in SQLite. `signals.db` is a derived cache rebuilt from source files — never migrated, never the source of truth.

## Prerequisites

| Requirement | Notes |
|---|---|
| [Claude Code](https://claude.ai/code) | subscription (Pro or Max); no API key needed |
| Python 3.10+ | stdlib only for core scripts |
| [uv](https://docs.astral.sh/uv/) | `brew install uv` |
| pdftotext (poppler) | `brew install poppler` |
| Garmin Connect account | optional; needed only for wearable sync |

## Setup

```bash
# 1. Clone
git clone https://github.com/gbrun/HealthAssistant.git
cd HealthAssistant

# 2. Install Python environment
uv sync                       # core — no dependencies, pure stdlib
uv sync --group garmin        # optional: adds garminconnect for Garmin sync

# 3. Create your inbox
mkdir -p data/inbox

# 4. Create your profile
cp profile.example.md data/profile.md
# Edit data/profile.md — fill in your DOB, sex, height, conditions, etc.

# 5. (Optional) Configure Garmin credentials
cp .env.example .env
# Edit .env with GARMIN_EMAIL and GARMIN_PASSWORD
```

## Ingest your first document

```bash
# Drop a PDF into the inbox
cp ~/Downloads/blood-panel.pdf data/inbox/

# Extract into a structured record (deterministic — no LLM, no network)
python3 ingest.py

# Open Claude Code, then review the extracted record
python3 review.py
# [a]ccept / [e]dit / [o]pen original PDF / [s]kip
```

## Ask a question

```bash
# Assemble a cited context slice and answer it in Claude Code
python3 ask.py "how has my resting heart rate changed over the last 3 months?"

# Dry-run: inspect what would be included without answering
python3 ask.py --explain "what were my liver enzymes last year?"
```

`ask.py` assembles the relevant records, signal series, and your profile into
`data/.ask-slice.md`. Claude Code reads that file and answers in-session with
citations — no API call, no extra cost.

## Commands reference

```bash
python3 ingest.py                          # inbox PDF → structured record
python3 review.py                          # clear needs_review interactively
python3 med.py add                         # record a medication or supplement
python3 med.py list                        # see active meds
python3 med.py stop                        # mark a med discontinued
python3 signals.py                         # rebuild signals.db
python3 signals.py <metric>               # query a time series (e.g. glucose, resting_hr)
python3 signals.py activities             # per-session workout summary
python3 ask.py "question"                  # assemble cited slice
python3 ask.py --explain "question"        # dry-run — show what would be included
uv run python garmin_sync.py              # sync Garmin → raw JSON cache
uv run python garmin_sync.py --catch-up   # fill gap since last sync (incremental)
```

## Garmin sync

```bash
# First run — interactive login (enter MFA code if your account uses 2FA)
uv run python garmin_sync.py

# Subsequent syncs — incremental and unattended until the token expires
uv run python garmin_sync.py --catch-up

# After syncing, rebuild the signal store
python3 signals.py
```

The session token is cached at `data/.garmin_tokens/`. Subsequent runs are
unattended. The sync writes raw JSON to `data/garmin_raw/` first; `signals.py`
parses it into `signals.db`. If the Garmin library ever breaks, accumulated
history is safe in the raw cache.

> **Garmin is optional.** If you skip `uv sync --group garmin`, all other
> scripts work normally.

## Document language

This project was built around **Brazilian Portuguese** medical documents: pt-BR
decimal comma (`13,9` = 13.9), `dd/mm/yyyy` dates, and Portuguese analyte names
in `signals.db`. The extraction and metric-mapping logic reflect that.

To adapt for other languages, the main touchpoints are:

- Number/date normalization in `ingest.py`
- `SIGNAL_GROUPS` in `ask.py` — the keyword-to-metric mapping table used to
  select relevant signal series for a question

## Privacy

- All health data stays on your machine. `data/` is git-ignored; nothing under
  it is ever committed.
- The only data that leaves your machine is the slice assembled by `ask.py`,
  which goes to Claude through your Claude Code session.
- `signals.db` is a derived cache — rebuild it any time with `python3 signals.py`.
  Deleting it loses nothing; it is reconstructed from `data/records/` and
  `data/garmin_raw/`.

## Design

Full architecture rationale in [`docs/design.md`](docs/design.md).
