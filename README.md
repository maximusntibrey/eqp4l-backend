# eqp4l-backend

Django REST API for the Payless4Laptops inventory and warehouse system. Requirements and plan: [docs/README.md](docs/README.md).
Python 3.12, Django 5.2 LTS, PostgreSQL 18 (same major as production). Everything runs in Docker; the host Python version does not matter.

## Run it locally (Windows)

1. Install Docker Desktop (WSL2 backend) and start it.
2. In PowerShell, from this folder:
   ```powershell
   .\scripts\dev.ps1 up
   ```
   This creates `.env` from `.env.example` (local-only values), builds the image, starts PostgreSQL 18 and the API, runs `migrate` and the seed hook automatically.

   Upgrading an existing local checkout from PostgreSQL 16: a PG16 data directory cannot be opened by PG18. Compose now uses a new volume (`pgdata18`, mounted at `/var/lib/postgresql`), so the old `pgdata` volume is left untouched and `up` gives an empty PG18 database. To keep your local data, follow "Local upgrade from PostgreSQL 16 to 18" in `docs/RUNBOOK.md` before running `up` on the new compose file.
3. Open <http://localhost:8000/health/>. Expected: `{"status":"ok","database":"ok"}`.

4. The browser frontend (<http://localhost:5173> or <http://127.0.0.1:5173>) is already allowed: `.env.example` sets `CORS_ALLOWED_ORIGINS` and `CSRF_TRUSTED_ORIGINS` for both, and the CORS preflight allows `Idempotency-Key`. If you changed `.env` after the first start, run `docker compose up -d` again so the container re-reads it.
5. Dev logins (passwords are the `DEV_*` values in `.env`): `SA-0001` Super Admin, `WA-0001` Warehouse Admin, `BA-0001` Branch Admin, `USR-0001` Front Staff, `USR-0002` Central Warehouse (an older local database is renamed by migration accounts 0007: its dev Warehouse and Branch Admins become `WA-0001` and `BA-0001`) Front Staff and Central Warehouse IDs follow the order the seed made the users in, so an older database may show other numbers: the seed prints each login ID. Running the seed again (`docker compose exec web python manage.py seed_dev`) puts every dev login back on its current `.env` password and activates it, so a login refused after you changed `.env` is fixed by one seed run (carry-over fix, Day 19; before it, only the first run set the passwords). (read-only; needs `DEV_CENTRAL_WAREHOUSE_PASSWORD`, added to `.env.example`; copy that line into an older `.env`).
6. Prove the whole API from the command line (Python 3 only, no packages): `python scripts/api-smoke.py --login SA-0001 --password <DEV_SA_0001_PASSWORD>`. See `docs/RUNBOOK.md` "API smoke test".

Other tasks: `.\scripts\dev.ps1 check` (the full check command), `test`, `shell`, `logs`, `down`, `reset-db` (asks before deleting local data).
Without PowerShell: `docker compose up -d --build`, `docker compose run --rm web bash scripts/check.sh`, `docker compose down`.

## Secret scanning and dependency updates (O4.1, O4.2)

- Install the pre-commit hooks once per clone (needs Python 3 on the host): `.\scripts\dev.ps1 hooks`, or `pip install pre-commit==4.7.0` then `pre-commit install`. Hooks: ruff, ruff-format, gitleaks v8.30.1 (`.gitleaks.toml`) and `scripts/secret-check.sh`. A staged secret aborts the commit.
- Scan on demand without installing anything (Docker only): `docker run --rm -v "${PWD}:/repo:ro" zricethezav/gitleaks:v8.30.1 git /repo --no-banner --redact -c /repo/.gitleaks.toml`
- CI runs the same scan over the full history (job `secrets` in `.github/workflows/ci.yml`).
- GitHub push protection (owner setting, not code): Settings > Code security > Secret protection > enable "Secret scanning" and "Push protection". Or: `gh api -X PATCH repos/<owner>/eqp4l-backend -f 'security_and_analysis[secret_scanning][status]=enabled' -f 'security_and_analysis[secret_scanning_push_protection][status]=enabled'`.
- Dependabot (`.github/dependabot.yml`) opens weekly PRs (Monday) against `develop` for pip, Dockerfile and compose images, and GitHub Actions. Base images are pinned by digest; Dependabot bumps tag and digest together.
- PostgreSQL is 18 everywhere: `docker-compose.yml` and the CI service use the same digest-pinned `postgres:18`; production runs 18.7.

## The one check command

```
docker compose run --rm web bash scripts/check.sh
```

Runs ruff (lint and format), mypy with django-stubs, bandit, pip-audit, `makemigrations --check`, `check --deploy`, then pytest with coverage (min 90%). CI runs the same script against a PostgreSQL service (`.github/workflows/ci.yml`).

## Deploy notes (host-agnostic)

- Item image upload (`PUT /items/{id}/image/`): the app refuses files over 5 MB with 413 `file_too_large`, but only after the body arrives. Set the reverse proxy or host body limit to about 6 MB (nginx `client_max_body_size 6m`) so oversized bodies are stopped early and a 5 MB image plus multipart overhead still passes.
- Uploaded images live under `MEDIA_ROOT` (env, default `./media`); give it a persistent disk or volume. `/media/` is served by Django without authentication in production, including item images (the audit flags this; a media policy is planned, B43.1 in `tasks.md`).
- Images are stored as uploaded: EXIF metadata (for example GPS) is NOT stripped. Decided (owner, 2026-11-24): keep as is; re-encoding would change the bytes and quality.

## Changelog

- Contract 0.11.0 (Sprint 3, Day 14, additive): adds GET `/receipts/{number}/pdf/` (receipt PDF, B14.13), GET `/reports/sales/` and GET `/reports/stock/` (JSON, PDF, CSV, XLSX; B14.15, B14.16). New dependencies reportlab 5.1.3 (BSD) and XlsxWriter 3.3.5 (BSD-2), both pure Python (owner-approved 2026-12-04, O3.10 / D16). No new migration.
- Contract 0.10.0 (Sprint 3, Day 14): adds GET `/assignments/`, GET `/warehouse/summary/`, GET `/stock/branch-reconciliation/`, POST `/items/bulk-minimum/`, GET `/items/missing-minimum/`, GET `/sales/{id}/receipts/` and the public GET `/public/items/` (no login, throttled); `Sale` gains `receipt_number` and `credit_note_number`; cancelling a sale issues a credit note. Migration sales 0005 (receipts) is new; inventory 0018/0019 stay unapproved.
- Sprint 2 Day 7 (historical): contract 0.5.2 publishes dashboard low-stock/recent activity, the activity log, and shortfall list/resolution APIs. Both contract copies are synced.
- Contract 0.1.2 behaviour notes 2026-11-24: `/me` `home_links` has an Activity tile for Warehouse Admin and Branch Admin (OQ-25); the last active Super Admin cannot lose the role, be suspended or deactivated (OQ-26); a Branch Admin's `/users/` list and detail include Front Staff working at their branch (OQ-26).

## Dependencies

Pinned with pip-tools: edit `requirements.in` / `requirements-dev.in`, then `docker compose run --rm web bash scripts/compile-requirements.sh`. Every package is recorded in `docs/SKILLS.md` Appendix A.

## Status

Source of truth for tasks, sprints and decisions: `tasks.md` in the workspace root (outside this repo); the verified audit is the workspace `docs/audit-report.md`. Change requests CR1 to CR9 (generic categories, final permissions, transfer rejection, audit access, customer information, e-receipts, reports, price ranges with branch overrides, warehouse module, screens) win over older documents.

- **Released:** `v1.0.0` (MVP) and `v1.0.1` run on Railway production. Sprint 3 (`v1.1.0`, all change requests) is in progress on branch `sprint/3-cr-implementation-v2`; nothing from it is released.
- **Built so far for the change requests:** category and attribute management API with JSONB item attributes and the legacy-field data migration (inventory 0003 to 0007). The data migration has not been reviewed or approved for production.
- **Not built yet:** price ranges and branch overrides, sale price entry with range check, customers, e-receipts, reports and scheduler, notifications, warehouse page and adjustments, branch-to-branch transfers, automatic return on rejection, scoped audit access, public catalogue API. Each has a task ID in `tasks.md`.
- **Known gaps:** hosted backups and restore are not in place (only local scripts); production auto-migrates on deploy (`AUTO_MIGRATE`), so the destructive migration needs an approval gate first.
- Seed: `scripts/seed.sh` creates SA-0001, one dev user per role (passwords from `.env`), 3 branches and sample data, idempotently. The built seed still creates three categories; CR1 removes them (B12.2).
- OpenAPI: contract `docs/api/openapi.yaml` is version 0.11.0 and has an owned frontend copy at `../p4linventory-frontend/contract/openapi.yaml`. Planned: 0.10.0 and 1.0.0. Endpoint groups, built or planned, are in `docs/api/README.md`.
- Test counts and CI results are not restated here; they were not re-run in the documentation revision.
