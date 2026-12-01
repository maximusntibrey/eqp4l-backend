#!/usr/bin/env bash
# O3.6 gated manual migrate job. The service itself never migrates in production (AUTO_MIGRATE off);
# this is the only approved way to apply migrations there. Run it in the host's one-off shell
# (Railway shell/run) for the target environment, ONLY after a verified backup and the owner's approval.
#
# Required env (the script refuses without all of them):
#   MIGRATE_BACKUP_ID    id/filename of the verified backup taken for this release (logged)
#   MIGRATE_APPROVED_BY  who approved this run (owner approval, B11.5 for CR1)
#   MIGRATE_CONFIRM      must equal: I-HAVE-A-VERIFIED-BACKUP
# Optional:
#   MIGRATE_TARGET       "<app> <migration>" for a staged release, e.g. "inventory 0007"; default: all
#   MIGRATE_DRY_RUN=1    print the plan only, apply nothing
# Usage: MIGRATE_BACKUP_ID=... MIGRATE_APPROVED_BY=... MIGRATE_CONFIRM=I-HAVE-A-VERIFIED-BACKUP bash scripts/migrate-gated.sh
set -euo pipefail
cd "$(dirname "$0")/.."

for v in MIGRATE_BACKUP_ID MIGRATE_APPROVED_BY; do
  if [ -z "${!v:-}" ]; then echo "refusing: ${v} is not set (verified backup and owner approval are required)" >&2; exit 2; fi
done
if [ "${MIGRATE_CONFIRM:-}" != "I-HAVE-A-VERIFIED-BACKUP" ]; then
  echo "refusing: set MIGRATE_CONFIRM=I-HAVE-A-VERIFIED-BACKUP after verifying the backup" >&2; exit 2
fi

target=()
if [ -n "${MIGRATE_TARGET:-}" ]; then read -r -a target <<< "${MIGRATE_TARGET}"; fi

echo "== heads before =="
python manage.py showmigrations --plan | grep -v '^ \[X\]' | head -n 60 || true
echo "== plan =="
python manage.py migrate --plan "${target[@]}"
if [ "${MIGRATE_DRY_RUN:-0}" = "1" ]; then echo "dry run: nothing applied"; exit 0; fi

start=$SECONDS
python manage.py migrate --noinput "${target[@]}"
echo "== applied in $((SECONDS - start))s =="
python manage.py showmigrations inventory | tail -n 4
echo "DEPLOYMENT_LOG row: backup=${MIGRATE_BACKUP_ID} approved_by=${MIGRATE_APPROVED_BY} target=${MIGRATE_TARGET:-all} at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
