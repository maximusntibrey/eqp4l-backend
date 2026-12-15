# API contract

`openapi.yaml` is the published contract (OpenAPI 3.0.3, version 1.2.0), written first for the frontend (`tasks.md` B1.3, workspace root).

- This file is the published contract. From B2 onward the drf-spectacular generated schema must match it; the diff is checked in B5.6.
- Changes after publication need owner approval (SKILLS "API Development Standards"). Breaking changes only at a sprint boundary.
- Contract-sync guard (X12.1): `openapi.sha256` holds the hash of `openapi.yaml` (line endings ignored). `tests/test_contract_sync_guard.py` fails when the contract changes without `python scripts/contract_hash.py --write`. The frontend compares its synced copy with this hash; `python scripts/contract_hash.py --against <other openapi.yaml>` compares two copies by hand. Neither project reads the other's folder.
- Every operation has `x-permission`, taken from `docs/design/PERMISSION_TABLE.md`.
- Validated by `tests/test_openapi_contract.py` (schema validity, every path under `/api/v1/` or `/health/`, permission on every operation, Idempotency-Key on every state-changing operation except login, logout and password change, status enums match the SKILLS mapping, no cost field reachable by BA/FS).

## Behaviour notes (no contract change)

- Working branch at login (owner, 2026-11-24): every login starts a clean session. Front Staff pick the branch on the first login of the Africa/Accra day; any later login that day restores the FIRST branch chosen that day (a mid-day switch does not change it) and `/auth/me/` shows `must_pick_branch` false. A new day (local midnight), or a first branch that is no longer active, gives `must_pick_branch` true again. Super Admin always starts with no branch; Branch Admin and Warehouse Admin keep their permanent location.

## Endpoint groups for the change requests (CR1 to CR9)

Planning view, not part of the published contract. **BUILT** = the operation exists in `openapi.yaml` 0.10.0 (0.9.0 plus the B14.22 amendment) (verified by the audit by reading the contract and code). **PLANNED** = not in 0.9.0; the path is a proposal until it is published in contract 0.10.0 (`tasks.md` B14.2) or 1.0.0 (B15.10), and carries the `tasks.md` task ID. Roles: SA Super Admin, WA Warehouse Admin, BA Branch Admin, FS Front Staff. Every operation needs `x-permission` and a server-side 403 with a test for every role (B13.15). Out-of-scope record ids answer 404, not 403. All writes need an `Idempotency-Key`. The final permission rows are in `docs/design/PERMISSION_TABLE.md` (CR2 matrix, revision awaiting owner approval).

**Price visibility rule (CR8): the public API returns the maximum (list) price only and never the minimum, and never cost. Owner decision 2026-12-04: Front Staff NEVER see a minimum anywhere (items, stock, sales, receipts, errors); the Branch Admin sees the effective range including the minimum of the own branch on the item endpoints only; another branch is shown as its maximum only; the public never. A sale refused for its price says only that the price is outside the allowed range.**

### Categories and attributes (CR1)

| Operation | Status | Permission and scope |
|---|---|---|
| `GET/POST /categories/`, `POST /categories/reorder/`, `GET/PATCH /categories/{id}/` (deactivate and reactivate via `is_active`, no DELETE) | BUILT (0.9.0) | Read: any logged-in user. Write: SA, WA (`items.manage`); BA, FS 403 |
| `GET/POST /categories/{id}/attributes/`, `POST .../attributes/reorder/`, `PATCH .../attributes/{attribute_id}/` | BUILT (0.9.0) | Same. Data type fixed after create |
| Attribute fields `unit`, `help_text`, `is_searchable`, `show_in_list`, type `date`, generated key | BUILT (B12.3; additive, awaiting owner confirmation before the frontend sync, `tasks.md` OQ-47) | Same as above |
| Option removal in use returns 409 with a count | PLANNED (B13.5) | SA, WA |
| Empty-state hint: `catalog` {has_active_category, can_create_categories} in `GET /auth/me/` and the login answer | BUILT (B12.5, additive, OQ-47) | Any logged-in user |
| `GET /item-categories/` (deprecated), `GET /item-field-definitions/` (now derived from attributes, B11.3), `Brand` endpoints, `Item.key_specs` | `/item-field-definitions/`, `/item-categories/` and `key_specs` REMOVED (B13.4, verified again B16.2); Brand endpoints remain | Removal at a sprint boundary (B11.3, B13.4, B14.3) |

### Items and the catalogue (CR1)

| Operation | Status | Permission and scope |
|---|---|---|
| `GET /items/`, `GET /items/{id}/` | BUILT | Any logged-in user. Filters today: `q` (name, SKU, brand), status, category, brand. Item shows `dynamic_attributes` and `selling_price` |
| `POST /items/`, `PATCH /items/{id}/`, `POST /items/{id}/status/`, `PUT /items/{id}/image/` | BUILT | SA, WA. Create needs name, category and (today) brand. Activation checks required attributes |
| Item search and filter by category and searchable attributes (`attr[key]`, ranges, multi-select), response includes `show_in_list` columns | PLANNED (B13.13) | Any logged-in user |
| Multiple pictures with order | PLANNED (B15.9, P2) | SA, WA write; all read |
| `GET /costed-items/`, `GET /costed-items/{id}/` (cost) | BUILT | SA, WA only |
| `POST /item-imports/` CSV with dry run | BUILT (legacy columns, single price) | SA, WA. Generic version PLANNED (B14.10) |
| `GET /items/{id}/branch-availability/` | BUILT (quantities only) | All roles; SA and WA also list other warehouses. PLANNED: add the other branch's maximum price (B14.7) |

### Price ranges, branch overrides and price change requests (CR6, CR8)

| Operation | Status | Permission and scope |
|---|---|---|
| Base min and max per item (`min_price`, `max_price` on `POST /items/` and `PATCH /items/{id}/`); `selling_price` is a read-only alias of the maximum (sending it is 400) | BUILT (B12.8; contract text added, version still 0.9.0) | Set: SA, WA by role (M2). The minimum is returned in the SA and WA variants only (B13.6 completes the role-aware responses) |
| Branch overrides: create, change, remove, bulk branch select, reason required | Model, service and audit BUILT (B12.9, `inventory/pricing.py`). HTTP endpoints PLANNED (Day 13) | SA, WA. BA, FS 403 |
| Effective price (override else base) in items, stock views, sales, receipts, reports, public API | One function BUILT (`inventory.pricing.effective_ranges`); the sale already prices at the selling branch's effective maximum. Other readers PLANNED (B13.6, B13.7, B14.7, B14.17) | Role-aware: SA, WA full range; BA, FS own selling branch only; other branches maximum only |
| Price audit events (who, item, branch, old and new, reason) | PLANNED (B14.6) | Visible per audit scope |
| Price change requests: submit, withdraw (BA own branch, one pending per item and branch), list, approve, reject with reason | PLANNED (B15.7, P2) | Submit: BA own branch. Approve or reject: SA, WA. View: SA, WA all; BA own. FS 403 |
| Effective-dated prices | PLANNED (B15.8, P2) | SA, WA |

### Warehouse (CR7), assignments and receipts, transfers (CR3)

