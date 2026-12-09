#!/usr/bin/env bash
# Nightly encrypted backup: database dump and the document volume, each piped
# straight into age. Nothing unencrypted touches the disk.
#   BACKUP_DIR        where encrypted files go (default /var/backups/leesburg-verify)
#   AGE_RECIPIENT     public key (age1...) or AGE_RECIPIENT_FILE with one per line
#   KEEP_DAYS         delete encrypted backups older than this (default 35)
# Cron example (root), 02:30 daily:
#   30 2 * * * cd /opt/leesburg-verify && AGE_RECIPIENT_FILE=/etc/leesburg-verify/backup.pub deploy/scripts/backup.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.prod.yml)
[ "${VERIFY_DEMO:-}" = "1" ] && COMPOSE=(docker compose)
BACKUP_DIR="${BACKUP_DIR:-/var/backups/leesburg-verify}"
KEEP_DAYS="${KEEP_DAYS:-35}"
if [ -n "${AGE_RECIPIENT_FILE:-}" ]; then RECIPIENT=(-R "$AGE_RECIPIENT_FILE"); else RECIPIENT=(-r "${AGE_RECIPIENT:?set AGE_RECIPIENT or AGE_RECIPIENT_FILE}"); fi
command -v age >/dev/null || { echo "age is not installed (apt install age)" >&2; exit 1; }

umask 077
mkdir -p "$BACKUP_DIR"
stamp="$(date +%Y%m%d-%H%M%S)"
db_out="$BACKUP_DIR/db-$stamp.dump.age"
docs_out="$BACKUP_DIR/documents-$stamp.tar.age"

"${COMPOSE[@]}" exec -T db pg_dump -U verify_owner -d verify --format=custom --no-password | age "${RECIPIENT[@]}" -o "$db_out.partial"
mv "$db_out.partial" "$db_out"
"${COMPOSE[@]}" exec -T backend tar -C /data -cf - . | age "${RECIPIENT[@]}" -o "$docs_out.partial"
mv "$docs_out.partial" "$docs_out"

# A dump smaller than this is almost certainly a failed dump.
[ "$(wc -c < "$db_out")" -gt 2000 ] || { echo "backup looks empty" >&2; exit 1; }
find "$BACKUP_DIR" -name '*.age' -mtime +"$KEEP_DAYS" -delete
echo "backup complete: $(basename "$db_out") $(basename "$docs_out")"
