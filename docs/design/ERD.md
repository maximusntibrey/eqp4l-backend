# ERD (B1.2)

**Approved by owner 2026-11-23.**

Status: the MVP model (sections 1 to 5) was **approved** by the owner on 2026-11-23, with the day-1 fixes FIX-1, FIX-2, FIX-3 and FIX-9 folded in. **This revision for the change requests CR1 to CR9 (sections 2a and 6) is awaiting owner approval.**
Scope: section 2 is the BUILT model (verified by the audit against the branch `sprint/3-cr-implementation-v2`, migrations up to inventory 0007; later steps add inventory 0008 to 0012, noted in section 5). Section 2a is the PLANNED model for CR1 to CR9, each table with its `tasks.md` ID. Nothing in 2a is built. Decision D1: attribute definitions are relational, attribute values are JSONB.
Sources: BE s2, s3, s4, s5, s6, s9; SPEC s11.2 and s5.4; SKILLS "Database Standards"; DEC = workspace CLAUDE.md "Decisions already made". Items marked **DECISION** are design choices the owner confirmed by approving this file.

## 1. Conventions

- Primary keys: `bigint` identity (internal). Public references (login ID, SKU, GRN, dispatch, sale) are separate unique text columns. Formats (OQ-18, approved): `SA-0001`, `USR-0001`, `GRN-000001`, `TRF-000001`, `SAL-000001`, `RES-000001` (one sequence per type); SKU system-generated `SKU-000001` or imported unchanged.
- Money: `numeric(12,2)`, GHS only, `CHECK >= 0`. Exception: average cost and the sale-line cost snapshot are `numeric(14,4)` (OQ-16); the API shows 2 dp. Quantities: `integer`, `CHECK` as listed (whole numbers, unit of measure is "piece" in the MVP).
- All timestamps `timestamptz`, stored in UTC, shown as Africa/Accra.
- Editable tables carry `created_by`, `created_at`, `updated_by`, `updated_at`.
- Nothing with history is deleted: users, locations and items are deactivated or discontinued, never removed.
- Append-only tables (ledger, audit, login log, switch log, dispatch resolutions): inserts only. See section 4.
- **Status codes (FIX-5, owner-approved 2026-11-23, contract v0.1.1):** stored and sent as snake_case codes, mapped 1:1 to the SKILLS "Status vocabularies" words shown on screens. A test (`tests/test_openapi_contract.py`) checks the diagram, the contract enums and this table agree.

  | Object | Code = word |
  |---|---|
  | Account (`users.status`) | `active` = Active, `pending_activation` = Pending activation, `suspended` = Suspended, `deactivated` = Deactivated |
  | Item (`items.status`) | `draft` = Draft, `active` = Active, `discontinued` = Discontinued (final: no move back, OQ-20) |
  | Transfer (`dispatches.status`) | `in_transit` = In transit, `completed` = Completed, `partially_received` = Partially received, `rejected` = Rejected (MVP subset, OQ-17) |
  | Sale (`sales.status`) | `completed` = Completed, `cancelled` = Cancelled, `refunded` = Refunded, `exchanged` = Exchanged |

## 2. Diagram