| Operation | Status | Permission and scope |
|---|---|---|
| `GET/POST /goods-receipts/`, `GET /goods-receipts/{id}/` (intake, with supplier and unit cost) | BUILT | Write: SA, WA (WA own warehouse, else 403 `wrong_branch`). Read: SA, WA, `central_warehouse`. Intake as "unassigned stock" without supplier and cost inputs is PLANNED (F14.8) |
| `GET /stock/`, `GET /stock/movements/`, `GET /costed-stock/` | BUILT | Scoped to location; costed variant SA, WA only. FS reads own branch (kept by CR2) |
| Warehouse summary per item (total, unassigned, in transit, assigned; attribute filters; low and zero flags) | PLANNED (B13.14) | SA, WA; BA own-branch assignments only; FS 403 |
| Adjustments: damage, loss, found, count correction, reason required, append-only | PLANNED (B13.11) | SA, WA; BA, FS 403 |
| Assign stock to one or more branches in one atomic action | PLANNED (B13.10). BUILT today: `POST /dispatches/` with one destination per request | SA, WA (WA own warehouse) |
| Assignments list with status and who decided | PLANNED (B14.8). BUILT today: `GET /dispatches/`, `GET /dispatches/{id}/`, `GET /dispatches/waiting/` | SA, WA; BA own branch; FS 403 is PLANNED (B13.2), today FS can read its own branch |
| `POST /dispatches/{id}/receive/` approve all, approve partial (note), reject (reason) | BUILT. Automatic return on rejection PLANNED (B13.1); today the rejected quantity stays reserved as a shortfall | SA; BA of the destination branch only (else 404). WA 403. FS holds it only through the `receive_stock` grant, which B13.2 removes |
| `GET /shortfalls/`, `POST /shortfalls/{id}/resolve/` | BUILT (manual resolution of short quantities, kept by D13) | SA, WA, BA within their locations; FS 403 |
| Branch-to-branch and warehouse-to-warehouse transfer (create, receive, reject returns to sender) | PLANNED (B13.12) | Create: SA; BA for own-branch stock only. WA, FS 403. Receive: SA, receiving BA |
| Reconcile report for branch stock with no warehouse source | PLANNED (B14.9) | SA, WA |

### Sales, customers, receipts (CR5, CR8)

| Operation | Status | Permission and scope |
|---|---|---|
| `GET/POST /sales/`, `GET /sales/{id}/` | BUILT (0.10.0: required `customer`, per-line `unit_price`, `max_price`, `discount`) | Sell: SA, BA own branch, FS own selected branch; WA 403 |
| Sale line `unit_price` entered by the seller, default maximum, rejected outside the branch's effective [min, max], no role exempt | BUILT (B13.7, 0.10.0); the error never states a bound | SA, BA, FS |
| `GET /receipts/{number}/pdf/` receipt or credit note PDF, audit event per download | BUILT (B14.13, 0.11.0) | SA any branch, BA and FS own branch (404 elsewhere); WA, central 403 |
| `GET /reports/sales/` (JSON, PDF, CSV, XLSX) | BUILT (B14.15, 0.11.0) | SA all branches, BA own branch; WA, FS, central 403 |
| `GET /reports/stock/` (JSON, PDF, CSV, XLSX) | BUILT (B14.16, 0.11.0) | SA, WA (own warehouse and branches), central (warehouses), BA own branch; FS 403 |
| Line snapshots max, min, actual, discount | BUILT (B13.8); the minimum is in no sale response, only in the SA-only `/costed-sales/` | Minimum never in BA, FS or WA responses |
| Customer name, contact (required), email (optional) on every sale; validation; audit of changes | BUILT (B13.9, B13.16, 0.10.0) | Visible to roles that can view the sale |
| `GET /customers/`, `GET/PATCH /customers/{id}/`, `GET /customers/{id}/sales/` (search by name or phone; history with summary, cancelled sales flagged) | BUILT (B14.18, B14.19, 0.10.0; x-permission `customers.view`, `customers.edit`) | View: SA, WA all; BA own branch; FS own working branch; out of scope 404; central_warehouse 403. Edit (name, email): SA, WA. CSV export PLANNED (P2) |
| Repeat-customer lookup by phone | PLANNED (B15.6, P2) | Branch-scoped |
| Receipt number (sequential, immutable), frozen snapshot | PLANNED (B14.11) | Same visibility as the sale |
| Receipt PDF download | PLANNED (B14.13) | SA all; BA, FS own branch. Audited |
| Share by email and by secure link; revoke | PLANNED (B15.2) | SA all; BA, FS own branch. Audited |
| Public receipt page (token in the URL, expiring, revocable) | PLANNED (B15.2) | Unauthenticated, throttled, never shows the minimum or a discount against the range |
| `POST /sales/{id}/cancel/` (reason, reversal) | BUILT without a credit note. Void with a numbered credit note PLANNED (B14.14) | SA; BA own branch. FS, WA 403 |
| `GET /costed-sales/`, `GET /costed-sales/{id}/` | BUILT | SA only |

### Reports (CR5c)

| Operation | Status | Permission and scope |
|---|---|---|
| Sales report on demand (period, items, totals, staff, category, discount totals), PDF, CSV, XLSX | PLANNED (B14.15) | SA all branches with filters; BA own branch; WA, FS 403 |
| Stock report on demand (levels, low and zero, transfers and assignments in and out, warehouse stock and movements) | PLANNED (B14.16) | SA, WA all branches and warehouse; BA own branch; FS 403 |
| Scheduled daily, weekly, monthly reports, history list and download; generation failures alert | PLANNED (B15.3) | Same scope per report type; files immutable, downloads audited |

### Audit logs (CR4)

| Operation | Status | Permission and scope |
|---|---|---|
| `GET /activity-log/`, `GET /activity-log/export/` (CSV, 5000 rows) | BUILT (B14.1): scoped by the acting user in the query; `role` filter added | SA all with filters for role or job type, date range, branch, action type, user; WA events by warehouse users (incl. item, category and price events); BA events by users of the own branch; FS and `central_warehouse` 403 on every audit endpoint. Read-only for everyone |
| `GET /dashboard/` field `recent_activity` | BUILT | Follows the audit scope (B14.12); FS has no dashboard |
| New audit events (price, adjustment, assignment, receipt, rejection, receipt download and share, report, price request, customer change) | PLANNED (B14.5, B14.6, B15.4) | No customer contact details or cost in before and after values |

### Notifications (single system)

| Operation | Status | Permission and scope |
|---|---|---|
| `GET /notifications/`, `POST /notifications/{id}/read/`, `POST /notifications/read-all/` | BUILT (B12.10; contract text added, version still 0.9.0) | Each user sees only their own rows (a role address is resolved to its holders when sent); `notify()` is idempotent per recipient and dedupe key. Optional email and the producers (assignments, rejections, price requests, report failures) PLANNED |

### Public catalogue API (CR1, CR6, CR8)

| Operation | Status | Permission and scope |
|---|---|---|
| Search and filter active, website-visible items by category and searchable attributes, availability, branch maximum price | PLANNED (B14.17) | Unauthenticated, throttled. **Returns the maximum (list) price only, never the minimum, never cost, customers or sales.** Today no public data endpoint exists |
| API keys, rate limits, product detail, caching | PLANNED (Sprint 10) | Hashed keys |

### Other built groups (unchanged by the change requests)

`/auth/csrf/`, `/auth/login/`, `/auth/logout/`, `/auth/me/`, `/auth/password/`, `/working-branch/`, the `/users/` family, the `/branches/` family, `/dashboard/`, `/health/` (BUILT). `/auth/me/` carries the menu and permissions per role; `central_warehouse` is the extra read-only role flagged in D10.

## Changelog

### 1.20.0 (BST6.1, CR19; additive)

