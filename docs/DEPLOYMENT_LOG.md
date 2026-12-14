# Deployment Log

Railway deploys `main` to production and `develop` to staging, for both services. The owner waived the verified-backup gate for the first release (the database was empty).

| Version | Environment | Backup verified | Migrations run | Smoke tests passed | Rollback ready | Approved by owner |
|---|---|---|---|---|---|---|
| Restore `main`, port fix | Railway production | Waived by owner (empty database) | No: migrations missing, login returned 500 | Health ok, login 500, admin 500 | Redeploy previous deployment | Yes |
| Migrate and static fix (`06c7fcb`) | Railway production | Waived by owner (empty database) | Yes, all apps applied on start (`AUTO_MIGRATE=True`) | Health ok, bad-credential login 401, admin page 200, browser login reaches the API (401 for a wrong password) after the cookie fix | Yes: staging rehearsal below | Yes |
| Same commit | Railway staging | Not needed (no data) | Yes | Login, password change, dashboard, items, stock, branches, activity log and sales all 2xx | Rehearsed: previous commit deployed healthy, latest redeployed healthy, each switch under a minute | n/a |
| `v1.0.0` | Railway production | Waived by owner (empty database) | Yes | Authenticated screens verified on staging; production sign-in left to the first owner login | Yes | Yes |
| `v1.0.1` (frontend `188232f`) | Railway production | Waived by owner (hosted backup/restore gate unmet, hosting O1.1 on hold) | n/a: frontend only, backend `main` already current | Prod frontend 200 (`p4l-inventory-production.up.railway.app`), backend `/health/` ok, `/auth/me/` 401 | Redeploy previous deployment | Yes |

Release checklist row (O3.6), copy for every release that migrates; a release is not approved until every box is filled:

| Version | Environment | Backup id (verified restore) | Rehearsal report (O3.8) | Owner approval (who, when) | `AUTO_MIGRATE` is False | Gated job run (`scripts/migrate-gated.sh`, target, duration) | Smoke tests | Rollback ready |
|---|---|---|---|---|---|---|---|---|
| `v1.2.0` (backend `2789f8e`, frontend `ab056fd`, 2026-12-14) | Railway production | Not a full dump (no public DB address on Railway; production held only test data: 4 users, 1 item, 4 locations, no sales or stock). Logical export `backups/prod/prod-pre-v1.2.0-logical.json` (114 objects, local only). Standing owner waiver | Yes, via `scripts/migrate-gated.sh` after deploy (dry run first, 11 s): accounts 0006-0007, customers 0002, inventory 0020-0024, reports 0001, roles 0003, sales 0006-0008, services 0001-0006, shop 0001-0003, shop_accounts 0001, stock_ledger 0004-0005, transfers 0004, warehouse 0005-0006. Rehearsed on staging first (12 s) | Health 200, public items 200, `/auth/me/` 401, 0 unapplied migrations; staging smoke green after its migrate. Production sign-in not run by an agent | Redeploy previous deployment (`09c6cd8`); schema changes are additive except the B17.4 login-ID rename | Yes (owner, 2026-12-14, "go ahead with all") |
| (next release) | Railway production | | | | | | |

Notes:
- 2026-11-30 O3.3 (production facts): NOT yet collected, needs the owner's go-ahead. Run `scripts/verify-prod-state.sh` in the production shell and paste: migration head, Postgres version, `MEDIA_ROOT` mount, backend commit.
- 2026-11-30 O3.8 local rehearsal (dev dump `backups/eqp4l-20261127-071843.dump`, inventory 0002, throwaway DB): migrations to inventory 0010 applied cleanly; stage 1 (`inventory 0007`) 9s, rest 9s; count changes limited to `auth_permission` +4, `django_content_type` +1, `inventory_attribute` +15, `roles_role` +1, `inventory_subtype` table removed (55 rows), no other table changed; rollback from the dump proven (counts identical). Dev data only; this is not the production-copy run.
- Cookie fix: `CSRF_COOKIE_SAMESITE=None` and `SESSION_COOKIE_SAMESITE=None` on both environments. Without them the browser login returned 403 because frontend and backend are on different sites.
- The first Super Admin was created by the one-time bootstrap; the owner must sign in and change the one-time password.
- Not done: hosted backup and hosted restore test, Sentry (no DSN), real data load.

## O3.3 production facts (read-only check, 2026-11-30, owner go-ahead)
- Revision 1b57b630a47c72447fa6a999b39cef7043f9f9f6, environment production, DEBUG False.
- AUTO_MIGRATE=True (must become False, O3.6; owner approved).
- Migration head: inventory 0002, branches 0002, roles 0002, stock_ledger 0002, transfers 0002, sales 0001. Inventory 0003-0010 NOT applied; no pending plan on this revision.
- Postgres 18.7 (Debian). Media: MEDIA_ROOT=/data/media on a separate mounted volume /data; directory does not exist yet (no pictures uploaded).
- Mismatch: local Docker runs Postgres per compose; confirm the rehearsal DB major version matches 18 (follow-up).
- 2026-12-07 O4.2: Postgres 18 aligned and digest-pinned in docker-compose.yml and the CI service (`postgres:18@sha256:64c8b0d3...`); production 18.7 (same major). Railway's own Postgres service is not controlled by these files; confirm its major with `scripts/verify-prod-state.sh` (owner go-ahead).
- 2026-12-04 mismatch resolved in code (owner approved): local compose, CI service and migration rehearsal moved from postgres:16 to postgres:18 (production 18.7). Compose volume renamed `pgdata18`, mounted at `/var/lib/postgresql` (PG18 image layout); old PG16 volume `pgdata` untouched. Local upgrade steps: `docs/RUNBOOK.md`.
- O3.6 (2026-11-30): AUTO_MIGRATE set to False on production eqp4l-backend with --skip-deploys (owner approved after O3.3 review). Takes effect at the next deploy; migrations then run only through scripts/migrate-gated.sh after a verified backup. Staging unchanged.
- O3.6 (2026-11-30): AUTO_MIGRATE also set to False on staging eqp4l-backend with --skip-deploys (owner approved); staging now rehearses the gated path (scripts/migrate-gated.sh).