```mermaid
erDiagram
    users ||--o{ user_roles : has
    roles ||--o{ user_roles : grants
    users ||--o{ user_permissions : "per-person grants"
    locations ||--o{ users : "permanent location (non-front-staff)"
    users ||--o{ login_log : attempts
    users ||--o{ switch_log : "branch switches"
    locations ||--o{ switch_log : "from / to"

    categories ||--o{ attributes : "defines"
    categories ||--o{ items : classifies
    brands ||--o{ items : "brand (legacy, removed in B14.3)"
    items ||--|| item_prices : "one price row per SKU"
    items ||--o| item_costs : "average cost (SA, WA only)"

    locations ||--o{ stock_balances : holds
    items ||--o{ stock_balances : "per SKU per location"
    stock_balances ||--o{ stock_movements : "bucket changes"
    users ||--o{ stock_movements : actor
    stock_movements |o--o| stock_movements : reverses

    goods_receipts ||--|{ goods_receipt_lines : has
    items ||--o{ goods_receipt_lines : received
    locations ||--o{ goods_receipts : "warehouse"

    dispatches ||--|{ dispatch_lines : has
    items ||--o{ dispatch_lines : sent
    locations ||--o{ dispatches : "origin / destination"
    dispatch_lines ||--o{ dispatch_resolutions : "shortfall outcomes"

    sales ||--|{ sale_lines : has
    items ||--o{ sale_lines : sold
    locations ||--o{ sales : "branch"
    payment_methods ||--o{ sales : "paid by"
    sales ||--o| sale_cancellations : "cancelled by"

    users ||--o{ audit_events : actor

    users {
        bigint id PK
        text login_id UK "SA-0001 or USR-0001, immutable"
        text full_name
        text password "Argon2 hash"
        text status "active, pending_activation, suspended, deactivated"
        boolean must_change_password "forced change at first login"
        timestamptz one_time_password_issued_at
        bigint permanent_location_id FK "null for front staff and SA"
        timestamptz last_login_at
        timestamptz created_at
        bigint created_by FK
        timestamptz updated_at
        bigint updated_by FK
    }
    login_id_sequences {
        text prefix PK "SA or USR"
        integer last_number "only ever increases"
    }
    roles {
        bigint id PK
        text code UK "super_admin, warehouse_admin, branch_admin, front_staff"
        text name
    }
    user_roles {
        bigint id PK
        bigint user_id FK
        bigint role_id FK
        timestamptz assigned_at
        bigint assigned_by FK
    }
    user_permissions {
        bigint id PK
        bigint user_id FK
        text permission "receive_stock, manage_prices, discount"
        timestamptz granted_at
        bigint granted_by FK
        timestamptz revoked_at "null while active"
        bigint revoked_by FK
    }
    locations {
        bigint id PK
        text kind "warehouse or branch"
        text code UK
        text name UK
        boolean is_active
        timestamptz created_at
        bigint created_by FK
        timestamptz updated_at
        bigint updated_by FK
    }
    login_log {
        bigint id PK
        text login_id_attempted
        bigint user_id FK "null if ID unknown"
        text event "login_success, login_failed, logout"
        text failure_reason
        inet ip
        text user_agent
        timestamptz at
    }
    switch_log {
        bigint id PK
        bigint user_id FK
        bigint from_location_id FK
        bigint to_location_id FK
        timestamptz at
    }
    categories {
        bigint id PK
        text internal_key UK "slug, fixed after create"
        text name "unique ignoring case: service check and database constraint lower(name) (B12.2)"
        boolean is_active "deactivated, never deleted"
        integer display_order
    }
    attributes {
        bigint id PK
        bigint category_id FK
        text internal_key "unique within the category; generated from the label when not supplied (B12.3)"
        text name "the label"
        text data_type "text, number, decimal, boolean, select, multiselect, date (B12.3)"
        jsonb options "select options"
        boolean required "enforced at Draft to Active"
        boolean is_active "deactivated, never deleted"
        integer display_order
        text unit "shown next to the value (B12.3)"
        text help_text "hint under the input (B12.3)"
        boolean is_searchable "offered as a filter (B12.3, used by B13.13)"
        boolean show_in_list "list column (B12.3, used by B13.13)"
    }
    brands {
        bigint id PK
        text name UK
        boolean is_active "false = cannot be chosen for new items (OQ-20)"
    }
    items {
        bigint id PK
        text sku UK "immutable once used"
        text name
        bigint category_id FK "protected: a category with items is never deleted"
        bigint brand_id FK "required today, becomes an attribute (B14.3)"
        text description
        text unit_of_measure "piece"
        text status "draft, active, discontinued"
        jsonb dynamic_attributes "CR1 attribute values keyed by attribute internal_key (D1); GIN index jsonb_path_ops (B12.4)"
        text image "one image in MVP"
        boolean show_on_website
        text search_keywords
        timestamptz created_at
        bigint created_by FK
        timestamptz updated_at
        bigint updated_by FK
    }
    item_prices {
        bigint id PK
        bigint item_id FK "unique: one row per SKU"
        numeric min_price "BUILT (B12.8, inventory 0013-0015): base range minimum, check 0 < min_price"
        numeric max_price "BUILT: the LIST PRICE, check min_price <= max_price. selling_price is only a read-only alias of it"
        timestamptz updated_at
        bigint updated_by FK
    }
    item_costs {
        bigint item_id PK
        numeric average_cost "numeric(14,4), GHS, one per SKU across all locations (OQ-16); API shows 2 dp; never serialised for BA or FS"
        timestamptz updated_at
    }
    stock_balances {
        bigint id PK
        bigint location_id FK
        bigint item_id FK "unique with location_id"
        integer on_hand "check >= 0"
        integer reserved "check >= 0 and <= on_hand"
        integer quarantined "check >= 0"
        text bin_label "optional"
        integer reorder_level "optional, check >= 0"
        timestamptz updated_at
    }
    stock_movements {
        bigint id PK
        timestamptz created_at
        bigint location_id FK
        bigint item_id FK
        text bucket "on_hand, reserved, quarantined"
        integer quantity_delta "signed, never 0"
        integer balance_after "bucket value after this row"
        text movement_type "see section 3"
        text source_type "goods_receipt, dispatch, dispatch_resolution, sale, sale_cancellation, csv_import"
        bigint source_id "for csv_import: import_batches.id; source_line_id is the CSV row number"
        text source_ref "stable human reference e.g. GRN-000012"
        bigint source_line_id "stable line ID"
        uuid operation_id "groups the rows of one operation"
        bigint actor_id FK
        text actor_role
        bigint actor_location_id FK "active branch used"
        bigint reverses_movement_id FK "reversal rows only"
        text note
    }
    goods_receipts {
        bigint id PK
        text reference UK "GRN"
        bigint location_id FK "the warehouse"
        text supplier_name "free text in MVP"
        text notes
        timestamptz received_at
        bigint received_by FK
        uuid operation_id UK
    }
    goods_receipt_lines {
        bigint id PK
        bigint receipt_id FK
        bigint item_id FK
        integer quantity "check > 0"
        numeric unit_cost "GHS, check >= 0"
    }
    dispatches {
        bigint id PK
        text reference UK
        bigint origin_location_id FK
        bigint destination_location_id FK
        text status "in_transit, completed, partially_received, rejected"
        timestamptz dispatched_at
        bigint dispatched_by FK
        timestamptz received_at
        bigint received_by FK
        text receive_note
        uuid operation_id UK
    }
    dispatch_lines {
        bigint id PK
        bigint dispatch_id FK
        bigint item_id FK "unique with dispatch_id"
        integer qty_sent "check > 0"
        integer qty_received "physical count, null until received"
        integer qty_accepted "credited to destination"
        integer qty_rejected
        text line_note "required if accepted < sent"
    }
    dispatch_resolutions {
        bigint id PK
        text reference UK
        bigint dispatch_line_id FK
        text action "return_to_sender, confirm_loss, record_damage"
        integer quantity "check > 0"
        text note "mandatory, not blank"
        bigint resolved_by FK
        text resolved_role
        timestamptz resolved_at
        boolean is_self_approval
        uuid operation_id UK
    }
    payment_methods {
        bigint id PK
        text code UK "cash, mobile_money, card"
        text name
        boolean is_active
    }
    sales {
        bigint id PK
        text reference UK
        bigint location_id FK "branch at time of sale"
        bigint staff_id FK
        text status "completed, cancelled, refunded, exchanged"
        bigint payment_method_id FK
        numeric total "GHS"
        timestamptz sold_at
        uuid operation_id UK
    }
    sale_lines {
        bigint id PK
        bigint sale_id FK
        bigint item_id FK
        integer quantity "check > 0"
        numeric unit_price "price at time of sale"
        numeric line_total
        numeric unit_cost_snapshot "numeric(14,4), average_cost copied at sale time (OQ-16); visible to SA and WA only; API shows 2 dp"
    }
    sale_cancellations {
        bigint id PK
        bigint sale_id FK "unique"
        text reason "mandatory"
        bigint cancelled_by FK
        text cancelled_role
        timestamptz cancelled_at
        uuid operation_id UK
    }
    audit_events {
        bigint id PK
        timestamptz occurred_at
        bigint actor_id FK "null for unknown login"
        text actor_login_id "copy, survives anything"
        text actor_role "the acting role, stored by record_event (B14.1)"
        bigint actor_location_id FK "BUILT (B14.1, audit 0004): where the acting user belongs; null for the Super Admin, the system and rows older than B14.1"
        bigint location_id FK "active branch"
        text action "open-ended list"
        text target_type
        text target_ref
        jsonb before_values
        jsonb after_values
        boolean is_self_approval
        inet ip
        text user_agent
        uuid operation_id
    }
    idempotency_keys {
        bigint id PK
        uuid key "client-supplied"
        text scope "endpoint or action name"
        bigint actor_id FK
        text request_hash
        integer response_status
        jsonb response_body
        timestamptz created_at
    }
    import_batches {
        bigint id PK
        text reference UK "IMP-000001"
        text kind "items_and_opening_stock"
        bigint location_id FK
        text file_name
        integer row_count
        bigint imported_by FK
        timestamptz imported_at
        uuid operation_id UK
    }
```

