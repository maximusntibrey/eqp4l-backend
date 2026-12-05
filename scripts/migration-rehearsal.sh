#!/usr/bin/env bash
# O3.8 migration rehearsal. Restores a dump into a THROWAWAY database on the local compose "db"
# service, runs the CR1 migrations (inventory 0003-0007, then the rest), diffs row counts, times each
# stage and proves the rollback path. It never touches the real local database or any hosted database.
#
# Usage: bash scripts/migration-rehearsal.sh backups/<file>.dump [report_dir]
# Env:   REHEARSAL_STAGE1 (default "inventory 0007")  first target, the CR1 destructive step
#        REHEARSAL_FULL   (default 1)                 then migrate everything else (0 = stage 1 only)
#        REHEARSAL_REVERSE (default 1)                try reversing inventory to 0002 (informational)
# Needs: docker compose up -d db (the db service must be running); Docker image "web" is built.
#        The local db is PostgreSQL 18 (compose image postgres:18), matching production 18.7. A dump
#        taken from PG16 restores fine into 18 with pg_restore; the db volume itself must be the PG18 one.
# The production-copy run waits for O3.7 (hosted backup) and owner approval B11.5.
set -euo pipefail
cd "$(dirname "$0")/.."
dump="${1:?usage: migration-rehearsal.sh <dump file> [report_dir]}"
test -s "$dump" || { echo "dump missing or empty: $dump" >&2; exit 1; }
stamp="$(date +%Y%m%d-%H%M%S)"
report="${2:-backups/rehearsal-${stamp}}"
mkdir -p "$report"
scratch="rehearsal_${stamp//-/_}"
stage1="${REHEARSAL_STAGE1:-inventory 0007}"
full="${REHEARSAL_FULL:-1}"
reverse="${REHEARSAL_REVERSE:-1}"

# Refuse anything that is not the local compose database.
if [ -n "${DATABASE_URL:-}" ] && [[ "${DATABASE_URL}" != *"@db:"* && "${DATABASE_URL}" != *"localhost"* && "${DATABASE_URL}" != *"127.0.0.1"* ]]; then
  echo "refusing: DATABASE_URL in the environment points away from the local compose db" >&2; exit 1
fi

pgpw="$(docker compose exec -T db printenv POSTGRES_PASSWORD | tr -d '\r')"
pguser="$(docker compose exec -T db printenv POSTGRES_USER | tr -d '\r')"
sql() { docker compose exec -T db sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d $1 -tA"; }
cleanup() { echo "DROP DATABASE IF EXISTS ${scratch};" | sql postgres >/dev/null 2>&1 || true; }
trap cleanup EXIT

counts() { # prints "table<TAB>rows" for every public base table, sorted
  sql "$1" <<'SQL'
SELECT table_name || E'\t' || (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', table_schema, table_name), false, true, '')))[1]::text
FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1;
SQL
}
restore() {
  echo "CREATE DATABASE ${scratch};" | sql postgres >/dev/null
  docker compose exec -T db sh -c "pg_restore -U \"\$POSTGRES_USER\" -d ${scratch} --no-owner" < "$dump"
}
manage() { # run manage.py against the scratch DB only
  docker compose run --rm --no-deps -T \
    -e "DATABASE_URL=postgres://${pguser}:${pgpw}@db:5432/${scratch}" -e AUTO_MIGRATE=False \
    web python manage.py "$@"
}
stage() { # stage <name> <manage args...>
  local name="$1"; shift
  local t0=$SECONDS
  manage "$@" > "${report}/${name}.log" 2>&1 || { echo "FAILED stage ${name}; see ${report}/${name}.log" >&2; tail -n 30 "${report}/${name}.log" >&2; exit 1; }
  echo "${name}: $((SECONDS - t0))s" | tee -a "${report}/timings.txt"
  counts "${scratch}" > "${report}/after-${name}.tsv"
  diff "${report}/before.tsv" "${report}/after-${name}.tsv" > "${report}/diff-${name}.txt" || true
}

echo "dump: ${dump}  scratch: ${scratch}  report: ${report}"
restore
counts "${scratch}" > "${report}/before.tsv"
sql "${scratch}" <<< "SELECT app || ' ' || max(name) FROM django_migrations GROUP BY app ORDER BY 1;" > "${report}/heads-before.txt"
echo "tables before: $(wc -l < "${report}/before.tsv")"

# shellcheck disable=SC2086
stage stage1 migrate ${stage1} --noinput
if [ "$full" = "1" ]; then stage full migrate --noinput; fi
sql "${scratch}" <<< "SELECT app || ' ' || max(name) FROM django_migrations GROUP BY app ORDER BY 1;" > "${report}/heads-after.txt"

if [ "$reverse" = "1" ]; then
  if manage migrate inventory 0002 --noinput > "${report}/reverse.log" 2>&1; then
    echo "reverse migration inventory -> 0002: succeeded (legacy columns return empty; data is NOT recoverable this way)" | tee -a "${report}/timings.txt"
  else
    echo "reverse migration inventory -> 0002: REFUSED or failed (expected for a column drop); see reverse.log" | tee -a "${report}/timings.txt"
  fi
fi

# Rollback proof: the dump is the rollback. Rebuild the scratch DB from it and require identical counts.
cleanup
restore
counts "${scratch}" > "${report}/after-rollback.tsv"
if diff -q "${report}/before.tsv" "${report}/after-rollback.tsv" >/dev/null; then
  echo "rollback from dump: counts identical to before (proven)" | tee -a "${report}/timings.txt"
else
  echo "rollback from dump: COUNTS DIFFER" | tee -a "${report}/timings.txt"; exit 1
fi

echo "--- count changes after migrations (before -> after) ---"
diff "${report}/before.tsv" "${report}/after-${full/#1/full}.tsv" 2>/dev/null || diff "${report}/before.tsv" "${report}/after-stage1.tsv" || true
echo "report written to ${report} (before.tsv, after-*.tsv, diff-*.txt, heads-*.txt, timings.txt, *.log)"
