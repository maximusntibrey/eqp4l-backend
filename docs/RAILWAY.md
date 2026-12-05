# Railway deployment

## Service settings

- Builder: Dockerfile (target `prod`, set by `railway.json`)
- Start: the image `CMD` runs `scripts/start.sh`: optional migrate (only when `AUTO_MIGRATE=True`; default off), seed hook, then gunicorn on `$PORT`. `railway.json` sets no start or pre-deploy command, because Railway did not run the pre-deploy command.
- Static files are collected in the Docker build.
- Healthcheck path: `/health/`
- Environments: `production` deploys `main`, `staging` deploys `develop` (deployment trigger branch per environment).

## Variables

Set these on the Django service:

```text
DATABASE_URL=${{Postgres.DATABASE_URL}}
DJANGO_SECRET_KEY=<generate separately>
DJANGO_DEBUG=False
AUTO_MIGRATE=False   # production after O3.6 (owner action); True only on staging/local
PORT=8080
DJANGO_ALLOWED_HOSTS=eqp4l-backend-production.up.railway.app,healthcheck.railway.app
CSRF_TRUSTED_ORIGINS=https://eqp4l-backend-production.up.railway.app,https://p4l-inventory-production.up.railway.app
CORS_ALLOWED_ORIGINS=https://p4l-inventory-production.up.railway.app
SECURE_PROXY_SSL_HEADER_ENABLED=True
SECURE_SSL_REDIRECT=True
CSRF_COOKIE_SAMESITE=None
SESSION_COOKIE_SAMESITE=None
SESSION_COOKIE_SECURE=True
CSRF_COOKIE_SECURE=True
MEDIA_ROOT=/data/media
# Not set yet (default 0). Proxies and rate limits, see below:
# NUM_PROXIES=1
# THROTTLE_AUTH=20/min
# THROTTLE_WRITES=240/min
# THROTTLE_PUBLIC=60/min
```

### Proxy count and rate limits

`NUM_PROXIES` is the number of trusted proxies in front of the app. Behind Railway it should be `1`, so that the client address used by the login lockout, the throttles and the audit rows is the real one and not the proxy's. With the default `0` every client may look like one address. **Setting `NUM_PROXIES=1` on Railway (staging or production) needs the owner's go-ahead; it is not done by the build steps.** `THROTTLE_AUTH` (default `20/min`), `THROTTLE_WRITES` (`240/min`) and `THROTTLE_PUBLIC` (`60/min`) are "count/period" limits; a limit of 0 or an empty value is refused. All four are listed in `.env.example` and `env.staging.example`.

The database service has internal hostname `postgres.railway.internal`. Prefer Railway's reference variable instead of pasting that hostname:
`DATABASE_URL=${{Postgres.DATABASE_URL}}`. Replace `Postgres` if the actual PostgreSQL service name differs.

Generate a Django secret locally:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(50))"
```

Never commit or print the generated value.

## Create the first production Super Admin

Either set `BOOTSTRAP_SUPERADMIN_NAME` once, read the one-time password from the deploy logs, then remove the variable. Or open a shell and run:

```text
python manage.py create_production_superadmin --full-name "Owner Name"
```

The command refuses reruns once a Super Admin exists and returns the Login ID plus a one-time password in the shell. Give the one-time password to the owner once, then require the owner to change it at first login.

## Railway Volume

Add a Railway Volume to the Django service and mount it at `/data`. Set `MEDIA_ROOT=/data/media`. Railway volumes persist across deploys and restarts. Django uses local `FileSystemStorage`; no object-storage credentials are required.

## Migration gate (O3.6)

The code default is already off: `scripts/start.sh` migrates only when `AUTO_MIGRATE=True`. Production was set to `True` by hand during the first release, so every deploy of `main` migrated, which is a risk for destructive migrations such as inventory 0007.

Target production setting: `AUTO_MIGRATE=False` (or the variable removed). OWNER ACTION, not done by the DevOps agent: change the variable in the Railway production service variables only after O3.3 has confirmed the current schema state. Staging may keep `True` (no real data).

Migrations then run only from the gated job `scripts/migrate-gated.sh`, in a one-off shell on the target service, with `MIGRATE_BACKUP_ID`, `MIGRATE_APPROVED_BY` and `MIGRATE_CONFIRM=I-HAVE-A-VERIFIED-BACKUP` set (it refuses otherwise). `MIGRATE_DRY_RUN=1` prints the plan only; `MIGRATE_TARGET="inventory 0007"` releases one step at a time. Proven locally by `scripts/test-migrate-gate.sh` (also a CI step).

## Deploy guard (O3.5)

Deploy branches: production deploys `main`, staging deploys `develop`; sprint branches must never deploy.
- Repo side (verified read-only with `scripts/check-deploy-guard.sh`): `main` and `develop` require a PR, the `check` CI run, no force pushes, admins enforced. Because `main`/`develop` only change through a PR with `check` green, a deploy always follows a green check.
- Railway side (dashboard setting, not expressible in `railway.json`): per environment the deployment trigger branch is `main` (production) and `develop` (staging), and "Wait for CI" is on. OWNER ACTION to confirm or set; evidence to add here: a screenshot or the setting text, and a sprint-branch push that produced no deployment.

## Cross-site cookies

The frontend and backend run on different `up.railway.app` sites, so the session and CSRF cookies must be `SameSite=None; Secure`. Browsers that block third-party cookies will still fail; the long-term fix is one parent domain or serving `/api` from the frontend host.