- Items: `best_seller`, `new_arrival`, `featured_order`, `best_seller_order`, `new_arrival_order` and `slug` on `OnlineItem` (read) and `OnlineItemUpdate` (write, Super Admin and Website Admin). The public item list and detail carry `slug`, `best_seller` and `new_arrival`; the list takes `best_seller=true` and `new_arrival=true` next to `featured=true` and shows a shelf in the admin's order (lowest first, ties by name). Price, cost, stock, `sku` and `name` sent to `PATCH /online-items/{id}/` are refused with 400 naming the field.
- Slug: made once from the display name (brand and name) when an item is first published (numbered `-2`, `-3` on a clash), kept when the name changes, editable by an admin (409 `conflict` when taken, now or as an old slug of any item; 400 when malformed). New `GET /public/items/by-slug/{slug}/`; `GET /public/items/{id}/` answers 301 to it for any item that has a slug, and an old slug answers 301 to the current one. Existing online items got slugs in `shop.0005`.
- Content (`/cms/blocks/`, `/public/content/`): new block kinds `category_tile`, `menu`, `footer`, `social`, `trust`; new fields `badge`, `title_accent`, `title_end`, `accent_text`, `icon`, `group`, `category_id` on the admin and public block. `PublicContent` gains `category_tiles`, `menu`, `footer`, `social`, `trust`. A tile is listed only while its category holds a published item. Social links must be https.
- Branches: `PublicBranch` gains `address`, `phone`, `map_url`, `opening_hours`, `pickup_enabled`; `BranchStoreSettings` and its update take `address`, `phone`, `map_url` (https). Empty until an admin enters them.
- Migrations `shop.0004` (columns and constraints) and `shop.0005` (slug backfill), local only until the owner approves the release. No existing field or path changed or removed.

### 1.19.1 (FIX-1; wording only)

- `POST /shop/auth/request-code/`: a phone over its per-minute or per-hour limit gets the same 202 and body as any other phone and no SMS is sent, so the answer cannot show recent activity. The 429 `slow_down` and `too_many_codes` answers are gone from this path; the per-address 429 stays. No schema change.

### 1.19.0 (BST2.2, CR17; additive)

- New `POST /shop/guest-carts/`, `GET/PATCH/DELETE /shop/cart/`, `PUT/DELETE /shop/cart/lines/{item_id}/` and `POST /shop/cart/merge/`. A signed-in customer has one server-side cart; a visitor gets a guest cart named by a secret token (only its hash is stored) sent as `X-Guest-Cart`. The cart stores item and quantity only, and every answer re-validates against the live catalogue with the public API's rules: a published item only; the unit price is the MAXIMUM of the effective range at the pickup branch (before a branch is chosen, the base maximum), never the minimum or cost; availability is the three-state value, never a quantity. A line carries `issues` (`unavailable`, `out_of_stock`, `quantity_unavailable`) and is left out of `subtotal`; the cart carries `cart_empty` and `pickup_branch_required` and `can_checkout`. Nothing is reserved; the order step (BST3.1) re-validates and reserves.
- Limits (build defaults, OQ-BST2-3): quantity 1 to 10 per item (400 on `quantity`), at most 20 different items (409 `cart_full`), a pickup branch must be an active branch (400 on `pickup_branch_id`). A guest cart is deleted after 30 days without a change.
- Merge: `POST /shop/auth/verify-code/` takes an optional `guest_cart_token` and returns the merged `cart`; `POST /shop/cart/merge/` does the same for a signed-in customer. Quantities add up to the per-item limit, the customer's pickup branch wins, the guest cart is deleted; an unknown, used or empty token changes nothing and says nothing, so merging twice never doubles anything.
- Tables `shop_accounts.ShopCart` and `ShopCartLine` are part of `shop_accounts.0001` (local only until the owner approves). Console command `purge_unverified_shop_accounts` also deletes stale guest carts. CORS allows the `X-Guest-Cart` header. No existing path or field changed.

### 1.18.0 (BST2.1, CR17; additive)

- New `POST /shop/auth/request-code/`, `POST /shop/auth/verify-code/`, `POST /shop/auth/logout/`, `GET/PATCH /shop/me/`, `POST /shop/me/delete/`, `GET /shop/me/export/` and `GET/POST /shop/me/addresses/`, `PATCH/DELETE /shop/me/addresses/{id}/`. Store customers sign in with a phone number and a 6 digit SMS code (decision 14): no password. They are a separate system from staff users: a new security scheme `shopCustomerAuth` (`Authorization: Customer <token>`), their own throttles, and a customer token opens no staff endpoint nor a staff session any customer endpoint.
- Enumeration-safe: requesting a code answers the same 202 for a new, known or verified number; every refusal to verify (unknown number, wrong, expired or used code, locked account) is the same 400 `invalid_code`. A code lives 10 minutes, allows 5 guesses and works once; 5 wrong codes in a row lock the account for 15 minutes (the right code is refused during it, with the same answer). A phone gets one code a minute and 5 an hour; past either limit the answer is the same 202 and nothing is sent (FIX-1, 1.19.1); sign-in calls are limited per address (429). SMS goes through an adapter (`SHOP_SMS_BACKEND`): `fake` (default; nothing leaves the machine) or `hubtel` (not wired: needs the owner's keys; selecting it answers 503 `sms_unavailable`).
- A good code verifies the phone, links the in-store customer with the same number and returns a 30 day session token (shown once; only its hash is stored). Unverified accounts are deleted after 30 days (`manage.py purge_unverified_shop_accounts`, to be scheduled daily). Deletion on request (`{"confirm": "DELETE"}`) removes the name, email, addresses, cart and sessions and frees the number; export returns everything held. Audit rows name the customer by reference (SHC-000001), never by personal value.
- New app `shop_accounts` (`shop_accounts.0001`: customers, codes, sessions, addresses, carts; additive, local only until the owner approves). No existing path or field changed.

### 1.17.0 (BSV1.5, CR16; additive)

- New `GET/POST /service-jobs/{id}/payments/`, `POST .../payments/{payment_id}/reverse/`, `GET .../payments/{payment_id}/receipt/` (PDF) and `GET /service-jobs/{id}/intake-receipt/` (PDF). The customer payment ledger is append-only: an entry is a deposit, part payment, final payment or refund; a mistake is a new reversing entry with a reason (never an edit). Every entry has a gap-free receipt number SR-0001, a frozen snapshot and a timeline and audit row written in the same transaction. Every POST needs an `Idempotency-Key`; a retry returns the first entry (the ledger row also carries the operation id), so nothing is charged twice.
- Rules: a deposit needs an issued, approved or declined quote and may not take the total paid above its total; part and final payments need an approved quote and may not pass the charge; a final payment must equal the balance; overpayment is 409 `overpayment` (blocked, never warned); no quote is 409 `no_quote`; a collected, cancelled or abandoned job takes no new money (409 `job_closed`). A refund needs a reason, never exceeds the money paid, is refused for Front Staff and, for a Branch Admin, once work has started (status in progress or later, a part issued, or a vendor handoff): 403 `refund_needs_admin`. A reversal follows the same role rule, works once (409 `already_reversed`), never on a reversal (409 `already_a_reversal`) and never below nothing paid (409 `reversal_exceeds_paid`). The balance of a job can therefore never go negative through a payment.
- The receipt PDF is drawn from the frozen snapshot only; the intake receipt shows the device, accessories, condition, fault, a flag (never the password) and the draft abandoned-device terms. Downloads write a `service_receipt_downloaded` audit event. New timeline kind `payment` (`services.0006`, which also adds `ServicePayment.snapshot`, additive, default empty). All of it answers 404 while `SERVICES_ENABLED` is off. No existing path or field changed.

### 1.16.0 (BSV1.6 follow-up, CR16; additive)

- A job part gains `cost_known` (boolean, present with `unit_cost` and `line_cost` for Super Admin, Warehouse Admin and Branch Admin; absent for Front Staff). It is false when the item had no cost row at issue, so the 0.00 shown is a placeholder, not a real cost. Parts issued before this change read true. `services.0005` adds the column (default true).
- Behaviour, no shape change: writing off a part on a collected job is 409 `job_closed` (like a return) and writes no timeline or audit row; editing a draft quote writes a `service_quote_edited` audit row naming the changed fields only. No path changed.

### 1.15.0 (BSV1.7, CR16; additive)

- The job detail (`GET /service-jobs/{id}/`, and the job returned by every job action) gains an optional `cost` block: `parts_cost` (what stayed on the job at the snapshot cost), `vendor_fee` (agreed fees, waived ones excluded), `total_cost` and `margin` (charge minus total cost; labour has no cost), plus `other_costs` (job cost lines) for Super Admin and Warehouse Admin only. A Branch Admin gets the block for own-branch jobs (the only ones they reach) without `other_costs`; Front Staff and every other role get no `cost` key. The job list never carries cost. Together with `unit_cost` and `line_cost` on a job part (1.14.0) these are the only cost fields in the services contract; the contract security test names them as an allow-list and `tests/test_bsv1_7_services_permissions.py` leak-tests every services endpoint for every role.
- New `GET /service-jobs/{id}/events/`: the job's audit trail (its events, its quotes' events and the stock postings of its parts), metadata only, newest first. It needs `services.view` and `activity.view`, so Front Staff, Central Warehouse and Website Admin get 403; a job outside the caller's branch is 404.
- No new table. No existing path or field changed.

