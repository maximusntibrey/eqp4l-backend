# Host-Agnostic Runbook

> Revised for change requests CR1 to CR9. Sections marked planned carry a task ID from the workspace-root `tasks.md` and are not in place yet.

## Environments

- Local: Docker Compose with debug enabled.
- Staging-equivalent: `docker compose -f docker-compose.yml -f docker-compose.staging.yml`.
- Production: Railway project `test-production`; backend `eqp4l-backend`, frontend `p4l-inventory`.

Railway uses the existing PostgreSQL service `Postgres` through `${{Postgres.DATABASE_URL}}`. Backend uploads use Django `FileSystemStorage` on a Railway Volume intended to be mounted at `/data` (`MEDIA_ROOT=/data/media`); no object-storage bucket is used. Public domains are `eqp4l-backend-production.up.railway.app` and `p4l-inventory-production.up.railway.app`. Confirm the actual volume mount in Railway before release.

The deployment target is `main` for both services (verified with the Railway CLI). Production variables belong in Railway's variable store, never in git. The backend `DJANGO_ALLOWED_HOSTS` must include `healthcheck.railway.app` and `PORT` must match the domain target port (8080). The frontend `VITE_API_URL` must be set before its build and changes require a redeploy.

## Production release gate

Take a verified database-and-volume backup before loading real data and before every production deployment or migration. Railway Trial cannot create backups; use `scripts/backup.sh` / `scripts/backup.ps1` against the hosted database until a Railway backup is available.

## Backup before migrate and the migration approval gate

Verified state: production was set to `AUTO_MIGRATE=True`, so every deploy of `main` migrates automatically, and hosted backups are not in place (only local scripts). The code default is off and the gated job exists (O3.6), but until the owner switches the production variable to `False`, do not merge a release containing a destructive migration to `main`.

Procedure for any release that migrates (planned O3.6, O3.7, O3.8; owner approval B11.5):

1. Confirm what production runs: migration head (is inventory 0007 applied?), Postgres version, volume path (O3.3). Record it in `docs/DEPLOYMENT_LOG.md`.
2. Take a verified backup of the database and the media volume (`scripts/backup.ps1` until the hosted backup exists, O3.7).
3. Rehearse on a throwaway restore of that dump: run the migrations, compare counts before and after, time it, prove the rollback (O3.8). For CR1 this is inventory 0003 to 0007 and the later brand move; the price-range backfill (B12.7) and sale-line snapshot backfill (B13.8) follow the same rule.
4. Owner reads the dry-run report and approves in writing (B11.5). Without approval no run.
5. Set `AUTO_MIGRATE=False` on the production service (owner action) and run the migration from the gated job `scripts/migrate-gated.sh` after step 2 (O3.6; see `docs/RAILWAY.md`). It refuses without `MIGRATE_BACKUP_ID`, `MIGRATE_APPROVED_BY` and `MIGRATE_CONFIRM=I-HAVE-A-VERIFIED-BACKUP`. Run it first with `MIGRATE_DRY_RUN=1`, then with `MIGRATE_TARGET="inventory 0007"` style targets so the destructive 0007 column drop is released separately, after the earlier steps are verified (B11.6).
6. Smoke test, then record the backup id and the result in the deployment log (the job prints the row to paste).

### Production facts check (O3.3, read-only, needs owner go-ahead)

Inside the production service's one-off shell run `bash scripts/verify-prod-state.sh`. It writes nothing: it prints the commit, the `AUTO_MIGRATE`/`DEBUG`/`MEDIA_ROOT` values, the migration state per app (is inventory 0007 applied?), the unapplied plan, the Postgres version and whether `MEDIA_ROOT` sits on a separate mount. Paste the output into `docs/DEPLOYMENT_LOG.md`; each mismatch with the docs becomes a task.

### Migration rehearsal on a restored copy (O3.8)

```
docker compose up -d db
bash scripts/migration-rehearsal.sh backups/<dump>.dump [report_dir]
```

It restores the dump into a throwaway database on the local compose `db` (refuses any other target), records row counts per table, runs `migrate inventory 0007` and then the rest, times each stage, diffs counts after each stage, tries the reverse migration (informational: a column drop cannot return data) and finally proves the real rollback: rebuild the throwaway database from the dump and require identical counts. The report folder (default `backups/rehearsal-<stamp>/`) holds `before.tsv`, `after-*.tsv`, `diff-*.txt`, `heads-*.txt`, `timings.txt` and the migrate logs. The scratch database is always dropped. Knobs: `REHEARSAL_STAGE1`, `REHEARSAL_FULL`, `REHEARSAL_REVERSE`. The dump must be an old one (inventory before 0003) to exercise 0003-0007. The production-copy run is blocked until the hosted backup exists (O3.7) and the owner approves (B11.5); never point it at a hosted database.