## 2a. Planned model for the change requests (NOT BUILT, awaiting approval)

Every table below is new unless the text says it changes an existing one. Task IDs are in `tasks.md` (workspace root). Built tables are in the diagram of section 2. Conventions of section 1 apply (bigint keys, `numeric(12,2)` GHS money, UTC timestamps, append-only where stated).

```mermaid
erDiagram
    items ||--|| price_ranges : "base range (BUILT as min_price and max_price on item_prices, B12.8)"
    items ||--o{ branch_prices : "branch overrides (BUILT, B12.9, inventory 0016)"
    locations ||--o{ branch_prices : "branch"
    items ||--o{ price_change_requests : "for item"
    locations ||--o{ price_change_requests : "own branch"
    locations ||--o{ warehouse_adjustments : "warehouse"
    items ||--o{ warehouse_adjustments : "adjusted"
    dispatches ||--o{ assignments : "assignment lines per destination"
    customers ||--o{ sales : "optional repeat match, P2"
    sales ||--o| receipts : "one receipt per sale"
    sales ||--o{ credit_notes : "void or reverse"
    receipts ||--o{ share_links : "shared"
    users ||--o{ notifications : "recipient"
    report_runs ||--o| report_files : "stored output"

    price_ranges {
        bigint id PK
        bigint item_id FK "unique: one base range per item"
        numeric min_price "check 0 < min_price"
        numeric max_price "the LIST PRICE, check min_price <= max_price"
        timestamptz updated_at
        bigint updated_by FK
    }
    branch_prices {
        bigint id PK
        bigint item_id FK "unique with location_id"
        bigint location_id FK "a branch"
        numeric min_price "prefilled from the base range"
        numeric max_price "list price at this branch"
        text reason "required"
        timestamptz updated_at
        bigint updated_by FK
    }
    price_change_requests {
        bigint id PK
        bigint item_id FK
        bigint location_id FK "requesting branch"
        numeric proposed_max
        numeric proposed_min "optional"
        text reason
        text request_state "pending, approved, rejected, withdrawn"
        text decision_reason "required on reject"
        bigint requested_by FK
        bigint decided_by FK
        timestamptz decided_at
    }
    warehouse_adjustments {
        bigint id PK
        text reference UK
        bigint location_id FK "warehouse"
        bigint item_id FK
        text kind "damage, loss, found, count_correction"
        integer quantity_delta "signed"
        text reason "mandatory"
        bigint adjusted_by FK
        timestamptz adjusted_at
        uuid operation_id UK
    }
    assignments {
        bigint id PK
        bigint dispatch_id FK "one assignment action may create one dispatch per branch"
        bigint destination_location_id FK
        text assignment_state "pending, approved, rejected"
        text decision_reason "required on reject"
        bigint decided_by FK
    }
    customers {
        bigint id PK
        text name
        text phone "validated, required on every sale"
        text email "optional"
        text consent_text "wording stored with the sale (D17)"
        timestamptz created_at
    }
    receipts {
        bigint id PK
        bigint sale_id FK "unique"
        bigint receipt_number UK "sequential, gap-free counter under a lock (D5), immutable"
        jsonb snapshot "shop, branch, time, staff, customer, lines with actual price, totals; never the minimum or the discount against the range"
        timestamptz issued_at
    }
    credit_notes {
        bigint id PK
        bigint sale_id FK
        bigint credit_number UK "new sequential number"
        text reason "mandatory"
        bigint issued_by FK
        timestamptz issued_at
    }
    share_links {
        bigint id PK
        bigint receipt_id FK
        text token_hash UK "random 128-bit token stored hashed"
        timestamptz expires_at
        timestamptz revoked_at
        bigint created_by FK
    }
    report_runs {
        bigint id PK
        text report_type "sales, stock"
        text period_kind "daily, weekly, monthly, on_demand"
        date period_start
        date period_end
        text scope "branch or all, set by the requester's role"
        text outcome "succeeded, failed"
        timestamptz generated_at
        bigint requested_by FK "null for scheduled runs"
    }
    report_files {
        bigint id PK
        bigint report_run_id FK
        text format "pdf, csv, xlsx"
        text storage_path
        text checksum
        timestamptz expires_at "retention"
    }
    notifications {
        bigint id PK
        bigint recipient_id FK "or a role plus scope"
        text kind "assignment, rejection, price_request, report_failure"
        jsonb payload
        timestamptz read_at
        timestamptz created_at
    }
```

