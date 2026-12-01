#!/usr/bin/env bash
# O3.6 local test: a deploy (start.sh) does not migrate unless AUTO_MIGRATE=True, and the gated job
# refuses without backup id, approver and confirmation. Uses stub python/gunicorn; touches no database.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
log="$tmp/calls.log"
printf '#!/bin/sh\necho "python $*" >> "%s"\n' "$log" > "$tmp/python"
printf '#!/bin/sh\necho "gunicorn $*" >> "%s"\n' "$log" > "$tmp/gunicorn"
chmod +x "$tmp/python" "$tmp/gunicorn"
fail=0
check() { if [ "$2" = "ok" ]; then echo "PASS $1"; else echo "FAIL $1"; fail=1; fi; }
run_start() { : > "$log"; ( PATH="$tmp:$PATH" DJANGO_DEBUG=False "$@" bash "$root/scripts/start.sh" >/dev/null 2>&1 ) || true; }
migrated() { grep -q 'manage.py migrate' "$log" && echo yes || echo no; }
served() { grep -q '^gunicorn' "$log" && echo yes || echo no; }

run_start env -u AUTO_MIGRATE;           [ "$(migrated)" = no ] && [ "$(served)" = yes ] && check "start.sh, AUTO_MIGRATE unset: no migrate, serves" ok || check "start.sh, AUTO_MIGRATE unset" bad
run_start env AUTO_MIGRATE=False;        [ "$(migrated)" = no ] && [ "$(served)" = yes ] && check "start.sh, AUTO_MIGRATE=False: no migrate, serves" ok || check "start.sh, AUTO_MIGRATE=False" bad
run_start env AUTO_MIGRATE=True;         [ "$(migrated)" = yes ] && check "start.sh, AUTO_MIGRATE=True: migrates (local/CI opt-in)" ok || check "start.sh, AUTO_MIGRATE=True" bad

gated() { : > "$log"; ( PATH="$tmp:$PATH" "$@" bash "$root/scripts/migrate-gated.sh" >/dev/null 2>&1 ); }
gated env -u MIGRATE_BACKUP_ID -u MIGRATE_APPROVED_BY -u MIGRATE_CONFIRM && rc=0 || rc=$?
[ "$rc" = 2 ] && [ "$(migrated)" = no ] && check "gated job refuses with nothing set" ok || check "gated job refuses with nothing set" bad
gated env MIGRATE_BACKUP_ID=b1 MIGRATE_APPROVED_BY=owner MIGRATE_CONFIRM=yes && rc=0 || rc=$?
[ "$rc" = 2 ] && [ "$(migrated)" = no ] && check "gated job refuses wrong confirmation" ok || check "gated job refuses wrong confirmation" bad
gated env MIGRATE_APPROVED_BY=owner MIGRATE_CONFIRM=I-HAVE-A-VERIFIED-BACKUP && rc=0 || rc=$?
[ "$rc" = 2 ] && [ "$(migrated)" = no ] && check "gated job refuses without backup id" ok || check "gated job refuses without backup id" bad
gated env MIGRATE_BACKUP_ID=b1 MIGRATE_APPROVED_BY=owner MIGRATE_CONFIRM=I-HAVE-A-VERIFIED-BACKUP MIGRATE_TARGET="inventory 0007" && rc=0 || rc=$?
[ "$rc" = 0 ] && grep -q 'migrate --noinput inventory 0007' "$log" && check "gated job migrates the staged target when approved" ok || check "gated job approved run" bad
gated env MIGRATE_BACKUP_ID=b1 MIGRATE_APPROVED_BY=owner MIGRATE_CONFIRM=I-HAVE-A-VERIFIED-BACKUP MIGRATE_DRY_RUN=1 && rc=0 || rc=$?
[ "$rc" = 0 ] && ! grep -q 'migrate --noinput' "$log" && check "gated job dry run applies nothing" ok || check "gated job dry run" bad
exit $fail
