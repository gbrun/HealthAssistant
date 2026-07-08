#!/usr/bin/env bash
# backup.sh — compress data/ and copy to remote backup destination via scp.
# Configure BACKUP_DEST in .env before running.
#
#   bash backup.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="$SCRIPT_DIR/data"
LOG_FILE="$SCRIPT_DIR/backup.log"
ENV_FILE="$SCRIPT_DIR/.env"

# Load BACKUP_DEST from .env
if [[ ! -f "$ENV_FILE" ]]; then
  echo "Error: .env not found. Copy .env.example to .env and set BACKUP_DEST." >&2
  exit 1
fi
BACKUP_DEST="$(grep -E '^BACKUP_DEST=' "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
if [[ -z "${BACKUP_DEST:-}" ]]; then
  echo "Error: BACKUP_DEST not set in .env. Example:" >&2
  echo "  BACKUP_DEST=casulobot@mac-mini.local:/Volumes/MacMiniDock/Backup" >&2
  exit 1
fi

if [[ ! -d "$DATA_DIR" ]]; then
  echo "Error: data/ not found at $DATA_DIR" >&2
  exit 1
fi

TIMESTAMP="$(date +%Y-%m-%d_%H%M%S)"
ARCHIVE_NAME="health-backup-$TIMESTAMP.tar.gz"
TMP_ARCHIVE="/tmp/$ARCHIVE_NAME"

echo "Compressing data/ → $ARCHIVE_NAME"
tar -czf "$TMP_ARCHIVE" \
  --exclude='.garmin_tokens' \
  --exclude='.ask-slice.md' \
  --exclude='signals.db.bak-*' \
  --exclude='.DS_Store' \
  -C "$SCRIPT_DIR" \
  data/

SIZE="$(du -sh "$TMP_ARCHIVE" | cut -f1)"
echo "Archive size: $SIZE"

echo "Uploading to $BACKUP_DEST ..."
scp "$TMP_ARCHIVE" "$BACKUP_DEST/$ARCHIVE_NAME"

rm "$TMP_ARCHIVE"

printf '%s  archive=%s  size=%s  dest=%s\n' \
  "$(date -Iseconds)" "$ARCHIVE_NAME" "$SIZE" "$BACKUP_DEST" \
  | tee -a "$LOG_FILE"

echo "Done."
