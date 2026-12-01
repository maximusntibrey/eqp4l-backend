# MVP Admin Notes

> Written for the MVP (`v1.0.0`). Parts marked as changing describe the change requests (CR1 to CR9, tasks in the workspace-root `tasks.md`); the user guide refresh is planned (DOC15.1).

## Local startup

From `eqp4l-backend`:

```powershell
.\scripts\dev.ps1 up
```

Verify `http://localhost:8000/health/` returns `{"status":"ok","database":"ok"}`.

## Local users

The development seed creates `SA-0001`, `USR-0001`, `USR-0002` and `USR-0003`. Local passwords come from `.env.example` and are not production credentials. Never copy those passwords into production.

## Daily administration

- Super Admin manages users, branches and permissions. Categories and attributes are created by Super Admin or Warehouse Admin; a fresh system has none, so create a category before adding items. (Built; the old seed of three categories is being removed: B12.2.)
- Warehouse Admin receives stock and creates dispatches, in their own warehouse. Several warehouses may exist: with more than one, the receipt and dispatch forms must send `warehouse_id`. A Warehouse Admin cannot act in another warehouse.
- Rollback note: migration `branches/0002` can only be reversed while one warehouse exists.
- Branch Admin receives deliveries and records sales where permitted. Planned: BA also assigns own-branch stock to another branch, voids sales of the own branch and submits price change requests.
- Front Staff records sales. Today front staff can receive stock only through an explicit grant; that grant is being removed (receipt approval is for Super Admin and the receiving Branch Admin, D12, B13.2). Price rights are by role: the per-person Manage prices grant is being removed for Branch Admin and Front Staff.
- Planned for the change requests: price ranges (the maximum is the list price) with branch overrides set by Super Admin or Warehouse Admin; every sale needs customer name and contact and gets an e-receipt; a rejected delivery returns stock to the sender automatically; the audit log is visible per role (none for Front Staff).
- User suspensions and deactivations take effect server-side.

## Backup and restore

Create a database dump:

```powershell
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > backups/mvp.dump
```

Test it only in a throwaway database using `scripts/restore-test.sh` from an environment with Bash. The restore script never changes the running application database.

## Checks

Run:

```powershell
docker compose run --rm web bash scripts/check.sh
```

Do not deploy or load real users until staging, backup, rollback and hosting gates are complete. Before any production release that migrates, get a verified backup and the owner's approval; the category data migration (inventory 0003 to 0007) is destructive in its last step and has not been approved (see RUNBOOK).
