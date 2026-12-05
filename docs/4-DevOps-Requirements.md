# DevOps Requirements

**Status:** Proposed, awaiting owner approval. Applies to both repos.

> **Document set.** [README](README.md) · [1 Overview and Sprints](1-Overview-and-Sprints.md) · [2 Frontend](2-Frontend-Requirements.md) · [3 Backend](3-Backend-Requirements.md) · [4 DevOps](4-DevOps-Requirements.md) · `tasks.md` (workspace root) · [SKILLS](SKILLS.md) · [Gaps and actions](PROJECT_GAPS_AND_ACTIONS.md). Background only: [5 Detailed Requirements](5-Detailed-Requirements.md), [6 Functional Workflow Specification](6-Functional-Workflow-Specification.md).

*Nov 17, 2026 · Maximus. Revised for change requests CR1 to CR9 (new sections 13 to 15).*

Everything needed to host, build, deploy, back up, watch and release the Inventory & Warehouse System for Payless4Laptops. It sits beside the Backend and Frontend documents: those say what the code does, this one says how it gets to users safely.

> **Verified state and plan.** The audit (workspace `docs/audit-report.md`) found: Railway production and staging are live with hash-pinned Docker images, CI (check script, production image build, `/health/` curl), an uptime workflow, a rehearsed rollback and a runbook. Missing or partial: hosted backups and restore (only local scripts), a scheduler, report and receipt file storage with retention, PDF and Excel libraries, SMTP and a sending domain, secure-link hosting headers, a Sentry DSN, secret scanning in CI, dependency automation and e2e in CI. Tasks are the `O` rows in `tasks.md` (workspace root); this document says what each must achieve. Where this document says "planned" it carries a task ID; nothing planned is described as done.

## 1. Decisions and shared rules

| # | Decision | Outcome |
|---|---|---|
| 1 | Stack | Django (backend) and React (frontend) |
| 2 | Repositories | `eqp4l-backend` and `p4linventory-frontend`, both under GitHub user `maximusntibrey`, deployed separately |
| 3 | Environments | local, staging, production |
| 4 | Path to production | Only through `main`, by version tag, after passing staging |
| 5 | Owner approval | The owner approves every production deployment and every production data change |
| 6 | Backups | A verified backup before every production deployment and migration |
| 7 | Rollback | Every release has a written rollback that was tried on staging |
| 8 | Secrets | Only in the host's secret store or environment variables, never in git |
| 9 | Dates | None attached to the plan. Work is tracked by sprint and day number |
| 10 | Time zone and currency | Africa/Accra, Ghana cedi (GHS) |

Items marked [NEW] elsewhere are not in the original specification. Railway is the chosen and live host (production and staging); the components in section 3 describe what any host must provide.

The same enforced rules for any AI or person, and the Fix log and Deployment log, live in the project's `tasks.md`.

## 2. Environments

Three environments, each with its own database, secrets and domain. Staging mirrors production so a release behaves the same in both.

| Environment | Purpose | Deployed from | Approval |
|---|---|---|---|
| local | Daily development with Docker Compose (Django, PostgreSQL) and the Vite dev server | Any branch | None |
| staging | Integration check, end-to-end tests, migration rehearsal, demos to branch users | `develop`, automatically on merge | None |
| production | Real users and real data | `main`, by version tag only | Owner, every release |

- Staging uses the same database engine and settings as production. Only secrets, domains and data differ.
- Staging never holds real customer data. Use seed or masked data.
- Migrations always run on staging first. Never test a migration on production.
- Each environment has its own API keys and its own error-monitoring tag.
- `.env.example` in each repo lists every variable with a dummy value. The real `.env` is never committed.

## 3. Hosting and target architecture

Railway was chosen in step O1.1 (production and staging are live). Whatever host is used must provide the parts below.

