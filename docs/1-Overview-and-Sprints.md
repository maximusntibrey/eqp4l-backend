# Overview and Sprints

**Status:** Current, revised for change requests CR1 to CR9. Shared decisions, contract and sprint plan.

> **Document set.** [README](README.md) · [1 Overview and Sprints](1-Overview-and-Sprints.md) · [2 Frontend](2-Frontend-Requirements.md) · [3 Backend](3-Backend-Requirements.md) · [4 DevOps](4-DevOps-Requirements.md) · `tasks.md` (workspace root) · [SKILLS](SKILLS.md) · [Gaps and actions](PROJECT_GAPS_AND_ACTIONS.md). Background only: [5 Detailed Requirements](5-Detailed-Requirements.md), [6 Functional Workflow Specification](6-Functional-Workflow-Specification.md).

> **Change requests win.** Change requests CR1 to CR9 (generic categories, final permissions, transfer rejection, audit access, customer information, e-receipts, reports, branch pricing and price ranges, warehouse module, screens) replace anything older in this set. The single task file is `tasks.md` in the workspace root; this repo never keeps its own task list. Decisions D1 to D22 are in `tasks.md` "Decisions and open questions". Verified status of what is built is in the workspace `docs/audit-report.md`. In this document **built** means verified in code by the audit; everything else is **planned** with a `tasks.md` ID.

This document describes the Inventory & Warehouse System for Payless4Laptops. It is split into separate files ("tabs") so the frontend and backend teams can work independently:

- **Overview and sprints** (this file): shared decisions, the contract between the two sides, and the sprint plan.
- **Frontend** ([2-Frontend-Requirements.md](2-Frontend-Requirements.md)): everything the user sees and does.
- **Backend** ([3-Backend-Requirements.md](3-Backend-Requirements.md)): everything the server does.
- **DevOps** ([4-DevOps-Requirements.md](4-DevOps-Requirements.md)): how the code is hosted, deployed, backed up and released.
- **Tasks** (`tasks.md`, workspace root): the step-by-step task list, enforced rules and decision list.

## 1. Decisions made

| # | Decision | Outcome |
|---|---|---|
| 1 | Branch access | Front staff can work at any branch. After login they pick the branch they are working in, and every screen then uses that branch's data. Other users have one permanent branch and need an approved request for temporary access elsewhere (planned, `tasks.md` Sprint 5). |
| 2 | Login IDs and roles | Super Admins have their own ID format (for example SA-0001). Every other user has a unique neutral ID (for example USR-0001). Only Super Admins can assign more than one role to a user. Super Admins can do everything any user can do, in every branch. |
| 3 | Approving your own work | Super Admins can approve their own requests, and each self-approval is flagged in the audit trail. All other users cannot approve their own requests. |
| 4 | Barcodes and POS | Barcodes, labels, scanning and POS integration are out of scope and will be added in a later update. |
| 5 | Stock counting | Stock is counted as a quantity per item at each location (the warehouse and each branch). Individual pieces and serial numbers are not tracked (D9, flagged for owner review). |
| 6 | Sales | Users record sales by selecting items. Every sale carries customer information and an actual sale price per line that must sit inside the branch's price range (CR5a, CR8). |
| 7 | Cost and price | Cost price is visible to Super Admin and Warehouse Admin only. Every price record is a range: the **maximum is the list price** (there is no separate list-price field), the minimum is the lowest a seller may charge. A base range applies to all branches and Super Admin or Warehouse Admin may add branch overrides (CR6, CR8). Price rights are by role only; per-person "manage prices" grants are being removed (D12). |
| 8 | Item model | **Categories and their attributes are data, not code** (CR1). Super Admin or Warehouse Admin create categories and define attributes per category. Nothing is hard-coded and no category is seeded: a fresh system is empty. Brand, type, model and specifications are ordinary attributes. Values are stored as JSONB with relational attribute definitions (D1). |
| 9 | Interface | Very minimalist, with simple icons and the same simple layout for every role. |
| 10 | Sprints | Each sprint is 5 working days. The MVP was released as `v1.0.0` at the end of Sprint 2. By owner instruction all change-request work (CR1 to CR9) is delivered in Sprint 3 as `v1.1.0` (D18, D19). `tasks.md` records that the sprint is over capacity. |
| 11 | Scope kept | Cross-branch stock lookup, CSV import with opening balances, customer information, e-receipts, reports, a public catalogue API and an in-app notification system are in scope in the sprints below. |
| 12 | Combined roles | A user with more than one role gets a role switcher (planned, Sprint 5). Every action records the role used. |
| 13 | Transfer rejection | Stock stays with the sender until the receiving Branch Admin approves. A rejection returns the stock to the sender automatically (warehouse for warehouse-to-branch, the sending branch for branch-to-branch) with a required reason and an audit entry (CR3). Short quantities on partial receipts keep the manual resolution path for now (D13). |
| 14 | Sale status words | Completed, Cancelled, Refunded and Exchanged. "Voided" is not used as a status word; the void or reverse action is a cancel that issues a credit note. |
| 15 | Permission matrix | The final matrix is CR2 (see `docs/design/PERMISSION_TABLE.md`, revision awaiting owner approval, `tasks.md` B12.1). Four roles only; the extra `central_warehouse` role stays read-only outside the matrix and is flagged for owner review (D10). |
| 16 | Development gate | Application code may be written because the owner authorised development; `tasks.md` rule 0.7 still applies to new gates. |
| 17 | Audit access | Audit logs are read-only for everyone. Front staff have none, Branch Admin sees events by users of the own branch, Warehouse Admin by warehouse users, Super Admin everything with filters. Scope is applied in the backend query (CR4). |
| 18 | Notifications | One in-app notification system first, with optional email on top. No second mechanism (D14). |

