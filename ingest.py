#!/usr/bin/env python3
"""
ingest — prototype. Turn a PDF in data/inbox/ into a reviewable record.

Runs TODAY, zero API cost, zero dependencies (needs `pdftotext` from poppler).
It does the deterministic half of ingestion; the LLM-structuring half is left as
a clearly-marked seam (`structured: pending`) because it needs an LLM lane
(API key / local model) you haven't chosen yet.

PIPELINE (per file in data/inbox/)
==================================
  file.pdf
    │
    ▼  pdftotext  ─────────────►  born-digital?  ── no ──►  needs_vision
    │  (text layer)                    │ yes                (photo/scan; skip
    │                                  ▼                     structuring — no
    │                          classify type (keywords)      vision lane yet)
    │                          pull header (name/date/provider, deterministic)
    │                          content-hash (idempotency)
    ▼
  data/records/<type>/<year>/<date>-<slug>.md   ← YAML front-matter + raw text
  data/records/<type>/<year>/<date>-<slug>.source.pdf   ← original, kept verbatim
    │
    └── needs_review: true, structured: pending
        (the LLM structurer fills the `## Structured` section later; on the
         subscription, that's Claude Code doing it by hand for now)

pt-BR NOTE: `br_number()` normalizes Brazilian formatting — comma = decimal,
dot = thousands ('3.820' → 3820, '4,67' → 4.67). Verified against the real docs.

USAGE
=====
  python3 ingest.py                    # process everything in data/inbox/
  python3 ingest.py file.pdf           # one file (pdf or image)
  python3 ingest.py --reprocess <src>  # deliberate re-ingest: wipe the existing record
                                       # (kept in data/archive/_replaced/) + regenerate
                                       # from the source. Overrides the anti-clobber guard.
Nothing here calls a network. Everything writes only under data/.

GUARD: a re-dropped duplicate never clobbers a reviewed/structured record (the
review gate, Prime Directive 3). Processed inbox originals are archived to
data/archive/. `--reprocess` is the ONE intentional override, for re-structuring
from source when the structurer improves.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
import unicodedata
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INBOX = ROOT / "data" / "inbox"
ARCHIVE = ROOT / "data" / "archive"   # processed inbox originals land here, verbatim
RECORDS = ROOT / "data" / "records"
SCHEMA_VERSION = 1

# What ingest will pick up from the inbox. PDFs get a text layer via pdftotext;
# images (phone photos of InBody sheets, HEIC exports) have none → needs-vision.
INGEST_EXTS = (".pdf", ".jpg", ".jpeg", ".png", ".heic", ".webp")

TYPE_DIRS = {
    "lab_panel": "labs",
    "imaging_report": "imaging",
    "inbody_scan": "inbody",
    "bioimpedance_scan": "bioimpedance",   # non-InBody devices (own signal series)
    "prescription": "prescriptions",
    "exam_request": "exam_requests",
    "other": "other",
}


# --- pt-BR helpers ------------------------------------------------------------

def br_number(s: str) -> float | None:
    """'3.820' -> 3820.0, '4,67' -> 4.67, '1.234,56' -> 1234.56. None if unparseable."""
    s = s.strip()
    m = re.search(r"-?[\d.]*\d(?:,\d+)?", s)
    if not m:
        return None
    token = m.group(0).replace(".", "").replace(",", ".")
    try:
        return float(token)
    except ValueError:
        return None


def iso_date(s: str) -> str | None:
    """dd/mm/yyyy, dd.mm.yyyy, or yyyy.mm.dd (filenames) -> yyyy-mm-dd."""
    m = re.search(r"(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})", s)  # yyyy-first
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.search(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})", s)  # dd-first (pt-BR)
        if not m:
            return None
        d, mo, y = (int(x) for x in m.groups())
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text or "record"


# --- extraction ---------------------------------------------------------------

def pdf_text(path: Path) -> str:
    try:
        out = subprocess.run(["pdftotext", "-q", str(path), "-"],
                             capture_output=True, text=True, check=True)
        return out.stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""


def classify(text: str) -> str:
    """Order matters: strong/specific signals first. 'laudo'/'conclusão' are too
    weak (they also appear in lab-report footers) — imaging must key on an actual
    modality word, and a lab panel (many reference-interval rows) wins over both."""
    t = text.lower()
    if "inbody" in t or "composição corporal" in t or "composicao corporal" in t:
        return "inbody_scan"
    # lab panel: many reference-interval rows is the unambiguous tell (imaging has 0-1)
    if t.count("intervalo de referência") >= 3 or "hemograma" in t:
        return "lab_panel"
    if any(k in t for k in ("angiotomografia", "tomografia computadorizada",
                            "ultrassonografia", "ressonância", "ressonancia",
                            "densitometria", "mamografia", "radiografia",
                            "ecocardiograma", "cintilografia")):
        return "imaging_report"
    if any(k in t for k in ("receituário", "receituario", "prescrição", "uso contínuo",
                            "posologia")):
        return "prescription"
    if "solicito" in t or "requisição" in t:
        return "exam_request"
    # weaker imaging fallback (a narrative laudo with a conclusion but no modality word)
    if "impressão diagnóstica" in t or "conclusão:" in t or "laudo" in t:
        return "imaging_report"
    return "other"


PROVIDERS = [
    ("Dasa / Sérgio Franco", ("sérgiofranco", "sergiofranco", "sérgio franco", "dasa")),
    ("CDPI", ("cdpi",)),
    ("Alta Diagnósticos", ("alta diagnósticos", "altadiagnosticos", "alta leblon")),
    ("InBody", ("inbody",)),
]


def guess_provider(text: str) -> str | None:
    t = text.lower()
    for name, keys in PROVIDERS:
        if any(k in t for k in keys):
            return name
    return None


def guess_name(text: str) -> str | None:
    """Only trust a clean `Nome:` field, cut at the next inline label. Styled lab
    headers (name as a logo-adjacent graphic) yield no reliable name from text —
    return None and let the LLM structurer / human fill it. For a single-user
    tool the patient is always the same person anyway."""
    m = re.search(r"Nome:\s*([^\n]+)", text)
    if not m:
        return None
    cand = re.split(r"\s{2,}|\b(?:Unidade|DN|Idade|Sexo|CPF|RG|CIP|Data)\b|:",
                    m.group(1))[0]
    cand = re.sub(r"\s+", " ", cand).strip()
    return cand or None


def guess_date(text: str) -> str | None:
    # priority order: explicit collection/exam date labels, then any dd/mm/yyyy
    for pat in (r"DATA COLETA/RECEBIMENTO:\s*([\d/.]+)",
                r"Data do Exame:\s*([\d/.]+)",
                r"Data\s*[:/]?\s*([\d/.]{8,10})"):
        m = re.search(pat, text)
        if m and iso_date(m.group(1)):
            return iso_date(m.group(1))
    m = re.search(r"\b(\d{1,2}[/.]\d{1,2}[/.]\d{4})\b", text)
    return iso_date(m.group(1)) if m else None


# --- record writing -----------------------------------------------------------

def yaml_block(fields: dict) -> str:
    lines = ["---"]
    for k, v in fields.items():
        if isinstance(v, list):
            lines.append(f"{k}:")
            lines.extend(f"  - {item}" for item in v)
        elif v is None:
            lines.append(f"{k}: null")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        else:
            lines.append(f"{k}: {v}")
    lines.append("---")
    return "\n".join(lines)


def find_record_by_hash(sha: str) -> Path | None:
    """Duplicate detection is by CONTENT HASH, not by path. Identical bytes = the
    same document already ingested, no matter what slug it landed under. Scan the
    store for a record whose `content_sha256` matches and return it, else None.
    This is what protects a reviewed record from a re-dropped original AND what
    lets two DIFFERENT exams sharing date+provider+type both be kept (their bytes
    differ, so neither shadows the other)."""
    for md in RECORDS.rglob("*.md"):
        head = md.read_text(encoding="utf-8", errors="ignore")[:2000]
        m = re.search(r"^content_sha256:\s*([0-9a-fA-F]{64})", head, re.M)
        if m and m.group(1).lower() == sha.lower():
            return md
    return None


def unique_slug(out_dir: Path, base_slug: str) -> str:
    """Two genuinely different documents can share date+provider+type (e.g. an
    echocardiogram and an abdomen ultrasound from the same provider on the same
    day). The base slug would collide, so append -2, -3, … until the path is free.
    A same-content re-drop never reaches here — it's caught by hash upstream."""
    slug = base_slug
    n = 2
    while (out_dir / f"{slug}.md").exists():
        slug = f"{base_slug}-{n}"
        n += 1
    return slug


