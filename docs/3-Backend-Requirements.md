# Backend Requirements

**Status:** Current, revised for change requests CR1 to CR9. Applies to the `eqp4l-backend` repo only.

> **Document set.** [README](README.md) · [1 Overview and Sprints](1-Overview-and-Sprints.md) · [2 Frontend](2-Frontend-Requirements.md) · [3 Backend](3-Backend-Requirements.md) · [4 DevOps](4-DevOps-Requirements.md) · `tasks.md` (workspace root) · [SKILLS](SKILLS.md) · [Gaps and actions](PROJECT_GAPS_AND_ACTIONS.md). Background only: [5 Detailed Requirements](5-Detailed-Requirements.md), [6 Functional Workflow Specification](6-Functional-Workflow-Specification.md).

Everything the server must do: data, rules, APIs, security, reports. Screens are in the Frontend tab ([2-Frontend-Requirements.md](2-Frontend-Requirements.md)). Shared decisions and the contract are in [1-Overview-and-Sprints.md](1-Overview-and-Sprints.md). Hosting, scheduler, storage and backups are in [4-DevOps-Requirements.md](4-DevOps-Requirements.md). Steps are the `B` tasks in `tasks.md` (workspace root).

> **How to read this.** Change requests CR1 to CR9 win over any older text. Each capability is labelled **Built** (verified in code by the audit, branch `sprint/3-cr-implementation-v2`) or **Planned** (with its `tasks.md` ID). Nothing is called built because a file exists; anything the audit could not confirm is marked UNKNOWN. Test counts and a green suite are not re-verified here.

## 1. Decisions and shared rules

Decisions, assumptions and the roles summary are in the Overview tab. Decisions D1 to D22 are in `tasks.md`. This tab covers the backend only.

## 2. Locations, roles and access

- **Locations (Built):** one table of locations of kind warehouse or branch; several warehouses are allowed. Each location holds its own stock balances.
- **Roles (Built):** Super Admin (SA), Warehouse Admin (WA), Branch Admin (BA), Front Staff (FS). One account per person. Only Super Admins assign more than one role. The role `central_warehouse` exists in code and is formalised in the CR2 matrix: `central_warehouse` is the all-warehouses role (owner decision 2026-11-30): not read-only, it has Super-Admin-level view and management of every warehouse, but no selling and no user management; exact action list is a default to confirm (B12.1, D10). **Built (B12.1):** it acts in every warehouse and never in a branch (`can_act_in`), with intake, assignment, adjustment, warehouse page and stock reports; no selling, user, cost, catalogue, price, audit or dashboard action; the questions for the owner are at the end of section A of `PERMISSION_TABLE.md`.
- **Login IDs (Built; CR13, B17.4):** `SA-####` Super Admin, `WA-####` Warehouse Admin, `BA-####` Branch Admin, `USR-####` everyone else (Front Staff, Central Warehouse); one counter per prefix, never reused. Existing Warehouse and Branch Admins were renamed by migration `accounts.0007` (owner decision 2026-12-08: take a backup first; deploy with the release only). The old ID goes to `RetiredLoginId` (append-only, unique): it no longer signs in, is never issued again, and still resolves to the person on old receipts and in the audit scope; audit rows keep the old text. The immutability trigger stays, and allows a change only inside a transaction that sets `app.login_id_rename` (the migration). A later role change does not rename the ID (OQ-B17-2). Login lockout (5 failures per 15 minutes per login ID and IP), Argon2, 10-character minimum, one-time password shown once, forced change at first login.
- **Super Admin (Built):** can do everything in every branch; actions are recorded under the SA's own ID. Self-approval is allowed and flagged.
- **Front staff (Built):** choose a working branch after login; the server scopes every request to it. The first branch chosen on an Africa/Accra day is restored at later logins that day.
- **Final permission matrix (CR2):** `docs/design/PERMISSION_TABLE.md`. Every row is enforced server-side with a 403 and a test per role and action (`tasks.md` B12.1, B13.2, B13.15).
- **Differences between built and CR2:** done in B12.1 (the matrix is encoded in `roles/permissions.py` and tested cell by cell): price-range rights belong to SA and WA by role; the per-person grants `manage_prices` and `receive_stock` add no action for anyone; Front Staff no longer hold `dispatches.view`; the branch-to-branch and adjustment actions exist. Still planned: the endpoints behind them and the 403 sweep (`tasks.md` B13.2, B13.12, B13.15).
- **Cross-branch stock lookup (Built):** any logged-in user sees other branches' available quantity for a selected item. Planned (B14.7): the other branch's maximum price is shown too, never the range.
- **Server-side enforcement (Built):** deny by default, role and branch scope checked in permission classes and again in services; out-of-scope ids return 404.