### 1.14.0 (BSV1.6, CR16; additive)

- New `GET/POST /service-jobs/{id}/parts/`, `POST /service-jobs/{id}/parts/{part_id}/return/` and `.../write-off/`. A part is issued from the job's own branch through the stock service (one ledger row, one stock audit row and one `service_part_issued` row in the same transaction); short stock is 409 `insufficient_stock` and stock never goes negative. Open work only (diagnosing, quoted, approved, in progress, at a vendor): 409 `parts_not_allowed` otherwise.
- A return puts the quantity back at the same branch, linked to the issue row, in as many steps as needed, never above what is still on the job (409 `return_exceeds_issue`); a collected job is read-only (409 `job_closed`). Admin roles (Super Admin, Warehouse Admin, Branch Admin) can write off the rest with a reason; nothing moves in stock and the part stops blocking a cancel.
- Cost: `unit_cost` (average cost snapshot at issue, 2 dp shown) and `line_cost` (cost of what stayed on the job) appear for Super Admin, Warehouse Admin and Branch Admin only; for Front Staff the keys are absent.
- The stock movement enums gain the reasons `service_job_issue`, `service_job_return` and the source type `service_job` (`stock_ledger.0005`, a widened CHECK, no data change); `services.0004` adds the returns table. All of it answers 404 while `SERVICES_ENABLED` is off. No existing path or field changed.

### 1.13.0 (BSV1.4, CR16; additive)

- New `GET/POST /service-jobs/{id}/quotes/`, `GET/PATCH /service-jobs/{id}/quotes/{revision}/` and `POST .../issue/`, `.../approve/`, `.../decline/`. A job has one or more revisions numbered SQ-<job>-<n>; a revision is a draft until issued, then frozen (409 `quote_frozen`). Only one draft at a time (409 `draft_exists`); a new revision needs a reason and copies the latest lines. Quotes are written while the job is diagnosing or quoted (409 `quote_not_allowed`).
- Lines carry customer prices only (labour, part, vendor fee pass-through, other); a negative price only on a discount line with a reason. Totals are exact decimals; tax applies to taxable lines when switched on in Services settings, rounded half up. A zero total needs `no_charge` with a reason and every line at 0.00. Issuing supersedes earlier issued or approved revisions and fills the validity date from the quote validity days setting (Africa/Accra); an issued revision past its date shows `expired: true` and cannot be approved (409 `quote_expired`).
- Approval is recorded by staff on the customer's behalf (name, method, note, who recorded it, when) on the current issued revision of a quoted job. `walk_in_verbal` needs a note and a total at or under the verbal approval threshold (0 = off): 409 `verbal_not_allowed`. The audit rows never carry the customer's name.
- The job's quote guards now read these rows: an approval recorded before the job last went back to `quoted` no longer lets it be approved again, so a price change needs a new revision and a new approval. The job timeline gains kinds `quote` and `part`.
- Table change `services.0003` (a CHECK on the timeline kind values only; no data). All of it answers 404 while `SERVICES_ENABLED` is off. No existing path or field changed.

### 1.12.0 (BST1.3, CR17; additive)

- New `GET/PATCH /store-settings/` (global: unpaid-order hold minutes, cash-on-pickup rules, contact phone, email and address) and `GET /store-settings/branches/`, `GET/PATCH /store-settings/branches/{location_id}/` (per branch: pickup on or off and opening hours, one entry per open day, 0 Monday to 6 Sunday, `HH:MM` Africa/Accra). All `shop.settings.manage` (Super Admin and Website Admin); every other role 403.
- Every change is audited with old and new values (`store_setting_changed`, `branch_store_setting_changed`); a change that changes nothing writes no audit row. A read never writes. Pickup can be switched on only while the branch has hours (400), and hours cannot be emptied while pickup is on. Warehouses and inactive branches are 404.
- New tables `shop.0003` (`StoreSettings`, `BranchStoreSettings`), additive, local only until the owner approves the release. Nothing public changed: the storefront does not read these settings yet (see OQ-BST1-3).

### 1.11.0 (BST5.1, CR17; additive)

- New staff routes under `/cms/blocks/` (list, create, read, edit, publish or schedule, unpublish, image upload, alt text, remove image, rollback, preview link, revisions), all `shop.content.manage` (Super Admin and Website Admin). Six kinds of block: banner, slide, promo, announcement, collection, page. Alt text is required whenever there is a picture; uploads are checked by content (JPEG, PNG, WebP, 5 MB). Every content change makes a revision and an audit row; edits carry the block's `version` (409 `version_conflict`). No delete: unpublish.
- New public routes `GET /public/content/` (everything live now: published and inside its schedule window), `GET /public/pages/{slug}/` and `GET /public/preview/{token}/` (a draft via its secret 24-hour link, never cached). Collections show only published, priced items with the maximum price. Same optional `X-Api-Key`, limits and ETag caching as the rest of the public API (BST1.2).
- New tables (`shop.0002`, additive, local only until the owner approves the release): content blocks, collection items and append-only revisions. No existing path or field changed.

### 1.10.0 (BSV1.3, CR16; additive)

- New `GET/POST /service-jobs/`, `GET/PATCH /service-jobs/{id}/` and `POST /service-jobs/{id}/transition/`. Jobs are numbered SJ-0001 in order, scoped to the branch (out of scope is 404), with an optimistic `version` on every change (409 `version_conflict`) and a timeline of who did what.
- The transition endpoint is the only way a status moves. Answers in order: 404, 409 `version_conflict`, 409 `invalid_status_transition`, 403, 400, 409 `transition_blocked` (a guard failed). Moves, guards and which role may take each are in docs/SERVICES_MODULE_PLAN.md section 4; Front Staff may take received to diagnosing, diagnosing to quoted, quoted to approved or declined, back to quoted from in_progress or at_vendor, and collect.
- Guards that read quotes, payments, parts and vendor handoffs are in place and tested with fixture rows; the endpoints that write those rows arrive with BSV1.4 (quotes), BSV1.5 (payments), BSV1.6 (parts) and BSV2.1 (vendors), so a job cannot get past `diagnosing` through the API alone until BSV1.4.
- A job never carries cost or margin; `charge`, `paid_total` and `balance` are customer money derived from the ledgers. All of it answers 404 while `SERVICES_ENABLED` is off. No existing path or field changed.

### 1.9.0 (BSV1.2, CR16; additive)