Changes to built tables (text, so the status-code check of section 1 stays tied to the built diagram):

| Built table | Planned change | Task |
|---|---|---|
| `categories` | Unique constraint on lower(name): BUILT (inventory 0010, B12.2) | B12.2 |
| `attributes` | Add `unit`, `help_text`, `is_searchable`, `show_in_list`; type `date`; key generated from the label: BUILT (inventory 0011, B12.3) | B12.3 |
| `items` | `key_specs` dropped after its values were copied into `dynamic_attributes`: BUILT (inventory 0008 copy, 0009 drop, B11.3). GIN index on `dynamic_attributes`: BUILT (inventory 0012, B12.4). Still planned: drop `brand_id`; later a pictures table replaces the single `image` (P2) | B11.3, B12.4, B14.3, B15.9 |
| `item_prices` | BUILT (B12.8, inventory 0013 to 0015): the table keeps its name and gains `min_price` and `max_price` (the logical `price_ranges`); `selling_price` is a read-only property alias of `max_price`; each existing price became min = max (the migration stops, naming the items, if a price is 0 or less because 0 < min is the rule); reversible | B12.8 |
| `branch_prices` | BUILT (B12.9, inventory 0016): one row per item per branch, `CHECK 0 < min_price <= max_price`, reason required, set in bulk and removed by deleting the row (the audit event keeps the old values) | B12.9 |
| `notifications` | BUILT (B12.10, notifications 0001): one row per RECIPIENT (a role address is resolved to its active holders when sent), so every read is a plain "my rows" query; `type` (open-ended), `payload` (no cost, customer detail or minimum price), `dedupe_key` (unique per recipient when set: idempotent), `audience_role` and `scope_location` kept as context, `read_at` | B12.10 |
| `sales` | Add the customer link or fields (name, phone, email, consent), receipt number | B13.9, B14.11 |
| `sale_lines` | Add snapshots `max_price`, `min_price`, `actual_price`, `discount` (max minus actual); backfill min = max = `unit_price` | B13.8 |
| `dispatches`, `dispatch_lines` | Origin may be a branch (branch-to-branch) or a warehouse; rejection posts the return of the reserved quantity automatically | B13.1, B13.12 |
| `stock_movements` | New movement types for adjustments and the automatic return on rejection | B13.1, B13.11 |
| `audit_events` | `actor_location_id` BUILT (B14.1, audit 0004, nullable, no row changed): BA and WA scoping follows the acting user (the actor's permanent location, or for Front Staff and central_warehouse the place they worked in); `actor_role` is now always stored. Rows older than B14.1 fall back to the actor's current place in the query. Still planned: new event kinds; no customer contact details in before and after values | B14.5, B14.6, B15.4 |
| `branches_location` | Warehouses already allowed several; no change | |

Notes on the planned model:

- **Price rule (BUILT, B12.8 and B12.9):** `max_price` is the list price; there is no other list-price column. `CHECK 0 < min_price AND min_price <= max_price` on both `price_ranges` and `branch_prices`. Effective price = `branch_prices` row for the selling branch if present, else `price_ranges`, computed by one function.
- **Warehouse module:** quantity-based, no serial numbers (owner decision 2026-11-30, recorded in B12.6: no serial numbers anywhere; custom category attributes (CR1) model individual units if ever needed; D9). A test fails if a serial-number field appears in code, models, the database or the contract. "Unassigned" = warehouse `on_hand - reserved`; "in transit" = reserved quantity on open dispatch lines; "assigned" = branch balances and open assignments. Adjustments are append-only rows that also post ledger rows through the stock service.
- **Reports and receipts** are immutable once stored; files carry a checksum and a retention date.
- **Customers** hold personal data under Ghana DPA 2012: no personal data in audit before and after values, in logs or in Sentry (B15.5, X15.1).

## 3. Stock model (DEC, SPEC s11.2)

Stored per SKU per location in `stock_balances`: `on_hand`, `reserved`, `quarantined`. **Available = on_hand - reserved.** In transit is **derived** from open dispatch lines (status `in_transit`); the sender's quantity stays inside `reserved` until the receiving decision.
`quarantined` is a separate bucket (not part of on_hand and not available).

Every change is made by the one stock service. One ledger row per bucket changed. Rows (location, bucket, delta):

| Event (`movement_type`) | Rows written |
|---|---|
| `supplier_receipt` (GRN line of q) | warehouse on_hand +q |
| `opening_balance` (CSV import row) | location on_hand +q |
| `dispatch` (line of q) | origin reserved +q |
| `dispatch_receipt` (accepted a of sent q) | origin reserved -a; origin on_hand -a; destination on_hand +a. **BUILT today:** rejected or short q-a stays reserved at the origin as an open discrepancy. **Planned (CR3, B13.1):** a fully rejected quantity is returned to the sender at once (origin reserved -q, no open shortfall); only short quantities on a partial receipt keep the manual resolution path (D13, B14.4). |
| adjustment (damage, loss, found, count correction) | Planned (B13.11): warehouse on_hand +/- q through the stock service, new movement types, reason mandatory |
| `resolution_return` (q) | origin reserved -q |
| `resolution_loss` (q) | origin reserved -q; origin on_hand -q |
| `resolution_damage` (q) | origin reserved -q; origin on_hand -q; destination quarantined +q |
| `sale` (line of q) | branch on_hand -q |
| `sale_cancellation` (line of q) | branch on_hand +q, `reverses_movement_id` = the original sale row |

Open discrepancy on a line = `qty_sent - qty_accepted - sum(resolution quantities)`; it can never go below 0 (checked under the line lock).
A branch-to-branch transfer (planned, B13.12) reuses `dispatches` with a branch as origin; no new stock tables. Rejection returns the stock to the sending location (warehouse or sending branch).

**Ledger columns for per-unit tracking later (GAP-C02):** every row has `source_type`, `source_id`, `source_ref`, `source_line_id`. A nullable `unit_id` link can be added later as a new column. No unit, barcode or serial tables now.

## 4. Integrity rules

- **One stock service** (`stock_ledger` app) is the only code that writes `stock_balances` or `stock_movements`. Other apps call it.
- **Atomic and locked:** `transaction.atomic`; rows locked with `select_for_update()` in one fixed order: ascending `(location_id, item_id)`. Missing balance rows are created with insert-on-conflict-do-nothing, then locked. A request that touches several rows locks them all first, then validates, then writes.
- **No negative stock** and `reserved <= on_hand`: `CHECK` constraints on `stock_balances`, plus service validation that returns a plain message naming the item and branch.
- **Idempotency:** every data-changing request carries an idempotency key. `idempotency_keys` has `UNIQUE (actor_id, scope, key)` and is always looked up by all three, so one user can never read another user's stored response. **One-time password note (FIX-37):** a create or reset replayed by the SAME actor with the SAME key returns the one-time password again (needed for network retries); it is derived from the key and `SECRET_KEY`, never stored, so rotating `SECRET_KEY` invalidates those replays. Behaviour unchanged. A repeat with the same key and the same `request_hash` returns the stored result; the same key with a different body returns `409 idempotency_conflict`. **Required B4.3 test:** user B replaying user A's key (same scope) never receives A's stored body (it is treated as B's own first use). Each business record also has a unique `operation_id`, and the ledger has `UNIQUE (source_type, source_id, source_line_id, movement_type, location_id, bucket)`, so a duplicate can never post twice. CSV opening-stock rows use `source_type = csv_import`, `source_id = import_batches.id`, `source_line_id` = row number, so this uniqueness holds for imports too. **Required stock-service test:** posting the same import batch row twice writes one ledger row.
- **Append-only (ledger, audit, login log, switch log, dispatch resolutions):** three layers. (1) Model and manager layer: no `update`, `delete`, `save` on existing rows (raises), with tests. (2) Database triggers that reject `UPDATE`, `DELETE` and `TRUNCATE`. (3) The application database role gets `INSERT` and `SELECT` only on these tables where the host setup allows a separate migration role. Corrections are new rows linked to the original (`reverses_movement_id`).
- **Locations:** several warehouses are allowed (migration branches 0002 removed the old one-warehouse index); the last active warehouse cannot be deactivated.
- **Immutable login ID:** database trigger rejects any change to `users.login_id`; `login_id_sequences` only increases, so IDs are never reused. A user who is deactivated keeps the ID.
- **Prices:** BUILT: one `item_prices` row per item, `CHECK selling_price >= 0`. Planned (B12.7, B12.8): a base range per item and optional branch overrides, `CHECK 0 < min <= max`, the maximum is the list price (section 2a). Cost lives in `item_costs`, a separate table, so serializers for BA and FS cannot reach it by accident. **Required test (B4.x / Sprint 2 sales):** a sale line stores `unit_cost_snapshot` at 4 dp, the API shows 2 dp, and BA/FS responses contain neither `unit_cost_snapshot` nor `average_cost`.
- **Active branch** is held in the server-side session and copied into every ledger, audit and sale row.
- **Draft items** cannot appear in receipts, dispatches or sales (service check).
- **Dispatch line numbers:** `qty_accepted + qty_rejected <= qty_received <= qty_sent`; shortfall = `qty_sent - qty_accepted`. Over-delivery (received above sent) is rejected (OQ-17).
- **Login events:** every login success, failure and logout writes `login_log` (IP, device, reason; used for rate limiting and session history) and also one `audit_events` row.