### Local upgrade from PostgreSQL 16 to 18

Local compose, CI and the rehearsal use `postgres:18` (production is 18.7). The official image from 18 onward stores data in `/var/lib/postgresql/18/docker` and declares its volume at `/var/lib/postgresql` (not `/var/lib/postgresql/data`); a PG16 data directory cannot be opened by PG18. Compose therefore uses a new named volume `pgdata18` mounted at `/var/lib/postgresql`; the old `pgdata` volume is never touched by the new file. To keep local data (run from this folder, before starting the new db; the old PG16 container must still be running or be started from the old compose file):

1. Dump from the old container: `docker compose exec -T db pg_dump -U eqp4l -Fc eqp4l > backups/pg16-local.dump` (use your `POSTGRES_USER`/`POSTGRES_DB`; `scripts/backup.sh` / `scripts/backup.ps1` also work). Check the file is not empty.
2. Stop the old container: `docker compose stop db` (this keeps the `pgdata` volume).
3. Pull the new compose file (image `postgres:18`, volume `pgdata18`) and start only the db: `docker compose up -d db`. It initialises an empty PG18 database.
4. Restore: `docker compose exec -T db pg_restore -U eqp4l -d eqp4l --no-owner --clean --if-exists < backups/pg16-local.dump`, then `docker compose up -d`.
5. Verify (`/health/`, log in, row counts). Only after that may the owner delete the old volume (`docker volume rm <project>_pgdata`). Nothing here requires `docker compose down -v`; never run it before the dump is verified. If you do not need the old data, `docker compose up` simply starts an empty seeded PG18 database.

## Day 15 backend pieces (built; hosting steps still open)