## 3. Items, categories and attributes (CR1)

### 3.1 Principles

- No hard-coded categories or fields and no seeded categories. A fresh system has zero categories and shows an empty state (create prompt for SA and WA, "ask an admin" for others). Built (B11.3, B12.2): the three seeded categories and the legacy catalogue code (`inventory/catalog.py`, `key_specs`) are gone; `Item.key_specs` was copied into attributes (inventory 0008) and dropped (0009). The contract still lists the retired `key_specs` (always `{}`) and `GET /item-field-definitions/` (now derived from attributes) until their removal at the sprint boundary (B13.4). **Decision (B12.6, owner 2026-11-30): no serial numbers anywhere; individual units, if ever needed, are modelled with custom category attributes (CR1).**
- Brand, type, model and specifications are ordinary attributes of a category, not fixed columns. Built today: `Item.brand` is still a required foreign key; planned removal B14.3.

### 3.2 Categories and attributes

| Capability | Status |
|---|---|
| Create, rename, reorder, deactivate and reactivate categories (SA, WA). Never hard-deleted: no delete endpoint, `Item.category` is protected | Built (B11.1, B11.2) |
| Category internal key unique, case-insensitive name unique at database level | Built (B12.2: constraint on lower(name), inventory 0010). CR11 (B17.3): a category is written with a name and its attributes only; the key is derived from the name on create (`gaming-laptop`, `-2` on a clash), fixed, read-only. No schema change. `is_active` and the display order stay (deactivate and reorder), OQ-B17-3 |
| Attribute fields: label, internal key unique within the category, data type, required, options, order, active flag | Built |
| Attribute data types: text, number (integer), decimal, yes/no, single-select, multi-select | Built |
| Attribute type `date` (ISO 8601 text, a real calendar day) | Built (B12.3) |
| Attribute fields unit, help text, searchable/filterable, show-in-list; internal key generated from the label (suffix _2, _3 on a clash) | Built (B12.3). A client may still send its own key |
| Deactivate attributes, never delete; stored values kept | Built |
| Data type fixed after creation | Built (stricter than required: fixed always). Wording "locked once values exist" is the CR rule |
| Options may be added; removing an option in use is blocked with a 409 and a count | Planned (B13.5). Today the whole option list is replaced and in-use options are not checked |
| Required attributes enforced when an item moves from Draft to Active, with server-side value validation | Built |
| Empty-state hint for the frontend (no active category, can create) | Built (B12.5): `catalog` in `GET /auth/me/` |

### 3.3 Item core

Item fields: name, SKU, category, status, description or notes, one image, `show_on_website`, search keywords, and the category attributes in `dynamic_attributes`.