| Component | Technology | Notes |
|---|---|---|
| Backend app | Django served by Gunicorn | Behind the host's HTTPS reverse proxy |
| Database | Managed PostgreSQL | Daily automated backups, same engine on staging |
| Frontend | React production build (static files) | Served by a static host or CDN over HTTPS |
| Images and documents | Django `FileSystemStorage` on a persistent Railway Volume | Owner-approved project exception; mount at `/data` and include in the verified backup plan |
| Scheduled jobs | Railway cron service running Django management commands, no broker (D15) | Scheduled reports (planned O3.11), overdue transfer reminders (Sprint 4), backups |
| Report and receipt files | Private durable storage, not statically served | Planned, section 13 |
| Email | SMTP provider with a verified sending domain | Planned, section 14 |
| Error monitoring | Sentry on backend and frontend | One environment tag per environment |
| Uptime check | External monitor on `/health/` and the frontend URL | Alerts the owner |
| Secrets | Host secret store or environment variables | Never in git |

Owner decision for this deployment: Railway hosts the apps and existing PostgreSQL service; uploads use a Railway Volume rather than an object-storage bucket. This does not waive the database/image backup and restore requirements.

Settings that must hold in staging and production:

- HTTPS only. Secure, HTTP-only cookies. Hashed passwords and login rate limiting stay on.
- CORS and CSRF allow only the frontend's own domains. Debug mode is off.
- The backend exposes `/health/`, which checks the app and the database connection.
- Time zone Africa/Accra. Timestamps are timezone-aware.
- The system is online-only for now. Offline mode is not planned.

## 4. Git, branching and release tags

The two repositories follow the same flow. Git identity is set locally in each repo: user `maximusntibrey`, email `maximuslambertntibrey.mln@gmail.com`.

| Branch | Purpose | Rules |
|---|---|---|
| `main` | Production-ready code, tagged per release | Protected. Pull request and green CI required. No direct commits, no force pushes |
| `develop` | Integration branch, deployed to staging | Protected in the same way |
| `sprint/<n>-<slug>` | One per sprint, branched from `develop` | Merged into `develop` at sprint end |
| `feature/<step-code>-<slug>` | One per step, branched from the sprint branch | Merged by pull request, then deleted |
| `fix/<ref>-<slug>` | Bug fixes | See section 10 |
| `chore/<slug>` | Dependency and configuration updates | See section 10 |
| `hotfix/<ref>-<slug>` | Urgent production fixes, branched from `main` | See section 10 |

Commit messages use `<type>(<step-code>): <what changed>`, with type `feat`, `fix`, `test`, `docs`, `chore` or `refactor`. One commit per completed step. Never commit secrets, `.env` files, build output or large binaries.

Release tags, applied to `main` in both repos at the same time:

| Tag | Release |
|---|---|
| `v1.0.0` | MVP (end of Sprint 2) |
| `v1.1.0` | Sprint 3 (all change requests CR1 to CR9, D18) |
| `v1.2.0` | Sprint 4 |
| `v1.3.0` | Phase 1 complete (Sprint 5) |
| `v2.1.0` | Sprint 6 |
| `v2.2.0` | Sprint 7 |
| `v2.3.0` | Sprint 8 |
| `v2.4.0` | Sprint 9 |
| `v2.5.0` | Sprint 10 |
| `v2.6.0` | Phase 2 complete (Sprint 11) |

Patch releases use the third number (`v1.0.1` shipped). Sprint 1 ends with a `sprint-1-demo` tag on `develop` and no release.

## 5. CI/CD pipelines

Every pull request runs the repo's one check command in CI and must be green before it can merge. Package installs in CI use pinned versions and the lockfiles.

| Pipeline | Runs | Checks |
|---|---|---|
| Backend CI (`eqp4l-backend`) | Every pull request | Lint and format (`ruff`), type check, security scan (`bandit`, `pip-audit`), tests against a real PostgreSQL service, missing-migration check |
| Frontend CI (`p4linventory-frontend`) | Every pull request | Lint, type check, unit and component tests, accessibility checks, production build, dependency audit |
| Staging deploy | Merge into `develop` | Migrations, deployment, then the smoke tests in section 9 |
| End-to-end tests | After a staging deploy | Login, pick a branch, add an item, receive, dispatch, receive at branch, sell, find |
| Production deploy | Version tag on `main`, after owner approval | Verified backup, migrations, backend, frontend, smoke tests |

