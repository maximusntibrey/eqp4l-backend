# Requirements Digest (B1.4)

Short version for day-to-day use, revised for change requests CR1 to CR9 (they win over older text). Full text wins on any difference. Built = verified by the audit; planned = has a `tasks.md` ID (workspace root, the single task file; decisions D1 to D22 are there). Refs: OVR = 1-Overview-and-Sprints, FE = 2-Frontend, BE = 3-Backend, SPEC = 6-Functional-Workflow-Specification, DEC = workspace CLAUDE.md decisions, tasks.md = tasks.md.

## Product
- Inventory and warehouse system for Payless4Laptops: one central warehouse plus branches; stock counted as quantity per SKU per location, no per-piece tracking (OVR 5, BE 14). Online only. GHS, Africa/Accra.
- Backend = Django REST + PostgreSQL. The OpenAPI contract is the only link to the frontend (OVR 3, tasks.md 0.2).
- MVP = Sprints 1-2, released as `v1.0.0` (patch `v1.0.1`). Sprint 3 delivers all change requests as `v1.1.0` (in progress). Barcodes are out of scope.

## Roles and access (BE 2, OVR 1-2)
- Roles: Super Admin (SA-0001 IDs), Warehouse Admin, Branch Admin, Front Staff (USR-0001 IDs). IDs immutable, never reused. Only SA assigns more than one role. An extra read-only `central_warehouse` role exists in code, outside the CR2 matrix, flagged for review (D10).
- Final permissions are the CR2 matrix in `design/PERMISSION_TABLE.md` (awaiting owner approval): WA and SA set price ranges and manage categories and items; BA and FS do not. BA sees only the own branch's effective range; FS the same for the working branch. WA: warehouse intake, adjustment, assignment, stock reports, price request decisions; no selling or receipt approval. BA: sells, approves receipts and voids own-branch sales, assigns own-branch stock to another branch, submits price requests, own-branch reports and audit. FS: sells at the working branch, own-branch receipts, no warehouse, reports or audit.
- Front Staff pick any active branch after login, switches logged. BA and WA have one permanent location. Temporary access requests are Sprint 5.
- Every protected action checked on the server: role, active branch, approved access. Built today also per-person grants (Receive stock, Manage prices, discount); CR2 and D12 remove the price grant for BA and FS and the receive grant for FS (B13.2).
- Cross-branch lookup: any user sees other branches' quantity by branch name; planned: that branch's maximum price, never the range (B14.7). Cost price only for SA and WA.
- SA can self-approve (flagged in audit); nobody else can (OVR 3).
- Password: one-time password shown once on create or reset, forced change at first login (DEC C5).

## Stock rules (BE 3.8, SPEC 11, DEC)
- Per SKU per location: on_hand, reserved, quarantined. Available = on_hand - reserved. In transit is derived from open dispatch lines.
- Dispatch: sender reserved +q (stock stays with the sender until the receiving BA approves). Receipt of accepted a: sender reserved -a and on_hand -a, destination on_hand +a. **CR3:** a full rejection returns the stock to the sender automatically (planned, B13.1; built today it stays reserved as a shortfall). Short quantities on a partial receipt keep the manual resolution path (D13).
- Shortfall resolution (admin roles, note required, built): return = reserved -q; loss = reserved -q, on_hand -q; damage = reserved -q, on_hand -q at sender, destination quarantined +q.
- Warehouse module (planned, CR7): warehouse page (total, unassigned, in transit, assigned), multi-branch assignment, adjustments (damage, loss, found, count; reason; append-only), branch-to-branch transfers (B13.10 to B13.14).
- No negative stock. Every change through ONE stock service: atomic, row-locked, idempotent, one append-only ledger row per bucket change with a stable source reference and line ID (GAP-C02). Ledger and audit are append-only.

## MVP functions by day (BE 12)
- Day 1: permission table, ERD, contract, CI, check command, digest.
- Day 2: schema, user model and ID generator, login, sessions, rate limit, login log, permissions, seed (SA-0001, 3 branches, sample items and stock).
- Day 3: working-branch select and switch, branch API, user API (reset password, per-person permissions), dashboard shell.
- Day 4: item API (common fields, key specs, Draft/Active, one image), stock service, balances, stock query.
- Day 5: warehouse receipt (supplier name, lines, quantity, cost), dispatch (WA only), branch receiving with shortfall flag, waiting-at-branch queries.
- Day 6: sale API (price from price list, payment method, overselling blocked), sales list, Find with other branches' quantities, CSV import with opening stock and error report, cancel sale (SA, BA, reason, reversal).
- Day 7: dashboard and activity endpoints; shortfall resolution (return, loss, damage) with mandatory note.
- Days 8-10: end-to-end, permission and branch-isolation tests, performance and security check, backup and restore test, production release after owner go-ahead.

## Items and money (BE 3, DEC)
- Item: SKU (immutable once used), name, category, status Draft/Active/Discontinued, one image, notes, and the attributes of its category. **Categories and attributes are user-defined data (CR1); there are no fixed categories, sub-types or condition and grade lists, and none are seeded.** Brand, type, model and specifications are ordinary attributes (values JSONB, definitions relational, D1). Built: category and attribute API; still to remove: seed, legacy catalogue, required brand (B11.3, B12.2, B14.3). Only Active items move. No delete once used.
- Prices (CR6, CR8): every price is a range, 0 < min <= max; **the maximum is the list price**; a base range for all branches plus SA/WA branch overrides; effective = override else base. A sale line carries an actual price that must be inside the selling branch's effective range for every role including SA. Public API: maximum only, never the minimum. Planned (B12.7, B12.8, B13.7); built today is one `selling_price` per SKU. Cost recorded at receipt, average cost, visible to SA and WA only. Optional reorder level per item per location. Optional bin label.
- Every sale: customer name and contact (email optional); e-receipt with sequential immutable number, PDF, email and secure link; void issues a credit note (planned: B13.9, B14.11, B14.13, B15.2, B14.14).
- Reports (planned): sales (SA all, BA own) and stock (SA and WA all, BA own), scheduled in Africa/Accra plus on demand (B14.15, B14.16, B15.3).
- Audit (CR4): read-only for everyone; FS none; BA own-branch users; WA warehouse users; SA all with filters (B14.1).
- Money: Decimal, 2 dp. Sales never edited; cancellation is a linked reversal. Statuses: Completed, Cancelled, Refunded, Exchanged.

## Quality gates (tasks.md 0.3, SKILLS)
- Tests per step (happy, rejection, permission, failure); one check command green; docs and ticks updated; no secrets in git; migrations never edited after applied; ERD and permission table approved before any migration (B1.1, B1.2).
- Out of scope now: barcodes, per-piece records and serials, POS, SMS, offline, stocktake, bundles (BE 14). Email is in scope only for receipts and alerts (O3.14).

## Where things are
- Permission table: `docs/design/PERMISSION_TABLE.md` (MVP rows approved 2026-11-23; CR2 revision awaiting owner approval). ERD: `docs/design/ERD.md` (MVP model approved 2026-11-23; CR1 to CR9 model awaiting approval). API endpoint groups, built or planned: `docs/api/README.md`. Decisions and open questions: `tasks.md` D1 to D22.
- Check command: `docker compose run --rm web bash scripts/check.sh`. Install register: SKILLS Appendix A.
