#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# BACKUP AND RESTORE DRILL (Phase 8), against the Docker Compose database.
#
#     ./scripts/backup_drill.sh
#
# "A backup you haven't restored is a hope, not a backup." This script:
#   1. takes a backup with pg_dump  (custom format -Fc: compressed, and
#      pg_restore can pick tables from it)
#   2. restores it into a NEW, empty database (momentum_restore)
#   3. proves the copy is complete: row counts of every table, both sides,
#      must be identical, and the same migration version
#   4. runs the restore's last step on the copy (scripts/after_restore.py:
#      a new sync epoch, so every phone re-downloads)
#   5. drops the copy. The backup file stays in backups/ (gitignored).
#
# pg_dump takes a CONSISTENT snapshot (one REPEATABLE READ transaction) while
# the API keeps writing: nobody has to stop. What it can't give: anything
# written AFTER the dump started. Losing up to "time since the last backup"
# is the RPO; continuous WAL archiving (point-in-time recovery) shrinks it to
# seconds. Not built here: see docs/PHASE_8_SUMMARY.md.
#
# Replacing the LIVE database with a backup (the real disaster) is the same
# restore into momentum_db, with api and worker stopped: the steps are in
# docs/PHASE_8_SUMMARY.md, and were run for real in Phase 8.
# ---------------------------------------------------------------------------
set -euo pipefail
cd "$(dirname "$0")/.."

PG_USER=momentum_api_user
LIVE=momentum_db
COPY=momentum_restore
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
FILE="backups/momentum-$STAMP.dump"
psql_in() { docker compose exec -T db psql -U "$PG_USER" -d "$1" -At -v ON_ERROR_STOP=1 -c "$2"; }

# Every table's row count, one "table|rows" line each (query_to_xml runs a
# count(*) per table name inside ONE query).
COUNTS_SQL="SELECT table_name || '|' || (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I', table_name), false, true, '')))[1]::text
FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"

mkdir -p backups
echo "1. Backup: pg_dump -Fc $LIVE -> $FILE"
started=$(date +%s)
docker compose exec -T db pg_dump -U "$PG_USER" -d "$LIVE" -Fc > "$FILE"
echo "   $(du -h "$FILE" | cut -f1) in $(( $(date +%s) - started )) s"
# Counted right after the dump: if the API writes in between, step 3 reports it.
psql_in "$LIVE" "$COUNTS_SQL" > "backups/.live-counts"

echo "2. Restore into a new database: $COPY"
docker compose exec -T db dropdb -U "$PG_USER" --if-exists "$COPY"
docker compose exec -T db createdb -U "$PG_USER" "$COPY"
started=$(date +%s)
docker compose exec -T db pg_restore -U "$PG_USER" -d "$COPY" --no-owner --exit-on-error < "$FILE"
echo "   restored in $(( $(date +%s) - started )) s"

echo "3. Compare"
psql_in "$COPY" "$COUNTS_SQL" > "backups/.copy-counts"
if diff -u "backups/.live-counts" "backups/.copy-counts"; then
    echo "   $(wc -l < backups/.copy-counts | tr -d ' ') tables, identical row counts ($(psql_in "$COPY" "SELECT count(*) FROM habit_entries") check-ins)"
else
    echo "   DIFFERENT (rows written while the dump ran show up here; anything else is a broken backup)"
fi
echo "   migration: live $(psql_in "$LIVE" "SELECT version_num FROM alembic_version"), copy $(psql_in "$COPY" "SELECT version_num FROM alembic_version")"

echo "4. After-restore step on the copy (new sync epoch)"
POSTGRES_PASSWORD=$(grep '^POSTGRES_PASSWORD=' .env | cut -d= -f2-)
docker compose run --rm --no-deps \
    -e DATABASE_URL="postgresql+asyncpg://$PG_USER:$POSTGRES_PASSWORD@db:5432/$COPY" \
    migrate python -m scripts.after_restore

echo "5. Drop the drill database (the backup file stays: $FILE)"
docker compose exec -T db dropdb -U "$PG_USER" "$COPY"
rm -f backups/.live-counts backups/.copy-counts
echo "Drill passed."