The frontend CI uses mock responses (MSW) built from the OpenAPI contract. At the end of each sprint the frontend also runs against the real backend on staging.

The OpenAPI contract is generated by the backend and is the only link between the two pipelines. A pull request that changes it is flagged and follows the contract-change rule: propose, agree with the owner, update the contract file, then adjust both sides. Breaking changes happen only at a sprint boundary.

## 6. Database, migrations and storage

Stock balances and the stock ledger are the heart of the system, so database changes get the most care.

- **Migrations in git.** Every schema change is a Django migration committed with the code. An applied migration is never edited: add a new one instead.
- **Order of rollout.** Migration on staging, then a restore-and-rehearse check for risky ones, then production after a verified backup.
- **Risky migrations.** The category and attribute data migration (inventory 0003 to 0007, with the later brand move) is the risky one: the 0007 step drops legacy columns. It is rehearsed on a restored production copy with before and after counts and a proven rollback (O3.8), reviewed and approved by the owner (B11.4, B11.5) and released separately from the schema-adding steps. The price range backfills (existing price becomes min = max, B12.7) and sale-line snapshots (B13.8) follow the same rule.
- **Migration approval gate (planned, O3.6).** Today production auto-migrates on every deploy of `main` (`AUTO_MIGRATE=True`), so a destructive migration would run unreviewed. Target: `AUTO_MIGRATE` off on production, a manual migrate job that runs only after a verified backup, and a checklist row in the deployment log. Before auto-migrate is ever re-enabled, CI needs a check that migrations are non-destructive (no task ID yet in `tasks.md`; proposed).
- **Append-only data.** The audit trail and the stock ledger accept inserts only. No application role can update or delete them, and the database user the app connects with should not hold update or delete rights on those tables where the host allows it.
- **Stock changes.** Every stock change runs through one service with database transactions and row-level locking, plus idempotency keys to block duplicate submissions.
- **Least privilege.** The app's database user has only the rights it needs. Admin and migration credentials are separate and held by the owner.
- **Seed and import data.** Seed data (`SA-0001`, three branches, sample items) is for local and staging. Real data is loaded into production only through the opening-balance CSV import, which writes ledger movements, after the owner's go-ahead.
- **Images and documents.** Item images are stored on a persistent Railway Volume (see section 3), with enforced types and sizes, removed from view rather than deleted once an item has history, and backed up with the database. Report and receipt files follow section 13.

## 7. Backups and recovery

A backup that has never been restored is not a verified backup.

| What | When | Detail |
|---|---|---|
| Automated database backup | Daily | Verified state: only local scripts exist (`scripts/backup.*`); the hosted production backup is not in place. Planned O3.7: daily plus pre-deploy, off-platform, encrypted, alert if no object for more than 26 hours; owner decides plan, bucket and retention |
| Image, report and receipt file backup | Daily | Same schedule as the database; report and receipt files are included (O3.12) |
| Hosted restore test | After O3.7 and before each production release that migrates | Restore the latest production dump and media into a throwaway database, smoke test, log the restore time (O3.9) |
| Pre-deployment backup | Before every production deployment and migration | Verified and recorded in the deployment log |
| Restore test | Before the MVP release, after any major migration, and at the end of each phase | Done on staging. Result and recovery time are recorded |
| Retention period | To be confirmed by the owner | See section 12 |

Recovery steps, kept in `RUNBOOK.md` in the backend repo:

1. Stop writes by putting the system in maintenance mode.
2. Restore the latest good database backup into a new database, then the matching image storage.
3. Point the backend at the restored database and run the smoke tests.
4. Tell the owner what was lost, if anything, and the time covered.
5. Record the incident and the fix in the Fix log.

## 8. Monitoring, logging and security operations