- New `GET/POST /service-customers/` and `GET/PATCH /service-customers/{id}/`: the shared sales customer record (one person, one history) plus address, notes and archive flag. A known phone is 409 `duplicate_phone` naming the existing reference; `use_existing: true` links it to the branch. BA and FS see only customers registered or served at their branch or with a sale there; others are 404. No delete: archive and restore are SA and WA.
- New `GET/POST /service-types/` and `GET/PATCH /service-types/{id}/`: the catalogue (seeded with Repair, Installation, Diagnostics, Data transfer, Upgrade, Cleaning, Other). SA and WA manage; everyone with services reads. No delete.
- All of it answers 404 while `SERVICES_ENABLED` is off. No existing path or field changed.

### 1.8.0 (BST1.2, CR17; additive, owner approved in principle 2026-12-08)

- The publish rule is settled (B14.17): an item is public when it is Active, has a price and is switched on online. The switch is `PATCH /online-items/{id}/` (Super Admin and Website Admin, `shop.catalogue.publish`); the item form still refuses `show_on_website`. New `GET /online-items/`, `GET /online-items/{id}/` (staff view: publish state, SEO title and description, featured, base maximum price; never cost, stock or minimum).
- New public routes `GET /public/categories/`, `GET /public/branches/`, `GET /public/items/{id}/` (detail with `availability` per branch and each branch's maximum price; an unpublished item is the same 404 as a missing one). `PublicItem` (the list row) gains `availability` (`in_stock`, `few`, `out_of_stock`) and `featured`; the list takes `featured=true`. Never a minimum, cost or quantity.
- Hashed API keys: `GET/POST /api-keys/`, `POST /api-keys/{id}/revoke/` (`shop.settings.manage`). The key is shown once; only its SHA-256 hash is stored. Public requests may send `X-Api-Key`: no key keeps the open per-address limit (60/min), a valid key is counted per key (default 600/min, or the key's own `rate_limit`), a wrong or revoked key is 401 `invalid_api_key`.
- Caching: public answers carry `Cache-Control: public, max-age=30, stale-while-revalidate=60` and an `ETag`; `If-None-Match` gets 304. Errors are never cached. The new tables (`shop.0001`, additive, local only until the owner approves the release) are `ItemOnline` and `ApiKey`; no existing table changed.
- A frontend or the storefront syncs deliberately (sync-contract step).

### 1.7.0 (BSV1.1, CR16; additive, ERD and migration approach owner approved 2026-12-08)

- New `GET/PATCH /service-settings/` (tag `services`): the settings row and `enabled`, the feature flag `SERVICES_ENABLED` (environment, default off). While the flag is off every services operation (all added after this one) answers 404 `not_found`; the settings read still answers, so a screen can tell. PATCH is Super Admin only and audited.
- `ActionPermission` gains `services.view`, `services.manage`, `services.assign`, `services.catalog.manage` and `services.settings.manage` (PERMISSION_TABLE section D). Super Admin holds all; Warehouse Admin all but settings; Branch Admin view, manage and assign (own branch); Front Staff view and manage (working branch); central_warehouse and Website Admin none.
- New schemas `ServiceSettings`, `ServiceSettingsUpdate`, `ServiceJobStatus`, `ServiceProviderType`, `ServicePriority`, `ServiceQuoteState`, `ServicePaymentKind`. No existing path or field changed.
- New tables are in the services app (migration `services.0001`, additive, local only until the owner approves the release): jobs, quotes and lines, parts, vendors and handoffs, costs, customer and vendor payments, invoices, timeline, counters, settings.

### 1.6.0 (B18.1, CR18; additive, flagged: the item form now needs two values; owner approved 2026-12-08)

- Name and Brand are built-in, locked, required attributes of EVERY category. `Attribute` gains the required `is_locked` and `locked_role` (`name`, `brand` or null). Every new category carries them first (keys `name` and `brand`, text, required, active); the data migration `inventory.0024` adds them to existing categories (local only until the owner approves the release). A locked attribute refuses a change that weakens it (400 on `name`, `required`, `is_active` or `options`; `internal_key` and `data_type` were already fixed); a user attribute named Name or Brand, or keyed `name` or `brand`, is 409.
- The item name is the typed Name: `POST /items/` needs `dynamic_attributes.name` and `dynamic_attributes.brand` (blank is 400 on `dynamic_attributes.name` or `.brand`); a PATCH that sends `dynamic_attributes` must carry both. `Item.name` is `dynamic_attributes.name`; `Item` gains `brand` (nullable) and `display_name` (Brand + Name, "Dell Latitude 5420", brand not repeated). The system-made name (B13.21) is gone; a top-level `name` is still refused, with a new hint. Existing items keep their names (backfilled into `dynamic_attributes.name`); items with no brand stay without one.
- CSV: `name` and `brand` columns return (B14.10 dropped them): both are needed for a new item, in the review (`to_fix` per field, also when the column is missing) and in the strict import; a stock row for an existing SKU needs neither. They are no longer listed in `ignored_columns`.
- A frontend syncs deliberately (F18.2): item and category screens, CSV review tables and fix cards show Name and Brand.

### 1.5.0 (B17.6, CR15; additive, owner approved 2026-12-08)

- New `/locations/` family (`GET/POST /locations/`, `GET/PATCH /locations/{id}/`, `POST .../deactivate/`, `POST .../activate/`; operation ids `locations*`, tag `locations`): the same operations, permissions and answers as the `/branches/` family, which stays. A warehouse is no longer called a branch in the new names.
- `Branch` (every location row, also a dispatch's `origin` and `destination` and `working_branch`) gains the required `location_type` (same value as `branch_type` and `kind`). Create and edit bodies accept `location_type` as an alias of `branch_type` (both given must agree, else 400 on `location_type`; the create type stays required). The list takes the filter `location_type` beside `kind` and `branch_type`.
- `ActivityEvent` gains `location_id` and `location_name` (same values as `branch_id` and `branch_name`); the activity log and its export take `location_id` as an alias of `branch_id`. `BranchAvailability` gains `location_id` and `location_name`.
- `/auth/me/` menu: the Super Admin entry with key `branches` now reads "Branches and warehouses" (key and path `/branches` unchanged).
- Not renamed (branch-only rows, where `branch_*` is correct): price overrides, promotions and price requests, branch adjustments, the warehouse summary assignments, the branch reconciliation, sales and reports. Old names are removed only at a sprint boundary after the frontend moves (F17.5).

### 1.4.0 (CR10 follow-up, B17.2; additive)

- `ItemImportReview` (and so `ItemImportConfirmReport`) gains the required array `ignored_columns` (strings; always `[]` on a confirm). `POST /item-imports/review/` no longer answers 400 for unknown or missing columns: unknown columns are dropped from the cells and listed (a legacy `brand`, `name`, `selling_price` column carries its hint in brackets); a missing `category`, `opening_quantity` or `unit_cost` column puts an empty cell and a per-field message on every affected row in `to_fix`. Still 400: encoding, size, no rows, repeated columns, no header. `POST /item-imports/` is unchanged and stays strict. `POST /item-imports/confirm/` accepts the `_extra` marker the review may return in a row's cells (it is dropped). A strict client must accept the new field.

### 1.3.0 (BST1.1, CR17, Sprint 4; additive, flagged to the owner)

- `RoleCode` gains `website_admin` (also in the two `role` filter enums of the activity log).
- `ActionPermission` gains seven actions at the end: `shop.content.manage`, `shop.catalogue.publish`, `shop.orders.view`, `shop.orders.manage`, `shop.orders.fulfil`, `shop.reports.view`, `shop.settings.manage`. Super Admin holds all; Website Admin all but `shop.orders.fulfil`; Branch Admin and Front Staff only `shop.orders.fulfil` (own branch).
- No path, field or status changed. `GET /users/assignment-rules/` lists the new role (no permission, no location). A Website Admin gets 403 on every inventory operation. Frontends sync deliberately and regenerate the typed client.

### 1.2.0 (Sprint 4 Day 17, CR10 to CR14; additive, flagged to the owner)

Flagged: these change what a client may send or see, so the frontend must sync deliberately (F17.1, F17.2, F17.4) and the owner approves the publication.
- CR11 (B17.3): `CategoryWrite` no longer takes `internal_key`. Create takes `name` and an optional `attributes` array (each as `AttributeWrite`, all or nothing); the key is derived from the name (`gaming-laptop`, `-2` on a clash), fixed, and still returned read-only. A key sent by an old client is ignored (it was required before: this is the one request that used to fail with 400 when it was missing and now succeeds). PATCH takes `name` and `is_active`. The 409 text no longer mentions the key.
- CR13 (B17.4): `LoginId` pattern widens to `^(SA|WA|BA|USR)-\d{4,}$`. New Warehouse and Branch Admins get WA- and BA- IDs; existing ones were renamed by migration `accounts.0007` (backup first, deploy with the release). A strict client that validates the old pattern must accept the new one. The old USR- ID of a renamed user no longer signs in and is never issued again.
- CR14 (B17.5): new `GET /users/assignment-rules/` (`usersAssignmentRules`, SA): per role, the permissions it may hold and the kind of permanent location (`RoleAssignmentRule`). `PUT /users/{id}/permissions/` answers 400 for a permission the roles do not offer (before, only `receive_stock` was refused); `manage_prices` is now refused for Branch Admin, Front Staff and Central Warehouse. Changing a user's roles revokes grants the new roles do not offer.
- CR10 (B17.2): new `POST /item-imports/review/` (`itemImportsReview`) and `POST /item-imports/confirm/` (`itemImportsConfirm`) with schemas `ItemImportReviewRequest`, `ItemImportReview`, `ItemImportConfirmRequest`, `ItemImportConfirmReport`, `ImportReviewRow`, `ImportFixRow`, `ImportDuplicateRow`, `ImportCells`. `POST /item-imports/` is unchanged.

### 1.1.0 (B16.1, Sprint 4 Day 16; additive only)

New operations: `GET/POST /branch-adjustments/`, `GET /branch-adjustments/{id}/`, `POST /branch-adjustments/{id}/decision/` (`branchAdjustmentsList`, `Create`, `Read`, `Decide`): a branch stock adjustment or reversal is filed, then approved or rejected; approval posts it through the stock service. New schemas `BranchAdjustmentCreate`, `BranchAdjustmentDecisionInput`, `BranchAdjustmentRequest`. `ActionPermission` gains `adjustments.request` (M27) and `adjustments.approve` (M28), appended at the end. Responses only: `StockAdjustment.reason_type` gains `reversal`, `StockAdjustment` gains `reverses_id` (nullable, required in responses), `MovementType` gains `adjustment_reversal`. `POST /stock-adjustments/` is unchanged (it still refuses `reversal`). B16.2/B16.3: no contract entry changes (`/item-field-definitions/` was already gone from the contract in B13.4; `/admin/` was never in it). The frontend syncs its own copy deliberately (F18.1). Notes for that sync: strict clients must accept the new enum values (`reversal`, `adjustment_reversal`) and the required nullable `reverses_id`; on `POST /branch-adjustments/`, `branch_id` is read only for Super Admin and ignored for other roles; a reversal id outside the caller's branch answers the same 400 as a missing id.

### 1.0.0 (B15.10, Sprint 3 Day 15; additive; the Sprint 3 publication)

New operations: `GET/POST /receipts/{number}/shares/`, `POST /receipts/{number}/shares/{id}/revoke/` (B15.2, `receipts.download`); `GET /public/receipts/{token}/` and `.../pdf/` (public, throttled, no phone or e-mail, noindex and no-store headers); `GET /report-history/`, `GET /report-history/{id}/download/` (B15.3, `reports.sales`); `GET/POST /price-requests/`, `POST /price-requests/{id}/withdraw|approve|reject/` (B15.7, `price_requests.*`); `GET/POST /items/{id}/price-windows/`, `DELETE /items/{id}/price-windows/{window_id}/` (B15.8); `GET/POST /items/{id}/images/`, `PUT /items/{id}/images/order/`, `PATCH /items/{id}/images/{image_id}/` (B15.9). New schemas: ReceiptShare, ReceiptShareCreate, ReceiptShareCreated, PublicReceipt, GeneratedReport, PriceRequest*, PriceWindow*, ItemImage.

Changed (additive): `Sale.staff_name` (required) and `staff_name` in the receipt snapshot (receipts frozen before 2026-12-05 have none; the PDF looks the name up from the login ID); `PublicItem.image_urls`; the receipt PDF is redesigned (A4, logo, Served by name and login, page numbers).

Not changed on purpose: the read-only `selling_price` alias on items stays until the frontend has moved off it (a breaking removal is a separate, owner-scheduled step). Version 1.0.0 is the publication; the frontend syncs its own copy (F15.1 and the sync-contract step) and regenerates its typed client.

### 0.11.0 (Sprint 3 Day 14; additive: three new operations, no existing operation changed)
- `GET /receipts/{number}/pdf/` (`receiptsPdf`, B14.13): the receipt or credit note as a PDF drawn from the frozen snapshot, `application/pdf` attachment, `Cache-Control: no-store`. `x-permission` action `receipts.download`: SA any branch, BA and FS own branch (another branch 404), WA and central 403. One `receipt_downloaded` audit event per download, no customer details in it.
- New tag `reports`: `GET /reports/sales/` (`reportsSales`, B14.15; SA all branches with optional `branch`, BA own branch, WA/FS/central 403) and `GET /reports/stock/` (`reportsStock`, B14.16; SA, WA, central, BA own branch, FS 403). JSON by default (schema `ReportDocument`: `summary` and named `sections`), or a PDF, CSV or XLSX attachment with `export`. `date_from` and `date_to` (Africa/Accra days, inclusive, at most 366 days) are required. New schema `ReportDocument`, parameter `ReportExport`, response `ReportDocument`. Every generation writes a `report_generated` audit event (filters, format, row counts, SHA-256 of the file). No cost, no minimum price in any output. The stored history of generated files comes with B15.3.
- Behaviour notes: the file endpoints ignore the `Accept` header (they answer in the format of the URL or `export`); CSV and XLSX text cells that could run as formulas are neutralised.

### 0.10.0 (B14.22, Sprint 3 amendment; additive plus description changes)
- New tag `customers`: `GET /customers/` (search), `GET/PATCH /customers/{id}/`, `GET /customers/{id}/sales/` with schemas `Customer`, `CustomerUpdate`, `CustomerSalesHistory`. `x-permission` `customers.view` (SA, WA, BA own branch, FS own working branch; central_warehouse 403) and `customers.edit` (SA, WA). Out-of-scope customers are 404.
- Sales: `customer` (name, phone) is required on `POST /sales/` and shown on `Sale`; each line may send `unit_price` and the answer carries `max_price` and `discount`; `/costed-sales/` adds the sold minimum (Super Admin only). A price outside the branch's effective range is 400 on `lines[i].unit_price` with a message that states no bound.
- Items: `needs_minimum` (B13.17); `min_price` is returned to SA and WA (base range) and to the Branch Admin (own-branch effective range) only. Front Staff and central_warehouse never receive it.
- Price overrides, assignments, transfers, shortfalls and stock adjustments were already in the contract before this amendment.

### 0.9.0 (2026-11-30, owner-approved; CR1 generic categories and attributes, B11.1 to B11.3)
- Categories are data, not code. New tag `categories` with `GET/POST /categories/`, `POST /categories/reorder/`, `GET/PATCH /categories/{id}/`, and attributes at `GET/POST /categories/{id}/attributes/`, `POST .../attributes/reorder/`, `PATCH .../attributes/{attribute_id}/`. Reads: any logged-in user; writes: Super Admin and Warehouse Admin (`items.manage`, no new action code). No delete: deactivate instead. `internal_key` (category) and `internal_key` plus `data_type` (attribute) are fixed after create. New schemas `Category`, `CategoryWrite`, `Attribute`, `AttributeWrite`, `AttributeDataType`, `Reorder`, `DynamicAttributes`.
- BREAKING for item clients: `Item` and `ItemWrite` lose `subtype_id`, `model_name`, `mpn`, `condition`, `grade`; they gain `dynamic_attributes`. Create now needs only `name`, `category_id`, `brand_id`. Existing values were copied into `dynamic_attributes` (keys `subtype`, `model_name`, `mpn`, `condition`, `grade`) by data migration inventory 0006 before the columns were dropped. `GET /items/` and `/costed-items/` lose the `condition` filter; `q` matches name, SKU and brand name only. `POST /items/{id}/status/` to `active` is 400 when a required attribute is missing.
- `GET /item-categories/` is DEPRECATED (`deprecated: true`); the route stays and now returns the `Category` shape (no `subtypes`). Use `GET /categories/`.
- CSV import (`POST /item-imports/`): the columns `subtype`, `model_name`, `mpn`, `condition` are now optional and fill the attribute of the same key (new column `grade`); only `name`, `category`, `brand` are needed for a new SKU.

### 0.8.0 (minor, additive; per-warehouse scoping and the central warehouse role)
- New role code `central_warehouse` (`RoleCode`): read-only view across every warehouse, no permanent location (must be absent on create), no cost, no writes. Super Admin creates and assigns it like any role (`POST /users/`, `PATCH /users/{id}/`). `/auth/me/` for this role: `permissions` = `items.view`, `stock.view`, `stock.lookup_other_branches`, `branches.view`, `dispatches.view`, `find.use`, `goods_receipts.view`; `menu` = Stock (`/stock`), Receipts (key `receive_stock`, `/receive-stock`), Dispatch (`/dispatch`), Find; no home links, no dashboard (403).
- New action `goods_receipts.view` (`ActionPermission`): read receipts. SA, WA and the central role hold it; `goods_receipts.manage` (write) stays SA and WA.
- Warehouse Admin now acts and reads only in their own warehouse: `GET /goods-receipts/` and `/goods-receipts/{id}/` (another warehouse's receipt is 404), `GET /dispatches/` and `/dispatches/{id}/` (sent from their warehouse; else 404), `/stock/` and `/stock/movements/` (own warehouse plus branches, never another warehouse's rows), `/costed-stock/` (own warehouse). Writes to another warehouse stay 403 `wrong_branch`. The central role reads receipts, dispatches, stock and movements of all warehouses (no branches), never cost.
- `GET /items/{id}/branch-availability/` also lists other warehouses (name and available quantity only) for SA, WA and the central role; each row gains `kind` (`branch` or `warehouse`). BA and FS still see branches only.

### 0.7.0 (minor; several warehouses, required branch type, design-system permission)
- `POST /branches/`: `branch_type` is now required (400 on `branch_type`). Several warehouses may exist; the "A warehouse already exists." refusal is gone. `PATCH`: branch to warehouse is allowed; warehouse to branch is 400 on `branch_type` once stock balances, goods receipts or dispatches reference the row. The last active warehouse still cannot be deactivated (409).
- `POST /goods-receipts/` and `POST /dispatches/` accept an optional `warehouse_id`. Omitted with exactly one active warehouse: that one (old clients keep working). Omitted with several: 400 on `warehouse_id` ("Choose a warehouse."). Given but not an active warehouse: 400 on `warehouse_id`. Permission rules unchanged (a Warehouse Admin still acts only in their own warehouse, 403 `wrong_branch`).
- New action `design_system.view` (Super Admin only) in `ActionPermission`, therefore in `/auth/me/` `permissions` for SA only. No menu entry or home tile.

### 0.6.0 (minor, additive; branch type and activity-log search, ordering, export)
- Branch objects gain `branch_type` (`branch` = Normal Branch, `warehouse` = Warehouse), same value as `kind`, which stays. `POST /branches/` accepts optional `branch_type` (default `branch`); `PATCH /branches/{id}/` accepts it too. `GET /branches/` gains `?branch_type=` (alias of `?kind=`). A second warehouse, or any type change of an existing row, is 400 on `branch_type`. No database change: `branch_type` is the existing `kind` column.
- `GET /activity-log/` gains `?target_type=`, `?search=` (metadata only) and `?ordering=` (`timestamp`, `user`, `action`, `-` prefix; default `-timestamp`); page size max 100. New `GET /activity-log/export/`: CSV, same filters, scope and permissions, at most 5000 rows, header `X-Export-Truncated`. The sidebar entry is the existing `activity` home link (SA, WA, BA; none for FS).
### 0.5.2 (2026-11-24, owner-approved; FQ-16; text only)
- `/auth/me/` `home_links` gains a Shortfalls tile (`/shortfalls`, action `shortfalls.resolve`) for SA, WA and BA, next to the Activity tile (`/activity`, `activity.view`). Exact lists: SA Activity, Shortfalls, Sell, Find, Receive, Sales; WA Activity, Shortfalls; BA Activity, Shortfalls, Sales; FS none. Menus unchanged (never above 5). No schema change.

### 0.5.1 (2026-11-24, Day 7 review; text only)
- `GET /activity-log/`: `date_from` after `date_to` is documented as 400 on `date_to`. No schema change.

### 0.5.0 (2026-11-24, owner-approved; Day 7, B7.1 to B7.3)
- Additive only. `GET /dashboard/` response gains `low_stock_count`, `low_stock` (up to 10 rows) and `recent_activity` (latest 10 events), same scope as before, no cost.
- New: `GET /activity-log/` (filters `user_id`, `branch_id`, `action`, `date_from`, `date_to`; row 41: SA all, WA warehouse, BA own branch; no cost, no before/after values). New schema `ActivityEvent`; existing `activity.view` is reused.
- New: `GET /shortfalls/` (rows 33) and `POST /shortfalls/{id}/resolve/` (rows 34, 35; `id` is the dispatch line id; body `resolution` return_to_sender | confirm_loss | record_damage, `quantity`, mandatory `note`; 400/403/404/409 documented). New schemas `Shortfall`, `ShortfallResolve`; new action `shortfalls.resolve` (SA, WA, BA). Super Admin already has the Activity Home link.

### 0.4.2 (2026-11-24, owner-approved; FQ-11)
- `ActionPermission` gains `sales.cancel` (row 39: SA, BA) and `items.import` (rows 19, 20: SA, WA), so `/auth/me/` `permissions` tells the screens who may cancel and import. Sales entry (row 49): in `menu` for FS (5 items); in `home_links` for SA and BA, whose menus are already full. WA has no sales access.

### 0.4.1 (2026-11-24, owner-approved; OQ-31)
- New: `GET /costed-sales/` and `GET /costed-sales/{id}/` (SA only, table row 48): sale lines with `unit_cost` at 2 dp (the 4 dp snapshot rounded). Plain `/sales/` stays cost-free. New schema `CostedSale`.

### 0.4.0 (2026-11-24, owner-approved, Day 6; additive only, tasks.md OQ-31..33)
- New: `GET/POST /sales/`, `GET /sales/{id}/`, `POST /sales/{id}/cancel/` (rows 36, 38, 39); `POST /item-imports/` (rows 19, 20, multipart, dry run). New schemas `Sale`, `SaleCreate`, `SaleCancel`, `SaleStatus`, `PaymentMethodCode`, `ItemImportRequest`, `ItemImportReport`; new tags `sales`, `imports`.
- Find (B6.3) needs no new operation: `/items/?q=`, `/stock/` and `/items/{id}/branch-availability/` already cover it.
- No published operation or schema changed. Sale payloads carry no cost (tasks.md OQ-31).

### 0.3.2 (2026-11-24, owner-approved; OQ-30)

- `GET /dispatches/{id}/` and `POST /dispatches/{id}/receive/`: a dispatch to another branch is `404 not_found`, identical to a nonexistent id (no `403 wrong_branch` leak). `403` remains for roles or grants that may not read or receive. List behaviour unchanged.

### 0.3.1 (2026-11-24, owner-approved; Day 5)

- `GET /dispatches/` documents `400` (bad `status` or `destination_id`) and `403` (`wrong_branch`: BA and FS asking for another branch). No behaviour change.

### 0.3.0 (2026-11-24, owner-approved; Day 4)

- New read-only `GET /stock/movements/` (schemas `StockMovement`, `MovementType`): scoped like `/stock/`, newest first, filters `location_id`, `item_id`, `movement_type`, never carries cost.
- `ItemWithCostAndWarnings` warning code `duplicate_sku` removed: an exact SKU clash (any case) is 409 `conflict` on field `sku`. `duplicate_name_model` stays.
- `StockBalance` (and `StockBalanceWithCost`) gain `reorder_level` (nullable) and server-computed `low_stock` (reorder level set and available at or below it).
- `condition` query filter on `/items/` and `/costed-items/`.
- `400` documented on `/items/`, `/costed-items/`, `/stock/`, `/costed-stock/` list operations.
- `PATCH /items/{id}/` `key_specs` replaces the whole object (documented, behaviour unchanged).
- Selling-price permission is already in `/auth/me/` `permissions` as `prices.manage` (Super Admin, or a Manage prices holder).

### 0.2.0 (2026-11-24, owner-approved; Day 4)

- `/auth/me/` (and the working-branch response, same `Me` shape) gains required `all_branches` (true for Super Admin only).

### 0.1.2 (2026-11-24, owner-approved; published at the start of Day 3)
- New generic error code `conflict` (409) for any clash (duplicate stock post, code or name already in use, self status change). The stock service now answers `conflict` for a duplicate post; `idempotency_conflict` stays for an Idempotency-Key reused with a different body.
- `POST /api/v1/auth/password/` documents 429 `rate_limited` (5 wrong current passwords per 15 min per user); `TooManyRequests` reworded as generic.
- OQ-23: `ActionPermission` gains `sales.record` (Sell, row 36), `activity.view` (Activity, row 41), `find.use` (Find, rows 13 and 22) and `dashboard.view` (Home dashboard, row 40); Receive uses the existing `dispatches.receive`. PERMISSION_TABLE rows 44 to 47.
- `Me` gains `home_links` (Sell, Activity, Find, Receive Home tiles for Super Admin, new `MenuItem` schema, separate from the max-5 `menu`), `can_assign_multiple_roles` (true only for Super Admin) and `must_pick_branch` (true only when the role requires a working branch and none is chosen, i.e. Front Staff; always false for Super Admin, Branch Admin and Warehouse Admin). All three are required.
- Super Admin is never asked to pick a branch and works across all branches (owner, 2026-11-24): new optional query parameter `branch` (integer) on `GET /branches/`, `GET /users/` and `GET /dashboard/` views one branch; without it the Super Admin sees all branches. It is ignored for roles with a fixed location. The dashboard answers 400 for an unknown branch. `PUT /working-branch/` stays available to the Super Admin as an optional context (OQ-12) but is never required.
- Corrections found in B3: `GET /dashboard/` is SA, WA, BA only and returns 403 for Front Staff (table row 40; the contract said any logged-in user); `PUT /working-branch/` accepts only active locations of kind branch; `PUT /users/{id}/permissions/` allows `receive_stock` only for Front Staff users (table section 3). Documentation only, no shape change.

### 0.1.1 (2026-11-23, owner-approved)
- FIX-4: `Idempotency-Key` header on every state-changing operation except login, logout and password change (each also documents 400 and 409).
- FIX-5: status values are snake_case codes mapped 1:1 to the SKILLS words (mapping in each status schema description and ERD.md section 1). New account status `pending_activation`. Item status request values are now `active` / `discontinued`.
- OQ-20: `POST /api/v1/brands/`, `PATCH /api/v1/brands/{id}/` (SA, WA; `Brand.is_active`, new `BrandWrite`); image limit 5 MB JPEG/PNG/WebP and Discontinued final are documented.
- OQ-21: only SA or a Manage prices holder may send `selling_price` (403 otherwise); activation needs no price; sale blocked until a price exists.
- `GET /api/v1/working-branch/` is FS and SA only (table row 10); 403 added.
- Cost split: `Item` and `StockBalance` carry no cost. New SA/WA-only operations `GET /costed-items/`, `GET /costed-items/{id}/`, `GET /costed-stock/` return `ItemWithCost` and `StockBalanceWithCost`; item create, edit, status and image responses (SA, WA only) return the cost variants.
- `/users/{id}/status/` request accepts `active`, `suspended`, `deactivated` only (OQ-22 open).

### 0.1.0 (2026-11-23)
- First publication (B1.3).

## Day 13 additions (BUILT in `openapi.yaml`, version stays 0.9.0, frontend must not sync before 0.10.0)

Unpublished edits recorded on 2026-12-01 (the hash in `openapi.sha256` was rewritten). B14.2 and B14.22 publish them as 0.10.0.

| Change | Step |
|---|---|
| New: `POST /assignments/` (several branches in one atomic action), `POST /transfers/` (branch to branch, warehouse to warehouse), `GET/POST /stock-adjustments/`, `GET /stock-adjustments/{id}/` | B13.10, B13.12, B13.11 |
| `ActionPermission` adds `customers.view`, `customers.edit`; `MovementType` adds `dispatch_return`, `adjustment_damage`, `adjustment_loss`, `adjustment_found`, `adjustment_count`; ledger source `stock_adjustment` | B13.18, B13.1, B13.11 |
| `Item` adds `min_price` (role-aware, absent for central_warehouse) and `needs_minimum`; `key_specs` removed; `ItemWithCost.min_price` moved to `Item` | B13.6, B13.17, B13.4 |
| `ItemWrite` is only `sku`, `category_id`, `brand_id` (optional), `dynamic_attributes`, `min_price`, `max_price`; `name`, `description`, `show_on_website`, `search_keywords`, `key_specs`, `selling_price` are 400; the name is derived | B13.20, B13.21 |
| Removed: `GET /item-categories/`, `GET /item-field-definitions/`, schema `ItemFieldDefinition` (use `/categories/`). The Brand endpoints stay until B14.3 | B13.4 |
| `SaleCreate` adds `customer` {name, phone, email?, consent_text?} (required) and per-line `unit_price`; `Sale` adds `customer`, per-line `max_price` and `discount`; `CostedSale` lines add `min_price` | B13.9, B13.16, B13.7, B13.8 |
| Attribute `PATCH` removing a select or multiselect option that items still hold is 409 `conflict` on `options`, with the count | B13.5 |
| Every write may answer 429 `rate_limited` with `Retry-After` (login and password change per client address, other writes per signed-in user); not yet listed on each operation | B13.3 |
| Behaviour: a full rejection returns the reserved stock at once (no shortfall); the audit log of a Branch Admin includes Super Admin actions that touch the own branch | B13.1, B14.21 |