- SKU: unique, system-generated or imported, never reused, immutable once used in a transaction (Built).
- Status Draft, Active or Discontinued; only Active items can be received, assigned or sold; Discontinued is final; items with history are never deleted (Built).
- Edits are audited with before and after values; duplicate warnings on near-identical name (Built; the warning is keyed on brand today and must change with B14.3).
- Pictures: one image today, JPEG, PNG or WebP up to 5 MB (Built). Several pictures with an order and size limits: Planned (B15.9, P2).
- Base price range (min and max): Built (section 4; `selling_price` stays a read-only alias of the maximum until B13.4's contract sync). The item form takes only a category, its attribute values and the range (B13.20); the item name is the typed Name, a built-in locked attribute of every category together with Brand (B18.1, CR18; the system-made name of B13.21 is reversed).
- Cost: recorded at goods receipt, stored in a separate table as average cost, never serialised for BA, FS (Built).
- Reorder level per item per location and optional bin label on stock rows (Built).

### 3.4 Storage decision (D1)

Attribute definitions are relational (`Attribute` table); attribute values are JSONB in `Item.dynamic_attributes` (decimals stored as strings today). Entity-attribute-value is rejected: a few thousand items, joins add cost and no integrity benefit. Built (B12.4): the decision is in the ERD; whole numbers are stored as JSON numbers, decimals stay exact strings (a JSON float is not exact); a GIN `jsonb_path_ops` index serves equals and multi-select filters (inventory 0012, EXPLAIN evidence in the ERD). Legacy `Item.key_specs` and `inventory/catalog.py` are removed (B11.3).

### 3.5 Search and filtering

- Built: search by name, SKU and brand name; filter by status, category and brand.
- Planned (B13.13): filter by category and searchable attributes (equals, ranges, multi-select contains), list returns the show-in-list columns, an index is used on 10k items. Stock availability, branch and low-stock filters are in the stock and warehouse views.

### 3.6 Bulk import and export

- Built: CSV import with dry run, row-numbered error report and opening balances written through the stock service. Columns beyond the base ones are attribute keys of the row's category (B11.3: no hard-coded legacy columns; a header that matches no attribute is refused, a row naming an attribute its category lacks is a row error; B14.10 completes the format). B18.1 (CR18) brings the `name` and `brand` columns back as the built-in attributes; a single `selling_price` is not accepted.
- Planned (B14.10): generic import with category plus attribute keys and price min and max, no hard-coded columns. Planned (B14.9): block or flag opening-balance imports at branches because they create branch stock with no warehouse source.
- **CR10 review flow (Built, B17.2):** `POST /item-imports/review/` sorts the rows into ready, to fix and duplicates and writes nothing; `POST /item-imports/confirm/` takes the reviewed and corrected rows, checks them all again, drops duplicates again and imports in one transaction, or imports nothing when a row is still incomplete. No state is kept between the steps. The one-step `POST /item-imports/` is unchanged. "Duplicate" = the same SKU, or without a SKU the same category and attribute values (case and spaces ignored); price, quantity and cost are not part of the identity (OQ-B17-4).
- **CR14 role-scoped assignment (Built, B17.5):** `roles/constants.py` holds the permissions each role may hold and the location kind it takes; the server refuses anything else and `GET /users/assignment-rules/` publishes it for the user screens.
- Every export is audited (Built for the activity-log CSV export; other exports are Sprint 9).

### 3.7 One-off data migration of existing data (CR1)

Existing laptop, accessory and part data is copied into attributes by inventory migrations 0003 to 0007 (Built: 0006 copies, 0007 drops the legacy columns, which is destructive). Review and approval before any run is required and not done: dry-run report on a production copy, owner sign-off, verified backup, 0007 released separately (Planned: B11.4, B11.5, B11.6, O3.6, O3.8). Whether production already applied 0007 is UNKNOWN (O3.3).

### 3.8 Validation rules

- Quantities are positive whole numbers. Stock never goes negative (Built).
- Prices: 0 < min <= max, GHS, two decimals (Planned; today only `>= 0`).
- Enumerated attribute values come from the attribute's options, validated server-side (Built).

## 4. Pricing (CR6, CR8)

### 4.1 Price range

- Every price record has a minimum and a maximum. **The maximum is the list price**; there is no separate list-price field. Rule 0 < min <= max.
- A **base range** applies to every branch. **Branch overrides** (Super Admin or Warehouse Admin) give a branch its own min and max, prefilled from the base, with a required reason; bulk branch selection in one action. One override per item per branch.
- **Effective price** = branch override if present, otherwise the base range. One function is used by items, stock views, sales, receipts, reports and the public API. Removing an override reverts the branch to the base; a base change flows to branches without an override.
- Status: **Built** (B12.8 range model: `min_price` and `max_price` on `ItemPrice`, `selling_price` a read-only alias of the maximum; B12.9 `BranchPrice` model, `inventory/pricing.py` set and remove services with audit, and the one effective-price function, already used by the sale). **Planned:** the override HTTP endpoints, the role-aware readers (B13.6, B14.7) and the actual sale price (B13.7).
- **Day 13 (Built, unpublished until contract 0.10.0):** the minimum is nullable (B13.17, owner OQ-54): an existing price became the maximum with the minimum empty (migration 0017); the item shows `needs_minimum` and a sale line for it is refused until SA or WA enter a minimum. Readers are role aware (B13.6): SA and WA the base range, BA and FS the effective range of their working branch (minimum included), `central_warehouse` the maximum only. A sale line takes the actual `unit_price` (default the effective maximum) and is refused outside the selling branch's effective [min, max], inclusive, for every role including SA (B13.7: 400 on `lines[i].unit_price`, nothing saved); each line snapshots maximum, minimum, actual price and the per-unit discount (B13.8).
- Planned P2: effective-dated prices (B15.8).

### 4.2 Who may set and see prices

- Set base ranges and branch overrides: SA and WA, by role. Not BA or FS (Built, B12.1: the per-person grant is inert).
- View: every role sees the item and its maximum price. SA and WA see all ranges. BA and FS see only the effective range of their own selling branch, enforced in the API response, not the screen. Another branch's price is shown as that branch's maximum only (D8, B13.6, B14.7).
- Public API: maximum only, never the minimum and never cost (B14.17, X14.1).
- Cost: SA and WA only (Built).

### 4.3 Price audit

Every base or override change is audited: who, item, branch, old and new min and max, reason (required for overrides). Planned (B14.6). Today a price change appears only inside the item-update snapshot.

### 4.4 Price change requests (P2, CR6b)

BA submits a request for the own branch: item, proposed maximum and optional minimum, reason. One pending request per item per branch; the BA may withdraw it. SA or WA approve (this creates or updates the branch override from approval time) or reject with a reason. Notifications go through the single notification system; every step is audited. Visibility: SA and WA see all, BA sees the own branch's. Planned (B15.7, F15.10).

## 5. Warehouse module (CR7)

| Capability | Status |
|---|---|
| Stock balances per location: on hand, reserved, quarantined, available = on hand minus reserved; in transit derived from open dispatch lines | Built |
| Warehouse intake by SA, WA, central: a goods receipt with supplier name, unit cost per line, average-cost update, ledger and audit | Built (B13.19 verified with role tests): the received quantity is warehouse on hand with nothing reserved, i.e. unassigned stock. Supplier and cost are extra required inputs today (F14.8 adapts the screen) |
| Warehouse summary per item: total, unassigned, in transit, assigned, with search, attribute filters, low and zero flags; BA sees only own-branch assignments, FS 403 | Planned (B13.14). Pieces exist (stock balances, `/stock/`, dashboard low stock) |
| Assign unassigned stock to one or more branches in one atomic action, over-assignment blocked, stock stays with the warehouse until the receiving BA approves | Built (B13.10, unpublished until contract 0.10.0): `POST /assignments/` takes several branches and a quantity per item and branch, reserves everything in ONE stock operation, names the line that over-assigns (409 `insufficient_stock`, `branches[i].lines[j].quantity`); the stock stays reserved at the warehouse until each branch approves. `POST /dispatches/` (one branch) stays |
| Assignments list with status (pending, approved, rejected), who assigned, who decided, reasons; BA incoming list for the own branch only | Planned (B14.8). Built today: dispatches list with statuses in_transit, completed, partially_received, rejected |
| Adjustments: damage, loss, found, count correction, reason required, append-only, through the stock service | Built (B13.11, unpublished until contract 0.10.0): `POST /stock-adjustments/`, `GET /stock-adjustments/` and `/{id}/`; new movement types `adjustment_damage`, `adjustment_loss`, `adjustment_found`, `adjustment_count`; SA, WA own warehouse, central; never below zero or below what is reserved |
| Movement ledger, append-only with database triggers | Built (`/stock/movements/`) |
| Reconcile branch stock that has no warehouse source (CSV opening balances at branches, cancellation credits) | Planned (B14.9) |
| Concurrency safe: ordered row locks, advisory lock for idempotency, check constraints | Built |
| Quantity-based tracking, no serial numbers | Decision: no serial numbers, custom attributes instead (owner 2026-11-30, B12.6, D9) |
| Notifications on assignment and decision through the single notification system | Planned (B12.9) |
| Reports include warehouse stock and movements | Planned (B14.16) |

## 6. Transfers and receiving (CR3)

1. Sender chooses destination, items and quantities. The system validates available stock and reserves it at the sender (Built). Stock stays with the sender until the receiving BA approves.
2. The receiving Branch Admin (or Super Admin) enters the quantity that arrived and chooses approve all, approve partially (note required) or reject (reason required). Only accepted quantity is credited. The sender cannot approve receipt. WA and FS cannot approve (CR2). Built, except that FS can approve through the `receive_stock` grant until B13.2 removes it.
3. **Rejection returns stock to the sender automatically**, status Rejected, reason required, audit entry including the return. **Built (B13.1):** a full rejection posts the return in the same transaction (movement type `dispatch_return`, the sender's reserved stock released: the warehouse's unassigned stock for a warehouse sender, the branch for a branch sender); the audit event records `returned_to_sender`; no shortfall is created. Dispatches rejected before CR3 (no `returned_at`) keep their open shortfall until a person resolves it (return to sender, confirm loss, record damage, `POST /shortfalls/{id}/resolve/`); B14.4 migrates them.
4. Partial or short receipts: auto-return only on full rejection; short quantities keep the manual resolution path until B14.4 decides otherwise and migrates open shortfalls (D13).
5. **Branch-to-branch transfers** (SA, or BA for own-branch stock only; WA and FS 403) and warehouse-to-warehouse transfers reuse the same reserve, receive, reject flow. **Built (B13.12, unpublished until contract 0.10.0):** `POST /transfers/` (branch to branch: SA, or the sending BA for the own branch's stock; warehouse to warehouse: SA only; WA, FS and central 403); the sending BA can follow the transfer in `/dispatches/`.
6. Notifications on incoming transfers and decisions use the single notification system (Planned, B12.9). Overdue reminders are Sprint 4.

## 7. Sales, customers and receipts (CR5, CR8)

### 7.1 Sales

- Built: sales are recorded in the working branch, payment cash, mobile money or card; stock deducted, ledger and audit written together; overselling blocked; cancel by SA and BA (own branch) with a reason and a reversal; sales are never edited. Built today the price is read from the price list and the client cannot send a price.
- **Actual sale price (Planned, B13.7):** the sale line carries an actual unit price, defaulting to the effective maximum. The server rejects any line outside the selling branch's effective [min, max], inclusive, with no role exempt (SA included). To sell outside the range an SA or WA changes the range first, which is audited (D6).
- **Line snapshots (Planned, B13.8):** maximum, minimum, actual price and discount (maximum minus actual) are stored on each line; existing lines are backfilled with min = max = unit price. BA and FS serializers never carry the minimum.
- **Audit (Planned, B14.5):** entered price against list price on every sale, and every blocked out-of-range attempt (who, item, branch, entered price), written outside the rolled-back transaction.
- Split payments, daily close, partial returns and refunds are Sprint 6.

### 7.2 Customer information (CR5a, Planned B13.9)

Customer name and contact number are required on every sale; email is optional and prompted. Phone and email formats are validated. Stored with the sale and visible only to roles that can view the sale; changes to a completed sale's customer data are audited without personal data in the before and after values. P2: repeat-customer match by phone, branch-scoped (B15.6). Data protection under Ghana's Data Protection Act 2012: consent wording stored with each sale, retention command, role access list, export and erase procedure (B15.5; retention period is a placeholder, D17).

### 7.3 E-receipts (CR5b, Planned)

- Unique, sequential, gap-free and immutable receipt number from a counter under a lock, not derived from the sale primary key (D5). Built today: `SAL-######` sale reference only.
- Frozen contents: shop, branch, date and time, receipt number, served by, customer name and contact, items with name, category and key attributes, quantity, actual price, totals, thank-you line. Never shows the minimum price or any discount against the range (B14.11).
- PDF download from the sale record by anyone who can view the sale (SA any branch, BA and FS own branch), each download audited (B14.13).
- Share by email and by a secure link: random 128-bit token stored hashed, expiry, revocable, throttled, opening a mobile-friendly public page; each share audited (B15.2).
- No in-place edit of a completed sale. Void or reverse by SA or BA (own branch) with a reason issues a new numbered credit note; the original stays immutable (B14.14).

## 8. Notifications, dashboards and reports

**Notifications (Built in part, B12.10, D14):** `notifications` app, `notify()`, `GET /notifications/` and mark-read; producers and optional email are planned. One in-app system: a notification has a recipient or role plus scope, type, payload and read time; list and mark-read endpoints; a `notify()` service; optional email on top. Used by assignments and decisions, rejections, price requests and report failures. Notifications never grant permission or approve anything and a failed notification never rolls back a stock change. Built today: none (only polled `/dispatches/waiting/` and dashboard counts).

**Dashboard data (Built):** counts, low stock, stock per location, recent activity (scoped; FS has no dashboard). Planned: `recent_activity` follows the new audit scope (B14.12).

**Reports (CR5c, Planned B14.15, B14.16, B15.3):**

- **Sales report:** by period, items, totals, staff, category, discount totals. SA all branches with filters for branch, category and staff; BA own branch; WA and FS none.
- **Stock report:** levels per category and item, low and zero stock, transfers and assignments in and out, warehouse stock and movements. SA and WA all branches plus the warehouse; BA own branch; FS none.
- Daily, weekly and monthly scheduled reports (time zone Africa/Accra) kept as downloadable history, plus on-demand reports for any date range. Formats: PDF for reading, CSV for data, XLSX optional (D3). Files are immutable once generated, stored with a checksum and kept under a retention rule; generation and downloads are audited; failures raise an alert.
- Scope is enforced in the query, not only in the screen.
- Built today: a plain sales list, `/stock/`, `/stock/movements/`, and the activity-log CSV export. Extended reports (ageing, valuation, margin) are Sprint 8.

## 9. Audit and tracking (CR4)

- The audit trail is append-only (model and database triggers) and read-only for everyone including SA (Built).
- **Access rules (Built, B14.1; sweep B14.12):** FS has no access: 403 on every audit endpoint, export and dashboard widget, and no menu entry (tested). BA sees events by users of the own branch. WA sees events by users in the warehouse scope, including their own item, category and price events. SA sees everything with filters for job type or role, date range, branch, action type and user. Scope is applied in the backend query. Built today: BA and WA are scoped by the event's location, not by the acting user; events without a location (category, item, price, user changes) are visible to SA only; there is no role filter.
- **Where audit data is exposed (Built):** `GET /activity-log/`, `GET /activity-log/export/` (CSV, 5000 rows, formula-injection guard), `GET /dashboard/` field `recent_activity`, the `/auth/me/` Activity link, and nothing else (the Django `/admin/` is removed and answers 404, B16.3). Before and after JSON is stored but not serialised.
- **Events to log:** category, attribute, item, price and range changes; warehouse intake, adjustment, assignment, receipt and rejection; sale with entered against list price and blocked out-of-range attempts; receipt download and share; report generation and download; price change requests; user changes with who, what, when, before and after. Built: category and attribute changes (no location), item changes, goods receipts, stock posts, dispatches, shortfall resolutions, sales and cancellations, CSV imports, user changes, login events. The rest is Planned (B14.5, B14.6, B15.4).
- No customer contact details and no cost in before and after values (Planned rule and test, B14.12).
- The stock ledger is append-only and every movement references its source (Built).

## 10. Integrations and the public API

- **Public catalogue API (Planned, B14.17, CR1, CR6, CR8):** unauthenticated, read-only, throttled. Returns active items with `show_on_website` only: search and filter by category and searchable attributes, availability (aggregate), and the effective **maximum** price per branch. **It returns the maximum (list) price only and never the minimum, never cost, customers or sales.** Built today: no public data endpoint exists (only `/health/`, `/auth/csrf/`, `/auth/login/`); the `show_on_website` flag is stored but never read.
- Hashed API keys, rate limits, product detail and caching are Sprint 10.
- Lead capture and the AI agent are not scheduled.
- Email delivery for receipts needs a provider and sending domain (DevOps O3.14).

## 11. Non-functional requirements

- **Security (Built):** deny-by-default permissions, Argon2, sessions with CSRF, login lockout, HTTPS settings, CORS allow-list, idempotency on writes, secrets only in the environment. **Planned:** general API throttling and proxy-aware client IP (B13.3; today the login lockout keys on `REMOTE_ADDR`, wrong behind the Railway proxy), role-aware serializers with a per-role response-schema test so the minimum price never leaks (B13.6, X14.1), a customer PII leak test (X15.1).
- **Data integrity (Built):** transactions and row locks for every stock change, idempotency keys, timezone-aware timestamps (Africa/Accra).
- **Performance:** search and lists within about two seconds under normal load. Item search uses `icontains` with no trigram index and JSONB values have no GIN index yet (B12.4, B13.13).
- **Reliability:** daily backups and a tested restore are required; hosted production backups are not in place (DevOps O3.7, O3.9).
- **Testing:** the audit counted 461 test functions with a 90% coverage gate; not re-run in this revision (UNKNOWN until `tasks.md` X11.1). Planned: a role-by-action matrix for every new endpoint (B13.15) that fails when an operation lacks `x-permission`.

## 12. Backend plan

The authoritative plan, task IDs, dependencies and capacity check are in `tasks.md` (workspace root). Summary:

| Sprint | Backend focus | Release |
|---|---|---|
| 1 | Setup, login, users, branches, items, stock, warehouse flow | Demo. Done |
| 2 | Sales, find, CSV import, dashboard, activity log, shortfall resolution, hardening | `v1.0.0`. Done |
| 3 | CR1 to CR9: category cleanup and generic items (B11.x, B12.2 to B12.5, B13.3 to B13.5, B13.13), permission matrix (B12.1, B13.2, B13.15), price range, overrides and sale enforcement (B12.7, B12.8, B13.6 to B13.8), warehouse and transfers (B13.1, B13.10 to B13.12, B13.14, B14.4, B14.8, B14.9), audit scope (B14.1, B14.12, B15.4), customers, receipts, PDF, share, void (B13.9, B14.11, B14.13, B14.14, B15.2, B15.5), reports (B14.15, B14.16, B15.3), notifications (B12.9), public API (B14.17), contracts 0.10.0 and 1.0.0 (B14.2, B15.10) | `v1.1.0` |
| 4 | Branch-level adjustments and reversals, notification centre, reminders, carry-over | `v1.2.0` |
| 5 | Branch access requests, SA-only multi-role assignment, security review | `v1.3.0` |
| 6 | Split payments, daily close, partial returns and refunds | `v2.1.0` |
| 7 | Role dashboards, sales history filters, price history and activity history | `v2.2.0` |
| 8 | Ageing, valuation, margin and operational reports | `v2.3.0` |
| 9 | Audited exports, structured logging, media policy | `v2.4.0` |
| 10 | Website integration: hashed API keys, rate limits, product detail, caching | `v2.5.0` |
| 11 | Inspection and grading, supplier records, hardening, acceptance | `v2.6.0` |

## 13. Backend acceptance criteria

### MVP (end of Sprint 2, `v1.0.0`): delivered, verified by the audit with caveats

- Unique generated login IDs; working-branch selection; draft and active items; warehouse receipts; dispatch and branch receiving; sales that deduct stock with ledger and audit; cancellation by reversal; cross-branch quantity lookup; CSV opening balances; traceable movements.
- Caveats from the audit: hosted backups and restore (B9.3, O2.2, O2.3) and the real data load (B10.2) are not evidenced.

### Sprint 3 exit (`v1.1.0`, Planned)

- Every CR1 to CR9 requirement is delivered and tested; a fresh install has no categories; a category with attributes and an item with a base range and a branch override can be created through the API.
- Permission matrix tested for every role against every action; FS 403 on audit and warehouse endpoints; BA and FS never receive another branch's range or any minimum outside their own effective range.
- Sale price outside the effective range is rejected for every role including SA; sale lines snapshot maximum, minimum, actual price and discount; every sale has customer information and a numbered immutable receipt with PDF, email and secure link.
- Rejected receipts return stock to the sender automatically; warehouse intake, multi-branch assignment, adjustments, branch-to-branch transfers and the warehouse summary reconcile with the ledger.
- Scheduled and on-demand reports are scoped per role, immutable and audited; audit scope enforced in the query.
- The category migration is approved and run with a verified backup; contract 1.0.0 is published and synced; docs match code.

### Later phases

Acceptance for Sprints 4 to 11 is in `tasks.md` under each sprint.

## 14. Out of scope and deferred

- **Barcodes and labels, scanning, per-piece records and serial numbers:** out of scope. Ledger rows keep a stable source reference and line ID so a unit link can be added later (GAP-C02).
- POS integration and hardware, bundles, stocktake workflow, repair tracking, SMS notifications, offline mode.

- **Branch adjustments and reversals (Built, B16.1, contract 1.1.0):** `GET/POST /branch-adjustments/`, `GET /branch-adjustments/{id}/`, `POST /branch-adjustments/{id}/decision/`. A request (SA, BA own branch, FS working branch; OQ-78) changes no stock; approval (SA, BA own branch, never their own request; SA self-approval flagged) posts a normal `StockAdjustment` through the one stock service (ledger and audit in the same transaction, never negative or below reserved); a reversal is a compensating adjustment linked to the original (`reverses`, ledger `reverses_movement`). Request, decision, lines and adjustment are append-only.