- **Error monitoring.** Sentry on backend and frontend, tagged per environment (the audit found no DSN set; planned O3.13). New errors after a release are checked for 15 minutes.
- **Failure alerts (planned, O3.13).** An alert rule for failed scheduled runs and failed email sends, a scheduler heartbeat, and an uptime alert channel beyond the repository owner's email. A forced failing job must alert within 15 minutes.
- **Uptime.** An external check on `/health/` and on the frontend URL, alerting the owner.
- **Logs.** Application and deployment logs are kept for a stated period (owner confirms). Logs never contain passwords, API keys, tokens or customer details.
- **Audit trail is separate.** The in-app audit trail (logins, switches, receipts, dispatches, sales, exports) is business data, not a log file, and is backed up with the database.
- **Dependency updates.** Arrive as pull requests, one dependency or group at a time, with the security scan re-run.
- **Secret scanning.** On in both repos. A leaked secret is rotated at once and recorded in the Fix log.
- **Access.** Production access is limited to the owner and anyone the owner names. Access changes are recorded.
- **Public catalogue API and receipt links.** The unauthenticated catalogue API (planned, B14.17) and the public receipt page need general throttling and a proxy-aware client IP (B13.3; today lockout keys on `REMOTE_ADDR`, which is the proxy behind Railway), `noindex`, strict CSP and Referrer-Policy on receipt links (O3.15), and a check that no minimum price, cost, customer or sales data can be reached (X14.1, X15.2). Hashed API keys and edge rate limits arrive in Sprint 10.
- **Security reviews.** At the end of Sprint 2 (MVP endpoints), Sprint 5 (Phase 1), and Sprint 9 (Phase 2), covering secrets, access, HTTPS, CORS, headers and dependency audit.

## 9. Deployment procedure, smoke tests and rollback

Production release, in this order:

1. The sprint branch is merged into `develop` in both repos and the staging check passes.
2. The owner gives the go-ahead for the release.
3. A verified backup of the database and image storage is taken and logged.
4. `develop` is merged into `main` by pull request and the version tag is pushed in both repos.
5. Migrations run, then the backend deploys, then the frontend deploys.
6. The smoke tests below are run and their real results recorded.
7. Monitoring is watched for 15 minutes. A deployment log entry is written.
8. Release notes are written, and the docs and `SKILLS.md` are updated.

Smoke tests, run after every staging and production deployment:

| # | Check |
|---|---|
| 1 | `/health/` responds OK |
| 2 | Log in as the SuperAdmin |
| 3 | The dashboard and the item list open |
| 4 | The stock screen loads |
| 5 | A Find search returns results, with other branches showing name and quantity only |
| 6 | HTTPS, CORS and secure cookies are correct |
| 7 | No new errors in monitoring after 15 minutes |

**Rollback:** redeploy the previous tag in both repos. If the release changed the database, use the tested reverse migration, or restore from the pre-deployment backup. The rollback is rehearsed on staging before the first production deployment and before any release with a risky migration. If the rollback is not known to work, the release does not go ahead.

A deployment is never reported as done unless the smoke tests were run and passed.

## 10. Fixes, patches, updates and hotfixes

A fix, patch, dependency update or configuration change is real work and follows every rule above. No change goes straight onto `main`, `develop` or a sprint branch.

Rules for all of them:

- Every change has a reference: a step code, or a `FIX-<n>` entry in the Fix log recorded before work starts.
- A bug fix includes a test that fails before the fix and passes after it.
- The full check command is green before the pull request opens and before it merges.
- Changes to stock, ledger, permissions, audit, money or migrations also re-run the permission, branch-isolation and concurrency tests.
- History is never rewritten to hide a mistake. Fix forward, or use `git revert`.
- A change to the OpenAPI contract is never mixed with an unrelated fix, and creates the matching task in the other repo.

| Kind | Branch from | Branch name | Path to release |
|---|---|---|---|
| Normal fix | Sprint branch or `develop` | `fix/<ref>-<slug>` | Pull request, merged when CI is green, released with the sprint |
| Dependency or config update | `develop` | `chore/<slug>` | One dependency or group per branch, lockfile and `SKILLS.md` updated, security scan re-run |
| Hotfix (production broken or unsafe) | `main` | `hotfix/<ref>-<slug>` | Owner go-ahead, verified backup, pull request into `main`, patch tag, deploy, smoke tests |