## 5. Table notes

| Table | App | Notes |
|---|---|---|
| `users` | accounts | Custom user model from the first migration (`AUTH_USER_MODEL`), login field `login_id`. `must_change_password` is set by Super Admin create or reset (one-time password shown once, DEC C5) and cleared when the user sets their own. Front staff and SA have no `permanent_location_id`. |
| `login_id_sequences` | accounts | One row per prefix; read-increment under row lock when creating a user. |
| `roles`, `user_roles` | roles | Four fixed roles. Join table now so Sprint 5 multi-role needs no migration. |
| `user_permissions` | roles | Current and past grants (revoke keeps the row). Three codes. |
| `locations` | branches | Warehouse and branches in one table so balances, dispatches and ledger share one foreign key. |
| `login_log`, `switch_log` | accounts, branch_access | `switch_log` is the branch switch log; role switch columns come with Sprint 5. |
| `categories`, `attributes` | inventory | CR1: user-defined, no fixed or seeded categories (the built seed of three categories is removed in B12.2). SA and WA create, rename, reorder and deactivate; never deleted. A fresh database has zero categories (the seed was removed in B12.2); names are unique in any letter case at the database (`lower(name)`). Attribute definitions are relational; values live in `items.dynamic_attributes` (D1). Attributes also carry `unit`, `help_text`, `is_searchable` and `show_in_list`, and may be of type `date` (ISO 8601 text); an omitted key is generated from the label. The old `subtypes` table and the item columns subtype, model_name, mpn, condition and grade were copied into attributes by inventory 0006 and dropped by 0007; the review-and-approve gate before running them is open (B11.4 to B11.6). |
| `brands` | inventory | Legacy managed list (`is_active`, OQ-20). Retired when brand becomes an ordinary attribute (B14.3). |
| `items` | inventory | One row per SKU. **DECISION D1 (replaces the old key_specs and product/variant plan):** attribute values are validated JSONB in `dynamic_attributes`, keyed by attribute internal key, validated server-side against the category's active attributes; the product and variant split is dropped. SKU is immutable once used in a transaction. **Storage decision (B12.4, D1):** definitions relational, values JSONB. Whole numbers (type `number`) are JSON numbers, booleans JSON booleans, multi-select a JSON array. Decimals (type `decimal`) stay exact decimal strings, because a JSON number is a binary float and would lose exactness for amounts and measures; a range filter casts the text to numeric (B13.13). A GIN index (`jsonb_path_ops`, inventory 0012) serves containment filters (`@>`): equals and multi-select contains. EXPLAIN on 10,000 items (a one-in-a-thousand value): `Bitmap Heap Scan` with `Bitmap Index Scan on items_dynamic_attrs_gin`, estimated cost 42 against 382 for the sequential scan; `tests/test_attribute_index.py` asserts the index is used. A bulk load first sits in the GIN pending list, which autovacuum merges. |
| `item_prices` | inventory | BUILT single price, one row per SKU (GAP-M08); replaced by `price_ranges` and `branch_prices` (B12.7, B12.8). **OQ-21:** a row is not needed to activate an item; until the item has a price row **the sale service must refuse it** (B-sales, Sprint 2). Only SA or a Manage prices holder may write it (403 otherwise). |
| `item_costs` | inventory | One average per SKU across all locations, `numeric(14,4)` (OQ-16). |
| `stock_balances` | inventory | Unique `(location_id, item_id)`. `reorder_level` and `bin_label` live here (DEC C13, bin label). Low stock = `on_hand - reserved <= reorder_level`. |
| `stock_movements` | stock_ledger | The ledger. Never updated or deleted. |
| `idempotency_keys` | stock_ledger | **New table, not named in the plan:** needed for the idempotency rule (BE s11). `UNIQUE (actor_id, scope, key)`. Rows may be purged after a retention period (set with hosting, OQ-3). |
| `goods_receipts`, `goods_receipt_lines` | warehouse | Immutable once confirmed (BE s4). Supplier name free text now; supplier records Sprint 9 (GAP-M07). Invoice and delivery-note attachments and inspection/grading are later (Sprint 9). |
| `dispatches`, `dispatch_lines` | transfers | Status values in MVP: `in_transit`, `completed`, `partially_received`, `rejected` (SPEC s5.4 also lists draft and under investigation: OQ-17). Receiving fields live on the dispatch and its lines (one receiving decision per dispatch). |
| `dispatch_resolutions` | transfers | **New table:** one row per resolution action; append-only; note mandatory (CHECK `length(trim(note)) > 0`). |
| `import_batches` | inventory | **New table (FIX-9):** one row per committed CSV import; its `id` is the `source_id` of the `csv_import` ledger rows. Immutable. |
| `payment_methods` | sales | Configurable list (BE s6); seeded cash, mobile money, card. |
| `sales`, `sale_lines`, `sale_cancellations` | sales | Sales are never edited; only `status` moves to Cancelled through the cancel service, which inserts the cancellation row and the reversal ledger rows. Customer details (CR5a), receipts, credit notes and the actual-price snapshots are planned (section 2a); discounts as a permission and split payments are later sprints. `sale_lines.unit_cost_snapshot` copies the average cost for later margin reports (OQ-16). |
| `audit_events` | audit | Append-only, action list open-ended. `before_values` / `after_values` hold the previous and new values. Self-approval flagged. |
| Django built-ins | | `django_session`, `django_content_type`, `django_migrations`, `auth_permission`/`auth_group` come with `django.contrib.auth` (unused for business permissions; roles and permissions are our own tables). |

