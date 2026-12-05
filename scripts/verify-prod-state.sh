#!/usr/bin/env bash
# O3.3 READ-ONLY production facts check. Run it only with the owner's go-ahead, inside the production
# service's one-off shell (e.g. Railway shell), never from CI. It writes nothing: it lists migrations,
# asks the database for its version and inspects the media mount. Paste the output into DEPLOYMENT_LOG.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "== image/revision =="; echo "RAILWAY_GIT_COMMIT_SHA=${RAILWAY_GIT_COMMIT_SHA:-unset} RAILWAY_ENVIRONMENT_NAME=${RAILWAY_ENVIRONMENT_NAME:-unset}"
echo "== flags (values that are safe to print) =="; echo "AUTO_MIGRATE=${AUTO_MIGRATE:-unset} DJANGO_DEBUG=${DJANGO_DEBUG:-unset} MEDIA_ROOT=${MEDIA_ROOT:-unset}"
echo "== migration state (applied [X], unapplied [ ]) =="; python manage.py showmigrations inventory branches roles stock_ledger transfers sales
echo "== unapplied plan =="; python manage.py migrate --plan | head -n 40
echo "== postgres version =="; python manage.py shell -c "from django.db import connection as c; cur=c.cursor(); cur.execute('SHOW server_version'); print(cur.fetchone()[0])"
echo "== media volume =="; python - <<'PY'
import os, shutil
root = os.environ.get("MEDIA_ROOT", "media")
print("MEDIA_ROOT:", root, "exists:", os.path.isdir(root))
mounts = [l.split()[1] for l in open("/proc/mounts") if root.startswith(l.split()[1]) and l.split()[1] != "/"] if os.path.exists("/proc/mounts") else []
print("mount points covering MEDIA_ROOT:", mounts or "none (not a separate volume: files are lost on redeploy)")
if os.path.isdir(root):
    u = shutil.disk_usage(root); print("disk total/used MB:", u.total // 2**20, u.used // 2**20)
PY