def archive_inbox_file(path: Path) -> None:
    """Move a processed inbox original into data/archive/ so it can't sit in the
    inbox and be re-ingested on the next run. Kept verbatim; never deleted. Only
    files that actually live under the inbox are archived (explicit-path args and
    files already elsewhere are left alone)."""
    try:
        path.resolve().relative_to(INBOX.resolve())
    except ValueError:
        return  # not an inbox file — don't touch it
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    dest = ARCHIVE / path.name
    n = 1
    while dest.exists():  # never overwrite an existing archived original
        dest = ARCHIVE / f"{path.stem}.{n}{path.suffix}"
        n += 1
    shutil.move(str(path), str(dest))


def wipe_record(record_path: Path, slug: str) -> Path:
    """For an explicit --reprocess: move the existing record .md AND all its sibling
    artifacts ({slug}.source.*, {slug}.history-*.jpg, …) into
    data/archive/_replaced/<slug>/ before regenerating from the source. Auditable and
    reversible — nothing is deleted, and the source of truth stays in data/archive/.
    This is the ONE deliberate override of the anti-clobber guard."""
    dest = ARCHIVE / "_replaced" / slug
    n = 1
    while dest.exists():
        dest = ARCHIVE / "_replaced" / f"{slug}.{n}"
        n += 1
    dest.mkdir(parents=True, exist_ok=True)
    for f in sorted(record_path.parent.glob(f"{slug}.*")):
        shutil.move(str(f), str(dest / f.name))
    return dest