**Table-name note.** The models keep Django's default names (`<app>_<model>`, no renames). Actual names for the tables above: `users` = `accounts_user`, `login_id_sequences` = `accounts_loginidsequence` (UPDATE/DELETE/TRUNCATE guarded by triggers), `login_log` = `accounts_loginlog`, `audit_events` = `audit_auditevent`, `stock_movements` = `stock_ledger_stockmovement`, `stock_balances` = `inventory_stockbalance`, `import_batches` = `inventory_importbatch`, `switch_log` = `branch_access_switchlog`, `dispatch_resolutions` = `transfers_dispatchresolution`, `locations` = `branches_location`, `roles`/`user_roles`/`user_permissions` = `roles_role`/`roles_userrole`/`roles_userpermission`, `idempotency_keys` = `stock_ledger_idempotencykey`. The six append-only tables (UPDATE, DELETE, TRUNCATE refused) are `stock_ledger_stockmovement`, `audit_auditevent`, `accounts_loginlog`, `branch_access_switchlog`, `transfers_dispatchresolution`, `inventory_importbatch`.

## 6. Not modelled now (later sprints)

Branch access requests and temporary grants (Sprint 5), role switch log (Sprint 5), price history screens (Sprint 7), split payments and daily close (Sprint 6), supplier records and inspection and grading (Sprint 11), API keys (Sprint 10), branch-level adjustments with approval (Sprint 4). Barcode, unit and serial tables are out of scope (GAP-C02). Everything for CR1 to CR9 is in section 2a.

## 7. Open points

Open for the owner: approval of section 2a (new tables), the retention period for customer details and receipts (D17, UNKNOWN), (serial numbers are decided: none, D9). OQ-16 to OQ-19 are approved and folded in above.
