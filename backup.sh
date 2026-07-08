#!/usr/bin/env bash
# backup.sh — snapshot data/ to ~/Backups/HealthAssistant/<timestamp>/
# Run manually: bash backup.sh
# Override destination: BACKUP_DIR=/Volumes/ExternalDisk bash backup.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="$SCRIPT_DIR/data"
LOG_FILE="$SCRIPT_DIR/backup.log"
DEST_ROOT="${BACKUP_DIR:-$HOME/Backups/HealthAssistant}"
TIMESTAMP="$(date +%Y-%m-%d_%H%M%S)"
DEST="$DEST_ROOT/$TIMESTAMP"

if [[ ! -d "$DATA_DIR" ]]; then
  echo "Error: data/ not found at $DATA_DIR" >&2
  exit 1
fi

echo "Backing up $DATA_DIR → $DEST"
mkdir -p "$DEST"

rsync -a --progress \
  --exclude '.garmin_tokens/' \
  --exclude '.ask-slice.md' \
  --exclude 'signals.db.bak-*' \
  --exclude '.DS_Store' \
  "$DATA_DIR/" "$DEST/"

FILE_COUNT="$(find "$DEST" -type f | wc -l | tr -d ' ')"
SIZE="$(du -sh "$DEST" | cut -f1)"

printf '%s  dest=%s  files=%s  size=%s\n' \
  "$(date -Iseconds)" "$DEST" "$FILE_COUNT" "$SIZE" \
  | tee -a "$LOG_FILE"

echo "Done. Last run logged to backup.log"