After every hotfix, the same fix is merged back into `develop` and into the open sprint branch by pull request, so it is not lost. It is then recorded in the Fix log and the deployment log. Urgency never excuses skipping tests, review or the backup.

## 11. DevOps sprint plan

Each sprint is 5 working days and keeps 10 to 20% of the time free for bugs and feedback. DevOps steps are tracked as `O<sprint>.<n>` in `tasks.md`. Every sprint also does its git steps for both repos, a backup check and a docs update. No dates are attached.

| Sprint | DevOps work | Release |
|---|---|---|
| 1 | O1.1 Owner chooses hosting, database, storage and domains. O1.2 Docker Compose and `.env.example` for local use. O1.3 and O1.4 backend and frontend CI. O1.5 staging environment with secrets. O1.6 automatic deploy of `develop` to staging with smoke tests. O1.7 `/health/` endpoint and Sentry on staging. O1.8 branch protection and secret scanning | None (demo tag `sprint-1-demo`) |
| 2 | O2.1 production environment (database, storage, HTTPS, domains, CORS, secure cookies). O2.2 automated daily backups. O2.3 restore test on staging. O2.4 rollback rehearsed and written into the runbook. O2.5 monitoring and uptime checks. O2.6 owner go-ahead, verified backup, deploy and smoke tests. O2.7 deployment log entry | `v1.0.0` (MVP) |
| 3 | Verified findings first: O3.3 what production really runs (is inventory 0007 applied, Postgres version, volume path). O3.6 migration approval gate (`AUTO_MIGRATE` off, gated migrate job). O3.7 hosted backups with retention. O3.8 migration rehearsal on a production copy. O3.9 hosted restore test. O3.4 and O3.5 CI trigger fix and deploy guard (Railway deploys only `main` and `develop`). Then for the change requests: O3.10 PDF and Excel libraries, O3.11 scheduler, O3.12 report and receipt storage with retention, O3.13 failure alerting, O3.14 email delivery, O3.15 secure receipt link hosting, O3.16 frontend security headers. Release steps: O3.1 staging validation, O3.2 production deployment after the owner's go-ahead and a verified backup | `v1.1.0` |
| 4 | Overdue transfer reminder on the scheduler, concurrency tests at staging data volume, verified backup, deploy, smoke tests, log entry | `v1.2.0` |
| 5 | Infrastructure security review, restore test repeated, performance check (search and product list within about 2 seconds), verified backup, deploy, smoke tests, log entry | `v1.3.0` (Phase 1 complete) |
| 6 to 9 | Per-sprint steps are listed in `tasks.md` (Sprints 6 to 9), each release with a verified backup, deploy, smoke tests and log entry | `v2.1.0` to `v2.4.0` |
| 10 | Public API exposure checks: key storage, rate limits, CORS, no minimum price, cost or customer data | `v2.5.0` |
| 11 | Final restore test with recovery time, runbook review, owner go-ahead, deploy, smoke tests, log entry | `v2.6.0` (Phase 2 complete) |

## 12. Acceptance criteria and open questions

### MVP (end of Sprint 2): delivered, with caveats from the audit

- Staging and production exist on Railway over HTTPS with separate databases and secrets; both repos have CI; `v1.0.0` and `v1.0.1` were deployed.
- **Not met, still open:** hosted daily backups and a hosted restore test (only local scripts exist: O2.2, O2.3 partial, now O3.7 and O3.9), Sentry has no DSN (O1.7), secret scanning is a local script only (O1.8), staging smoke checks were manual (O1.6). CI push and pull-request events do not trigger runs (manual dispatch only; O3.4).

### Sprint 3 exit, release `v1.1.0` (planned)

- Production schema state is verified and written down (O3.3). `AUTO_MIGRATE` is off on production and a gated migrate job exists (O3.6).
- Hosted backups run with retention and a restore test is logged before the category migration touches production (O3.7, O3.9, O3.8).
- The scheduler, report and receipt storage with retention, PDF and Excel libraries, email delivery, failure alerts and secure receipt link hosting work on staging (O3.10 to O3.15).
- Staging validation of the migrations, permission suite and reports is logged with the backup id (O3.1); production deployment follows the owner's go-ahead (O3.2).