- Overdue reminders (B17.1): `python manage.py send_overdue_reminders`. An in-transit assignment or transfer older than `DISPATCH_OVERDUE_HOURS` (default 48) sends one in-app reminder to the receiving admins and the sending admins; reruns send nothing twice. Run it once or twice a day on the same cron service (hosting step needs the owner's go-ahead).
- Store accounts purge (BST2.1, BST2.2): `python manage.py purge_unverified_shop_accounts` (optional `--days N`, `--dry-run`). Deletes store customer accounts whose phone number was never verified within 30 days and guest carts untouched for 30 days. Run it once a day on the same cron service (hosting step needs the owner's go-ahead). Store sign-in SMS goes through `SHOP_SMS_BACKEND`: `fake` keeps codes in memory only, so real customers cannot receive a code until the owner supplies Hubtel keys and the Hubtel adapter is wired (a gate).
- Scheduled reports: `python manage.py run_scheduled_reports` (optional `--now <ISO time>`). It makes yesterday's daily report, last week's (Monday to Sunday) and last month's, for every active branch and for all branches, as PDF, CSV and XLSX, stored once in `reports_generatedreport` (append-only, SHA-256 checked on download). It catches up missed runs (7 days, 4 weeks, 3 months), refuses to overlap (PostgreSQL advisory lock) and a rerun creates nothing twice. A failure writes `reports_reportrunlog`, raises an in-app alert to the Super Admins and exits non-zero. The Railway cron service that calls it (once a day at 00:30 Africa/Accra) is the O3.11 hosting step and needs the owner's go-ahead.
- Customer data: `customer_retention [--days N] [--dry-run]` (monthly), `customer_export CUS-000012`, `customer_erase CUS-000012 --reason "..."`; policy in `docs/DATA_PROTECTION.md`. `CUSTOMER_RETENTION_DAYS` defaults to 2555 (placeholder).
- Receipt e-mail: set `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL`. Without `EMAIL_HOST` the e-mail channel answers `not_configured` and the secure link still works. `RECEIPT_LINK_BASE` is the public page of the frontend (links become `<base>/r/<token>`). `THROTTLE_PUBLIC_MISS` (default `10/min`) limits failed link lookups per address.

## Scheduler (planned, O3.11)

Scheduled reports (daily, weekly, monthly) run from a Railway cron service that calls a Django management command; there is no broker (D15). The time zone Africa/Accra is set explicitly. Runs are logged, protected by an overlap lock, idempotent (a rerun creates no duplicate report) and catch up a missed run. Check the run log and the heartbeat alert when reports are missing.

## Report and receipt file storage and retention (planned, O3.12)

Generated reports and receipt PDFs are stored privately and durably, are included in the backups, are never served statically, and are downloaded only through the permission-checked API. Each file has a checksum, verified on download, and is immutable. A retention job removes files past the retention period. The period is an owner decision and is UNKNOWN until decided. Customer-detail retention follows D17 (placeholder pending owner and legal confirmation).

## Alerts and email (planned, O3.13, O3.14)

Alerts: Sentry DSN on backend and frontend (not set today), an alert rule for failed scheduled runs and failed email sends, a scheduler heartbeat, and an alert channel beyond the repository owner's email. Receipt email needs a provider, a verified sending domain (SPF, DKIM, DMARC) and `EMAIL_*` settings in the secret store; failures are logged and alerted. No receipt, report or customer data goes into logs or Sentry.

## Staging

```powershell
.\scripts\staging.ps1 up
.\scripts\staging.ps1 smoke
.\scripts\staging.ps1 down
```

The staging-equivalent configuration enables secure-cookie, redirect and HSTS settings. Set real hosts and Sentry DSN only through the secret store or environment variables.

## Backup

```powershell
.\scripts\backup.ps1
```

To register a local daily 02:00 backup:

```powershell
.\scripts\backup-schedule.ps1
```

Local archives are retained for the whole project. Configure the production database and volume retention only after the owner-approved backup method is available; verify a restore before production release.

## Restore

Restore is only to a throwaway database. Use `scripts/restore-test.sh` from Bash or the documented Docker commands in `scripts/restore-test.sh`. A hosted restore test (latest production dump and media into a throwaway database, then smoke test and a logged restore time) is planned (O3.9); only the local restore has been rehearsed.

## Rollback

1. Stop new writes and inform the owner.
2. Take a verified backup before rollback.
3. Restore the previous application image/tag.
4. Run migrations forward/back only after reviewing migration compatibility. `branches/0002` (drops the one-warehouse constraint) reverses only while at most one warehouse exists; otherwise it stops with an error and changes nothing.
5. Run `/health/`, login, dashboard, item list and Find smoke checks.
6. Record the result in `docs/DEPLOYMENT_LOG.md`.

## API smoke test

`scripts/api-smoke.py` (Python 3 standard library only) logs in over HTTP like the browser does (CSRF cookie, `Origin` header, `Idempotency-Key`), checks the CORS preflight, calls every GET endpoint, then runs safe write cycles: a draft item (create, edit), a user (create, edit, deactivate), a branch (create, edit, deactivate), a goods receipt, a dispatch received at a branch, a sale cancelled again and a CSV import dry run. Each call is printed with its status and a verdict. It exits 1 on any 5xx, missing CORS header, CSRF refusal or a write the role should be able to do. A 403 on an endpoint the role may not use prints `403 (role)` and is fine.

```
python scripts/api-smoke.py --login SA-0001 --password "<password>"
python scripts/api-smoke.py --base https://staging.example --origin https://frontend.example --login WA-0001 --password "<password>"
```

Options: `--base` (default `http://localhost:8000`), `--origin` (default `http://localhost:5173`), `--login`, `--password` (or `API_SMOKE_PASSWORD`). The writes are real rows: run it against a local or staging stack, never production. `tests/test_api_matrix.py` is the pytest twin: every operation in `openapi.yaml` for every role, the Idempotency-Key rules, the CORS preflight of every write path and every GET response checked against its published schema.

## Staging smoke automation (O4.7)

`.github/workflows/staging-smoke.yml` runs `scripts/api-smoke.py` against staging. Triggers: `workflow_dispatch`, and `deployment_status`. Railway's GitHub app creates a GitHub Deployment per deploy (environment `EQuanz-Inventory / staging`, creator `railway-app[bot]`) and posts `in_progress` then `success` or `failure`; the job runs only on `success`, for a deployment created by `railway-app[bot]`, in exactly the environment `EQuanz-Inventory / staging`. Production deploys never match. The job waits up to 5 minutes for `/health/` to report `"database":"ok"`, then runs the smoke; any failure fails the workflow. It refuses a URL that is not https or that equals the optional repository variable `PRODUCTION_API_URL`.

Set in the repo (Settings, Secrets and variables, Actions). Owner action; the workflow fails with a clear message until all four exist:

| Name | Kind | Value |
|---|---|---|
| `STAGING_API_URL` | variable | staging backend base URL, https (the Railway staging domain of eqp4l-backend) |
| `STAGING_FRONTEND_ORIGIN` | variable | staging frontend origin (used as the `Origin` header and CORS check) |
| `STAGING_SMOKE_LOGIN` | variable | login id of a dedicated staging test user, for example `WA-0001`, with no forced password change pending |
| `STAGING_SMOKE_PASSWORD` | secret | that user's password |

Configured 2026-12-11 (owner go-ahead): the staging smoke user is `USR-0001` (Front Staff, active, no forced password change, created through the app's `create_user` service with audit rows; staging only). Its password is only in the `STAGING_SMOKE_PASSWORD` secret. Staging had no branches at that date, so the Front Staff smoke covers read paths and the 403 checks, not branch write cycles. First green runs: 48829418612 (push) and 48829514605 (workflow_dispatch). The workflow also triggers on a push that changes its own file, which registers it so `workflow_dispatch` works from a branch.

The smoke creates and deactivates real rows (draft item, user, branch, receipt, dispatch, sale), so use staging only. `scripts/staging-smoke.ps1` stays the local Docker staging check (localhost only).

## Proxy count and rate limits

`NUM_PROXIES` (default 0), `THROTTLE_AUTH` (`20/min`), `THROTTLE_WRITES` (`240/min`) and `THROTTLE_PUBLIC` (`60/min`) are read from the environment (`config/settings.py`). Behind Railway the proxy count should be 1 so lockout, throttles and audit use the real client address; setting `NUM_PROXIES=1` on Railway needs the owner's go-ahead (nothing has been changed on Railway). If users report "too many requests" behind the proxy, check `NUM_PROXIES` first; to loosen a limit, raise the number, never set it to 0.

## Monitoring

Set `SENTRY_DSN` and `SENTRY_ENVIRONMENT` for a monitored environment. `/health/` must remain accessible and must check both application and database.

## Concurrency load tests (O4.5)

`tests/load_harness.py` and `tests/test_o4_5_load.py`: sales, assignments (dispatches) and goods receipts run at once through the whole request stack (in-process Django test client, one logged-in client and one database connection per worker), then the whole database is reconciled (no negative bucket, reserved within on_hand, every balance equal to its ledger rows). Small by default (150 SKUs, 12 workers, part of the normal check). Staging volume, defined as 3,000 SKUs at the warehouse and two branches (9,000 balance rows):

    docker compose exec -e LOAD_TEST=1 -e LOAD_ITEMS=3000 -e LOAD_WORKERS=24 -e LOAD_HOT_STOCK=50 web pytest tests/test_o4_5_load.py -q --no-cov -s

Result 2026-12-11 (local Docker, PostgreSQL 18, 24 workers, 50 units of a contended SKU, 4x oversubscribed): all passed, no 5xx, every scarce unit went to exactly one caller, a doubly received assignment credited once, 9,003 balance rows reconciled to the ledger.

| Scenario | Requests | req/s | p50 | p95 | max | Statuses |
|---|---|---|---|---|---|---|
| Sales, scarce SKU | 200 | 13.9 | 1510 ms | 2569 ms | 3506 ms | 201x50, 409x150 |
| Sales, opposite line order (no deadlock) | 200 | 10.3 | 2182 ms | 2718 ms | 3664 ms | 201x200 |
| Sales, spread over the catalogue | 400 | 11.7 | 369 ms | 7587 ms | 22347 ms | 201x400 |
| Assignments, scarce SKU | 200 | 16.4 | 1357 ms | 2213 ms | 2831 ms | 201x50, 409x150 |
| Assignments, double receive | 50 | 16.7 | 1177 ms | 2165 ms | 2303 ms | 200x25, 409x25 |
| Receipts, one SKU | 100 | 13.6 | 209 ms | 5280 ms | 6745 ms | 201x100 |
| Mixed (all three) | 600 | 13.6 | 995 ms | 3865 ms | 11012 ms | 201x300, 409x300 |

An earlier run without `ANALYZE` after seeding gave similar figures (mixed 14.0 req/s, p95 3832 ms). Latency is dominated by 24 Python threads sharing one process (GIL) and by the gap-free receipt-number lock; the long tail of "spread over the catalogue" (max 22 s) is queueing on those, not a failure. These are local figures, not Railway staging (OQ-O4-5).