### Assumptions confirmed

- **Pricing:** one base range per item, optional branch overrides, effective price = override if present, otherwise base. Cost visible to Super Admin and Warehouse Admin only.
- **Who confirms receipt at a branch:** Super Admin or the receiving Branch Admin of that branch. Front staff and Warehouse Admin cannot (D12, CR2). Built today: front staff can approve through a per-person grant, which is being removed (`tasks.md` B13.2).
- **Payments, receipts and taxes:** cash, mobile money and card are built. How taxes and levies appear on receipts is still to be confirmed with an accountant. Split payments are Sprint 6.
- **Customer data:** collected under Ghana's Data Protection Act 2012; consent wording and retention are placeholders pending owner and legal confirmation (D17).
- **Connectivity:** the system is online-only for now.

## 2. Roles at a glance

Full matrix: `docs/design/PERMISSION_TABLE.md` (CR2). Short form:

- **Super Admin (SA):** everything, in every branch. Manages users, roles, branches, categories, prices and approvals.
- **Warehouse Admin (WA):** manages categories, attributes and items; sets price ranges and branch overrides; warehouse intake, adjustments and assignment to branches; approves or rejects price change requests; stock reports for all branches and the warehouse; sees cost. Does not sell and does not approve receipts.
- **Branch Admin (BA):** runs one branch. Sells, approves or rejects receipts for the own branch, assigns the own branch's stock to another branch, voids sales of the own branch, submits price change requests, sees own-branch sales and stock reports and own-branch audit events. Sees the own branch's effective price range only. No cost.
- **Front Staff (FS):** picks a branch after login, sells at that branch at a price inside the range, downloads or shares the receipt of own-branch sales. No warehouse access, no reports, no audit access, no cost.
- **Cross-branch lookup:** any user sees other branches' available quantity for an item, plus that branch's maximum price (never the range).

How the rules are enforced is in the Backend tab. How the screens look is in the Frontend tab.

## 3. The contract between Frontend and Backend

- One API contract (an OpenAPI document) is the only link between the two sides. The Backend publishes it first (`docs/api/openapi.yaml`, version 0.9.0 today). The Frontend builds against its own copy using mock responses until the real endpoints are ready.
- The Frontend never hard-codes business rules. Item forms and list columns are built from the category and attribute definitions the Backend returns. Menus and buttons are built from what the user is permitted to do. Messages come from the Backend's error responses.
- The Backend never depends on how screens look. Responses carry data and plain-language errors that name the field at fault.
- Shared conventions: one error format, paginated lists, session-based login, versioned URLs, Idempotency-Key on writes.
- Changing the contract: propose, agree, update the contract file, then both sides adjust. Breaking changes happen only at a sprint boundary. Planned: contract 0.10.0 (`tasks.md` B14.2) and 1.0.0 (B15.10). Endpoint groups, with built or planned labels, are listed in `docs/api/README.md`.
- Integration check: each sprint ends with the Frontend running against the real Backend, locally or on staging.

## 4. Sprint structure

Each sprint is 5 working days. Every sprint includes tests, a security check on new features, a backup check and updated docs. The authoritative sprint plan, task IDs and capacity check are in `tasks.md`; this table is the summary.

| Sprint | Days | Goal | Release |
|---|---|---|---|
| 1 | 1 to 5 | MVP, part 1: setup, login, users and branches, items and stock, warehouse flow | None (tag `sprint-1-demo`). Done |
| 2 | 6 to 10 | MVP, part 2: sales, find, CSV import, dashboard and activity log, shortfall resolution, hardening and deployment | `v1.0.0`. Done (patch `v1.0.1`) |
| 3 | 11 to 15 | Every change request CR1 to CR9: generic categories, final permissions, transfer rejection, scoped audit log, customer information, e-receipts, reports, price ranges and branch overrides, warehouse module, all screens end to end | `v1.1.0`. In progress |
| 4 | 16 to 20 | Branch-level adjustments and reversals, notification centre, reminders, security and operations carry-over | `v1.2.0` |
| 5 | 21 to 25 | Branch access requests, Super Admin-only multi-role assignment, security review. Phase 1 complete | `v1.3.0` |
| 6 | 26 to 30 | Selling part 2: split payments, daily close, partial returns and refunds | `v2.1.0` |
| 7 | 31 to 35 | Role dashboards, sales history filters, price history and activity history screens | `v2.2.0` |
| 8 | 36 to 40 | Extended reports: ageing, valuation, margin and operational history | `v2.3.0` |
| 9 | 41 to 45 | Audited exports, structured logging, media policy and release | `v2.4.0` |
| 10 | 46 to 50 | Website integration: hashed API keys, rate limits, product detail and caching on the public API; cleanup | `v2.5.0` |
| 11 | 51 to 55 | Inspection and grading, supplier records, final hardening and Phase 2 acceptance | `v2.6.0` |

Release tags follow DevOps section 4 and are applied to `main` in both repos at the same time.

Later, not scheduled: barcodes and labels, scanning, per-piece records and serial numbers, POS integration, bundles, stocktake workflow, repair tracking, and SMS notifications.

### Things to watch

- Sprint 3 holds all change-request work as instructed. `tasks.md` shows it far over capacity; the first split candidates (price change requests, effective-dated prices, repeat-customer match, multiple pictures, scheduled reports, share chain, public catalogue API, generic CSV import) are recorded, not applied.
- Production still runs `v1.0.0` or `v1.0.1`. The destructive category migration (inventory 0007) must not run unreviewed: it needs the dry-run report, owner approval and a verified backup (`tasks.md` B11.4 to B11.6, O3.6).
- Start preparing the product list for the CSV import early, because it usually takes longer than expected.
