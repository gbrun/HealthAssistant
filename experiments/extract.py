#!/usr/bin/env python3
"""
Throwaway experiment: does Claude vision extraction work on your real pt-BR docs?

This is NOT the final pipeline — it's a probe to answer one question:
"drop a Brazilian lab PDF / photo in data/inbox/, does the LLM read it correctly?"
It exercises the actual hard part (vision + structured extraction of pt-BR docs)
so we can see the failure modes on real data before designing the real ingest.

PIPELINE
========
  data/inbox/*.{pdf,jpg,png,webp,heic}
        │
        ▼  (heic → jpeg via macOS `sips`, in-memory)
  base64-encode → content block  (document for pdf, image for pics)
        │
        ▼  forced tool-use: extract_medical_document(...)   [Opus 4.8 vision]
  validated structured dict  ── printed with confidence + token cost
        │
        └── decimal-comma / dd-mm-yyyy normalization is the model's job here;
            we eyeball whether it got it right.

RUN
===
  pip install anthropic
  export ANTHROPIC_API_KEY=sk-ant-...
  python experiments/extract.py                 # process every file in data/inbox/
  python experiments/extract.py path/to/one.pdf # or a single file
  MODEL=claude-sonnet-4-6 python experiments/extract.py   # cheaper, to compare

Nothing here writes records or touches the (future) data store. Read-only probe.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import anthropic
except ImportError:
    sys.exit("Missing dependency. Run:  pip install anthropic")

# --- config -------------------------------------------------------------------

# Opus 4.8 = best vision/extraction (worth it on health data; cents per doc at
# personal volume). Override with MODEL=claude-sonnet-4-6 to compare cost/quality.
MODEL = os.environ.get("MODEL", "claude-opus-4-8")
MAX_TOKENS = 8000

INBOX = Path(__file__).resolve().parent.parent / "data" / "inbox"

# $ per 1M tokens (input, output). Source: claude-api skill model table.
PRICES = {
    "claude-opus-4-8":   (5.00, 25.00),
    "claude-opus-4-7":   (5.00, 25.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-4-5":  (1.00,  5.00),
}

IMAGE_MEDIA = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
}
SUPPORTED = {".pdf", ".heic", *IMAGE_MEDIA}

# --- extraction tool (structured output via forced tool-use) ------------------
#
# No `strict: true` on purpose: strict forbids extra keys, but real pt-BR docs
# carry fields our model won't anticipate. `free_fields` + open additionalProperties
# is the escape hatch so unmodeled-but-present data has a home instead of being
# silently dropped (that's a real correctness concern for health data).

EXTRACT_TOOL = {
    "name": "extract_medical_document",
    "description": (
        "Extract structured fields from a medical document that is written in "
        "Brazilian Portuguese (pt-BR). Read the document, classify it, and pull "
        "the fields. NORMALIZATION RULES: (1) Brazilian numbers use a decimal "
        "COMMA — convert '4,2' to the number 4.2 in `value`, but keep the "
        "as-printed string in `raw_value`. (2) Dates are dd/mm/yyyy — output "
        "ISO yyyy-mm-dd in `document_date`. (3) Keep original Portuguese labels "
        "in `raw_label`; put a canonical English key in `name` when you are "
        "confident of the mapping, otherwise repeat the Portuguese. Never guess "
        "a numeric value you cannot read clearly — set it null and flag "
        "needs_review. Put anything you extracted but that doesn't fit the "
        "schema into `free_fields`."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "document_type": {
                "type": "string",
                "enum": ["lab_panel", "prescription", "exam_request",
                         "inbody_scan", "other"],
            },
            "document_date": {"type": ["string", "null"],
                              "description": "ISO yyyy-mm-dd, or null if absent"},
            "provider": {"type": ["string", "null"],
                         "description": "lab/clinic name, e.g. Fleury, DASA"},
            "language_detected": {"type": "string"},
            "lab_results": {
                "type": "array",
                "description": "one entry per analyte (labs only)",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "canonical EN or PT label"},
                        "raw_label": {"type": "string", "description": "verbatim pt-BR label"},
                        "value": {"type": ["number", "null"], "description": "normalized, . decimal"},
                        "raw_value": {"type": "string", "description": "verbatim as printed"},
                        "unit": {"type": ["string", "null"]},
                        "reference_raw": {"type": ["string", "null"],
                                          "description": "verbatim reference range text"},
                        "flag": {"type": ["string", "null"],
                                 "description": "e.g. high/low/normal if the doc marks it"},
                    },
                    "required": ["name", "raw_value"],
                },
            },
            "medications": {
                "type": "array",
                "description": "one entry per drug (prescriptions only)",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "dose": {"type": ["string", "null"]},
                        "schedule": {"type": ["string", "null"]},
                        "raw_text": {"type": "string"},
                    },
                    "required": ["name", "raw_text"],
                },
            },
            "free_fields": {
                "type": "object",
                "description": "catch-all for extracted data that doesn't fit above",
            },
            "overall_confidence": {"type": "number",
                                   "description": "0.0-1.0, model's own heuristic"},
            "needs_review": {"type": "boolean"},
            "review_reasons": {"type": "array", "items": {"type": "string"}},
            "notes": {"type": "string"},
        },
        "required": ["document_type", "language_detected", "overall_confidence",
                     "needs_review"],
    },
}


def content_block_for(path: Path) -> dict:
    """Build the API content block for one file (converting HEIC first)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        data = base64.standard_b64encode(path.read_bytes()).decode()
        return {"type": "document",
                "source": {"type": "base64", "media_type": "application/pdf", "data": data}}

    if ext == ".heic":
        # macOS: convert HEIC → JPEG in a temp file (Anthropic API has no HEIC).
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            subprocess.run(["sips", "-s", "format", "jpeg", str(path), "--out", tmp_path],
                           check=True, capture_output=True)
            data = base64.standard_b64encode(Path(tmp_path).read_bytes()).decode()
        finally:
            os.unlink(tmp_path)
        return {"type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}

    media = IMAGE_MEDIA[ext]
    data = base64.standard_b64encode(path.read_bytes()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}


def extract(client: anthropic.Anthropic, path: Path) -> None:
    print(f"\n{'='*70}\nFILE: {path.name}  ({path.stat().st_size/1024:.0f} KB)\n{'='*70}")
    try:
        block = content_block_for(path)
    except Exception as e:  # HEIC conversion or read failure
        print(f"  [SKIP] could not prepare file: {e}")
        return

    resp = client.messages.create(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        tools=[EXTRACT_TOOL],
        tool_choice={"type": "tool", "name": "extract_medical_document"},
        messages=[{
            "role": "user",
            "content": [
                block,
                {"type": "text", "text":
                    "Extract this Brazilian-Portuguese medical document using the tool. "
                    "Follow the decimal-comma and date normalization rules exactly."},
            ],
        }],
    )

    tool_use = next((b for b in resp.content if b.type == "tool_use"), None)
    if tool_use is None:
        print(f"  [WARN] model returned no tool call (stop_reason={resp.stop_reason})")
        return

    data = tool_use.input
    print(json.dumps(data, ensure_ascii=False, indent=2))

    # quick human-facing verdict line
    conf = data.get("overall_confidence")
    review = "⚠️  NEEDS REVIEW" if data.get("needs_review") else "ok"
    n_labs = len(data.get("lab_results") or [])
    print(f"\n  → type={data.get('document_type')}  confidence={conf}  "
          f"lab_rows={n_labs}  {review}")
    if data.get("review_reasons"):
        for r in data["review_reasons"]:
            print(f"      review: {r}")

    # cost
    u = resp.usage
    pin, pout = PRICES.get(MODEL, (0, 0))
    cost = (u.input_tokens * pin + u.output_tokens * pout) / 1_000_000
    print(f"  → tokens in={u.input_tokens} out={u.output_tokens}  "
          f"cost≈${cost:.4f}  model={MODEL}")


def main() -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("Set ANTHROPIC_API_KEY first:  export ANTHROPIC_API_KEY=sk-ant-...")

    client = anthropic.Anthropic()

    args = sys.argv[1:]
    if args:
        files = [Path(a) for a in args]
    else:
        files = sorted(p for p in INBOX.iterdir()
                       if p.is_file() and p.suffix.lower() in SUPPORTED) \
                if INBOX.exists() else []

    if not files:
        sys.exit(f"No documents to process. Drop files into {INBOX} "
                 f"(pdf/jpg/png/webp/heic) or pass a path.")

    print(f"Processing {len(files)} file(s) with {MODEL} ...")
    for f in files:
        try:
            extract(client, f)
        except anthropic.APIError as e:
            print(f"  [API ERROR] {f.name}: {e}")


if __name__ == "__main__":
    main()
