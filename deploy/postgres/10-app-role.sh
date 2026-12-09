#!/bin/sh
# Runs once, when the database volume is first created.
# The owner role (POSTGRES_USER) runs migrations. The application connects as
# a second role that cannot change the schema or rewrite the audit log.
set -eu
if [ -n "${APP_DB_PASSWORD_FILE:-}" ]; then
	APP_DB_PASSWORD="$(cat "$APP_DB_PASSWORD_FILE")"
fi
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD or APP_DB_PASSWORD_FILE is required}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v pw="$APP_DB_PASSWORD" <<'SQL'
CREATE ROLE verify_app LOGIN PASSWORD :'pw' NOSUPERUSER NOCREATEDB NOCREATEROLE;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE :"DBNAME" TO verify_app;
SQL