def ingest_one(path: Path, force: bool = False) -> None:
    is_pdf = path.suffix.lower() == ".pdf"
    raw = pdf_text(path) if is_pdf else ""
    digital = len(raw.strip()) > 50
    sha = hashlib.sha256(path.read_bytes()).hexdigest()

    if digital:
        rtype = classify(raw)
        rdate = guess_date(raw)
        provider = guess_provider(raw)
        patient = guess_name(raw)
        method = "pdftotext+deterministic-header"
        review_reasons = ["structured analyte extraction pending (no LLM lane chosen yet)"]
    else:
        rtype = classify(path.stem) or "other"  # fall back to filename keywords
        # a photo/scan: best-effort type from filename, defer the rest to vision
        if "inbody" in path.stem.lower():
            rtype = "inbody_scan"
        rdate = iso_date(path.stem)
        provider = guess_provider(path.stem)
        patient = None
        method = "needs-vision (no text layer)"
        review_reasons = ["photo/scan — needs a vision-capable LLM lane to extract"]

    rdate = rdate or "unknown-date"
    year = rdate[:4] if rdate != "unknown-date" else "unknown"
    base_slug = f"{rdate}-{slugify((provider or '') + '-' + rtype)}"
    out_dir = RECORDS / TYPE_DIRS[rtype] / year

    # Duplicate detection is by CONTENT HASH (not path): identical bytes = a
    # re-dropped original of a document already ingested. Skip it and archive —
    # the record (and any human review already invested in it) is safe. Two
    # DIFFERENT exams sharing date+provider+type hash differently, so neither is
    # mistaken for the other. `--reprocess` (force) is the deliberate exception.
    existing = find_record_by_hash(sha)
    if existing is not None and not force:
        print(f"  [SKIP-dup   ] {rtype:15} {rdate}  →  already ingested as "
              f"{existing.relative_to(ROOT)} (identical content hash); archived duplicate")
        archive_inbox_file(path)
        return

    if force and existing is not None:
        # Re-ingest a KNOWN document: wipe exactly the record whose hash matches
        # (kept in _replaced/) and regenerate it at its own slug/location.
        slug = existing.stem
        out_dir = existing.parent
        backup = wipe_record(existing, slug)
        print(f"  [reprocess  ] wiped old {slug} → {backup.relative_to(ROOT)}/")
    else:
        # Fresh document (or forced re-ingest of one never seen): claim a slug that
        # doesn't collide with a DIFFERENT existing record.
        slug = unique_slug(out_dir, base_slug)
    record_path = out_dir / f"{slug}.md"

    out_dir.mkdir(parents=True, exist_ok=True)
    src_ext = path.suffix.lower()          # keep JPG a .jpg, PDF a .pdf — no fake .pdf
    source_name = f"{slug}.source{src_ext}"

    front = yaml_block({
        "schema_version": SCHEMA_VERSION,
        "type": rtype,
        "date": rdate,
        "provider": provider,
        "patient": patient,
        "source_file": source_name,
        "original_filename": path.name,
        "extraction_method": method,
        "content_sha256": sha,
        "needs_review": True,
        "review_reasons": review_reasons,
        "structured": "pending",
    })

    body = ["", "## Structured",
            "_(pending — the LLM structurer fills this once an access lane is chosen;",
            "on the subscription, Claude Code does it by hand for now)_", ""]
    if digital:
        body += ["## Raw extracted text (pdftotext)", "", "```", raw.strip(), "```", ""]
    else:
        body += ["## Note", "",
                 "No text layer. This is a photo/scan — vision extraction required.", ""]

    record_path.write_text(front + "\n" + "\n".join(body), encoding="utf-8")
    # keep the original verbatim next to the record (copy), THEN archive the inbox
    # original so it can't be re-ingested (move) — belt and suspenders.
    (out_dir / source_name).write_bytes(path.read_bytes())
    archive_inbox_file(path)

    flag = "digital" if digital else "PHOTO/scan"
    rel = record_path.relative_to(ROOT)
    print(f"  [{flag:10}] {rtype:15} {rdate}  →  {rel}")


def main() -> None:
    argv = sys.argv[1:]
    force = False
    if argv and argv[0] in ("--reprocess", "--force", "-f"):
        force = True          # deliberate re-ingest: wipe existing records + regenerate
        argv = argv[1:]
    args = [Path(a) for a in argv]
    if args:
        files = args
    elif INBOX.exists():
        files = sorted(p for p in INBOX.iterdir()
                       if p.is_file() and p.suffix.lower() in INGEST_EXTS)
    else:
        files = []
    if not files:
        sys.exit(f"No ingestible files ({', '.join(INGEST_EXTS)}). "
                 f"Put files in {INBOX} or pass a path.")
    mode = "Reprocessing" if force else "Ingesting"
    print(f"{mode} {len(files)} file(s) → data/records/  (no network, no cost)\n")
    for f in files:
        ingest_one(f, force=force)
    print("\nDone. Records are git-ignored (data/). Review with your editor;")
    print("the `## Structured` sections are the seam the LLM structurer fills.")


if __name__ == "__main__":
    main()