### Phase 1 complete (end of Sprint 5)

- Every release from `v1.1.0` to `v1.3.0` followed the full deployment procedure and has a deployment log entry.
- The overdue transfer reminder runs on the scheduler in production.
- An infrastructure security review and a repeated restore test are done and recorded.

### Phase 2 complete (end of Sprint 11)

- Every release from `v2.1.0` to `v2.6.0` followed the full deployment procedure and has a deployment log entry.
- The public API is protected by throttling and hashed keys, and a check shows no minimum price, cost, customer or sales data can be reached.
- The runbook is complete and a final restore test with its recovery time is recorded.

### Open questions for the owner

- Backup plan, bucket and retention; log retention (O3.7, O3.12).
- Email provider and sending domain (O3.14); retention period for customer details and receipts (D17).
- A custom parent domain so cookies can be `SameSite=Lax` instead of cross-site `None` (O3.16).
- CI triggers need an owner action with GitHub Support (O3.4).
- POS integration infrastructure is not scheduled (Backend section 14).

## 13. Scheduler, file storage, retention and alerts (change requests CR5, planned)

| Need | Decision or target | Task |
|---|---|---|
| Scheduler | Railway cron service running a management command; no broker. Daily, weekly and monthly runs with the time zone Africa/Accra set explicitly, a run log, an overlap lock, idempotent reruns that create no duplicate, and catch-up of a missed run. | O3.11, D15 |
| Report and receipt files | Durable, private storage included in the backups; no static serving; downloaded only through the permission-checked API; a checksum recorded when stored and verified on download; files are immutable once generated. Item images stay on the Railway Volume mounted at `/data`. | O3.12 |
| Retention | A retention job removes files past the retention period; the period is an owner decision (UNKNOWN until decided). Customer-data retention follows D17 (placeholder pending owner and legal confirmation under Ghana DPA 2012). | O3.12, B15.5 |
| Failure alerts | Sentry DSN on backend and frontend, an alert rule for failed scheduled runs and failed email sends, a scheduler heartbeat, an uptime alert channel beyond the repository owner's email. | O3.13 |
| Time zone | Africa/Accra everywhere (built); scheduled period boundaries use it, not UTC. | O3.11 |
| PDF and Excel libraries | A pure-Python PDF library is preferred over one needing system packages (D16); an Excel writer (openpyxl or xlsxwriter) for XLSX. Hashed pins in `requirements.txt`, the production image builds in CI, `pip-audit` clean, a 5,000-row PDF and XLSX benchmark within the timeout and memory limit. New dependencies need owner approval. | O3.10 |

## 14. Email and secure links (CR5b, planned)

- Provider and sending domain chosen by the owner, with SPF, DKIM and DMARC; `EMAIL_*` settings through the secret store; a retry policy and a failed state; failures logged and alerted (O3.14). Today there is no email backend and no SMTP configuration.
- Receipt links open a public page: `noindex`, strict CSP and Referrer-Policy, throttling, expiry and revocation (O3.15, B15.2).
- Frontend security headers (CSP, HSTS, nosniff, frame-ancestors) in the Caddyfile (O3.16).

## 15. New and changed environment variables (planned)

Names are proposals until the tasks land; each goes in `.env.example` with a dummy value and in the host's secret store for real values, never in git.

| Variable | Purpose | Task |
|---|---|---|
| `AUTO_MIGRATE` | Set to `False` on production once the gate exists; migrations then run only from the gated job. Built today as `True` on Railway. | O3.6 |
| `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `DEFAULT_FROM_EMAIL` | SMTP delivery of receipts and alerts | O3.14 |
| Report and receipt storage path or bucket settings, retention days | Storage and retention (names UNKNOWN until O3.12 decides volume or bucket) | O3.12 |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT` | Error monitoring and alerts (variables exist; DSN not set) | O3.13 |
| Proxy settings for the client IP (for example `NUM_PROXIES`) | Correct IP for lockout, audit and throttling behind Railway | B13.3 |
| Public receipt base URL, share-link expiry days | Secure links | B15.2 |
