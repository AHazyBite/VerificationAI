#!/usr/bin/env bash
# Restore an encrypted backup made by backup.sh.
#   deploy/scripts/restore.sh <db-*.dump.age> [documents-*.tar.age]
#   AGE_IDENTITY_FILE   private key file (kept offline; bring it only for a restore)
#   TARGET_DB           database to restore into (default verify_restore_test)
# By default this restores into a scratch database so a restore test never
# touches live data. To replace the live database, stop backend and worker and
# run with TARGET_DB=verify CONFIRM_OVERWRITE=yes.
set -euo pipefail
cd "$(dirname "$0")/../.."
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.prod.yml)
[ "${VERIFY_DEMO:-}" = "1" ] && COMPOSE=(docker compose)
db_file="${1:?usage: restore.sh <db dump .age> [documents .age]}"
docs_file="${2:-}"
identity="${AGE_IDENTITY_FILE:?set AGE_IDENTITY_FILE to the backup private key}"
target="${TARGET_DB:-verify_restore_test}"

if [ "$target" = "verify" ] && [ "${CONFIRM_OVERWRITE:-}" != "yes" ]; then
	echo "Refusing to overwrite the live database. Set CONFIRM_OVERWRITE=yes if you mean it." >&2
	exit 1
fi

psql_owner() { "${COMPOSE[@]}" exec -T db psql -v ON_ERROR_STOP=1 -U verify_owner "$@"; }
psql_owner -d postgres -c "DROP DATABASE IF EXISTS \"$target\" WITH (FORCE)" -c "CREATE DATABASE \"$target\" OWNER verify_owner"
age -d -i "$identity" "$db_file" | "${COMPOSE[@]}" exec -T db pg_restore -U verify_owner -d "$target" --no-owner --exit-on-error
echo "database restored into $target"
psql_owner -d "$target" -Atc "SELECT 'patients: ' || count(*) FROM patients" -c "SELECT 'verification runs: ' || count(*) FROM verification_runs" -c "SELECT 'audit entries: ' || count(*) FROM audit_log"

if [ -n "$docs_file" ]; then
	if [ "$target" = "verify" ]; then
		age -d -i "$identity" "$docs_file" | "${COMPOSE[@]}" exec -T backend tar -C /data -xf -
		echo "documents restored"
	else
		echo "documents in backup: $(age -d -i "$identity" "$docs_file" | tar -tf - | wc -l | tr -d ' ') entries (listed only; not extracted in a restore test)"
	fi
fi
