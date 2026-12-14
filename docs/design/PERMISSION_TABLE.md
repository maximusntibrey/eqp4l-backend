# Permission Table

**Approval status: CR2 revision (section A) encoded by B12.1 on 2026-11-30. The `central_warehouse` column and the customer rows M25 and M26 were signed by the owner on 2026-12-01 (defaults for all five questions, OQ-52); the rest of section A still awaits the owner's signature before production.** The previous revision (the MVP matrix, section B below) was approved by the owner on 2026-11-23. Section A wins wherever the two differ; the code in `roles/permissions.py` follows section A (`tests/test_cr2_matrix.py` parses this table and fails if a cell and the code disagree).

Status words: **Encoded** = the cell is in `roles/permissions.py` (`ACTIONS`, `ROLE_ACTIONS`) and tested; the endpoint behind it may still be planned, with its `tasks.md` task ID. Every Y is also subject to the branch rules in section 2 and is enforced on the server with a 403 and a test for every role and action (B13.15).

Legend: Y = allowed. N = not allowed. SA = Super Admin, WA = Warehouse Admin, BA = Branch Admin, FS = Front Staff, CW = `central_warehouse`. "Own branch" = the user's active branch (BA: permanent branch; FS: the working branch chosen after login). Source keys: **CR2** = change request 2 (final permissions), **OVR** = 1-Overview-and-Sprints, **BE** = 3-Backend, **DEC** = workspace CLAUDE.md decisions, **D10** = owner decision 2026-11-30.

## A. Final matrix (CR2)

Rows are labelled M1 to M28 so they do not clash with the numbered rows of section B, which the published contract (0.9.0) still references in its `x-permission` text. When contract 0.10.0 is published (B14.2) its operations point to the M rows and section B is retired. The CW column is the default for the Super-Admin-level role over all warehouses (D10); it is not a CR2 column and awaits confirmation (see "Questions for the owner" below). The Code column is the action code in `/auth/me/` `permissions`; a scope word in a cell (all, own branch) is applied by the endpoint in its query, not by a second action.

| # | Action | SA | WA | BA | FS | CW | Code | Status |
|---|---|---|---|---|---|---|---|---|
| M1 | Manage categories, attributes and items | Y | Y | N | N | N | `items.manage` | Encoded |
| M2 | Set price ranges (base range and branch overrides) | Y | Y | N | N | N | `prices.manage` | Encoded by role (B12.1): WA holds it, the per-person grant is inert. Range model B12.8, overrides B12.9 |
| M3 | View items, specifications and the maximum (list) price | Y | Y | Y | Y | Y | `items.view` | Encoded |
| M4 | View minimum and maximum | all ranges | all ranges | own branch's effective range only | own branch's effective range only | N | `prices.view_all_ranges` (SA, WA); BA and FS by scope | Action encoded. Role-aware serializers B13.6, X14.1 |
| M5 | View stock at the own and other branches | Y | Y | Y | Y | Y | `stock.view`, `stock.lookup_other_branches` | Encoded for quantities. Other branch's maximum price B14.7 |
| M6 | Warehouse page and stock levels | Y | Y | own branch's assignments only | N | Y | `warehouse.view`; `dispatches.view` for dispatch reads | Encoded (FS lost `dispatches.view`). Page endpoint B13.14 |
| M7 | Warehouse intake of stock | Y | Y | N | N | Y | `goods_receipts.manage` | Encoded as a goods receipt; unassigned intake F14.8 |
| M8 | Warehouse stock adjustment (damage, loss, found, count) | Y | Y | N | N | Y | `warehouse.adjust` | Action encoded. Endpoint B13.11 |
| M9 | Assign warehouse stock to one or more branches | Y | Y | N | N | Y | `dispatches.create` | Encoded (one branch per request). Multi-branch B13.10. Read as warehouse to branch (D11) |
| M10 | Assign stock to another branch (branch to branch) | Y | N | own branch's stock only | N | N | `transfers.branch_to_branch` | Action encoded. Endpoint B13.12. Read as branch to branch (D11) |
| M11 | Approve or reject a receipt | Y | N | own branch only | N | N | `dispatches.receive` | Encoded: the FS grant is inert |
| M12 | Sell | Y | N | own branch | own selected branch | N | `sales.record` | Encoded |
| M13 | Enter the actual sale price within the range | Y | N | Y | Y | N | `sales.record` | Encoded. Enforcement B13.7: no role may sell outside the branch's effective [min, max], including SA (D6) |
| M14 | Download or share an e-receipt | all branches | N | own branch | own branch | N | `receipts.download` | Action encoded. Endpoints B14.13, B15.2 |
| M15 | Void or reverse a sale | Y | N | own branch | N | N | `sales.cancel` | Encoded as cancel; credit note B14.14 |
| M16 | Sales reports | all branches | N | own branch | N | N | `reports.sales` | Action encoded. Endpoints B14.15, B15.3 |
| M17 | Stock reports | all branches and warehouse | all branches and warehouse | own branch | N | all warehouses | `reports.stock` | Action encoded. Endpoints B14.16, B15.3 |
| M18 | Submit a price change request | N | N | own branch only | N | N | `price_requests.submit` | Action encoded (Branch Admin only; SA does not hold it). Endpoints B15.7, P2 |
| M19 | Approve or reject price change requests | Y | Y | N | N | N | `price_requests.decide` | Action encoded. B15.7 |
| M20 | View price change requests | all | all | own branch's | N | N | `price_requests.view` | Action encoded. B15.7 |
| M21 | View audit logs (read-only for everyone) | all, with filters | warehouse users' events only | own-branch users' events only | N | N | `activity.view` | Encoded. Scope by acting user B14.1 |
| M22 | View customer information of a sale | all branches | N | own branch's sales | own branch's sales | N | `sales.record` (the roles that can view a sale) | Derived from CR5a, not a separate CR2 row. B13.9 |
| M23 | Approve own request | Y (flagged in audit) | N | N | N | N | rule, not an action | Built for shortfall resolution (flagged); other flows reuse the rule |
| M24 | Select a branch after login | optional context only | N | N | Y | N | `working_branch.select` | Encoded |
| M25 | View customers and their sales history | all | all | customers with a sale at the own branch | customers with a sale at the own working branch | N | `customers.view` | Encoded (B13.18). Endpoints B14.18, B14.19. Out-of-scope customer is 404 |
| M26 | Edit a customer's name and email | Y | Y | N | N | N | `customers.edit` | Encoded (B13.18). The phone number is the identity and is never edited. Owner default 2026-12-01 |
| M27 | File a branch stock adjustment (damage, loss, found, count) or a reversal of one, for approval | Y | N | own branch | own working branch | N | `adjustments.request` | Encoded (B16.1). Changes no stock until approved. **Proposed, owner to confirm (OQ-78): who may request** |
| M28 | Approve or reject a branch adjustment or reversal request (reason required to reject) | Y (own request flagged in audit) | N | own branch only, never their own request | N | N | `adjustments.approve` | Encoded (B16.1). Approval posts the adjustment through the stock service; M23 applies. Out-of-scope request is 404 |

Notification rule (B12.10): every role reads and marks read its own notifications (`notifications.view`); a notification never grants a permission.

Other CR2 rules:

1. Server-side 403 and a test for every role and action. A test fails if an operation lacks `x-permission` (B13.15).
2. SAs have distinct IDs (`SA-####`); only SAs assign more than one role (built).
3. Rows that CR2 does not mention (user and branch administration, CSV import, reorder levels, brand and cost visibility, shortfall resolution, the dashboard) keep their built values in section B. Cost price stays SA and WA only.
4. Audit logs have no write action for anyone, including SA. FS has no audit menu, page, endpoint, dashboard widget or export.
5. Per-person grants are retired (D12): `receive_stock` and `manage_prices` no longer unlock any action for anyone. Stored grants stay readable and revocable; `discount` never had an action.

### What changed from the built MVP matrix (done in B12.1)

| Difference | Done |
|---|---|
| WA lacked the price-range action by role; BA and FS could hold `manage_prices` | `prices.manage` is SA and WA by role; the grant maps to nothing |
| FS could approve receipts through the `receive_stock` grant | `dispatches.receive` is SA and BA only |
| FS could read `/dispatches/` | FS no longer holds `dispatches.view` (M6); the waiting list `dispatches.waiting` is kept |
| BA had no branch-to-branch action | `transfers.branch_to_branch` (SA, BA) |
| No actions for adjustments, e-receipts, reports, price requests, range view, warehouse page, notifications | Added (see Code column). Endpoints stay on their own tasks |
| `central_warehouse` was read-only | The warehouse side of WA over every warehouse (not Super-Admin-level, OQ-52): it acts in any warehouse (`can_act_in`), holds intake, assignment, adjustment, warehouse page and stock reports; no selling, no user management, no cost, no catalogue or price rights, no audit, no dashboard |
| Super Admin held every action | SA holds every action except `price_requests.submit` (M18 is Branch Admin only) |

Still open from the old differences (not B12.1): the multi-branch assignment, branch-to-branch endpoint, warehouse page, adjustments, receipts, reports and price requests exist as actions only; scope by acting user for the audit log (B14.1); the 403 sweep of every endpoint is B13.2 and B13.15.

### Questions for the owner (B12.1)

1. Is the `central_warehouse` column right? Default: the warehouse side of WA over every warehouse (intake, assign, adjust, warehouse page, stock reports); NO catalogue or item administration, NO price rights, NO cost, NO audit log, NO dashboard, NO shortfall resolution, NO selling, NO user management.
2. Should `central_warehouse` see the audit log (warehouse users' events across all warehouses) and the dashboard? Default no.
3. Should `central_warehouse` manage items and categories (`items.manage`) and import CSV (`items.import`)? Default no.
4. Should `central_warehouse` resolve shortfalls at its warehouses (`shortfalls.resolve`)? Default no.
5. M22: the customer shown on a sale follows `sales.record` (SA, BA, FS). Since 2026-12-01 WA also views customers through `customers.view` (M25); CW never. ANSWERED (owner defaults).

---

## B. Built-state matrix (numbered rows, approved 2026-11-23, still referenced by contract 0.9.0)

Everything below this line is the previous revision, kept unchanged in its cell values because the contract test (`tests/test_permission_table_contract.py`) matches contract `x-permission` text against these numbered rows. Where a row differs from section A, section A wins for the target state and the note names the planned task. Notes mentioning Sprint numbers use the old plan; `tasks.md` is the current plan.

## 1. Roles and places (section B context)

| Role | Works in | Source |
|---|---|---|
| SA | Everything, every branch and the warehouse. Own ID format `SA-0001`. | BE s2, OVR 2 |
| WA | The own warehouse (several warehouses may exist). Neutral ID `USR-0001`. | BE s2, FE s3 |
| BA | One permanent branch. | BE s2 |
| FS | Any active branch, chosen after login; switching is logged. | BE s2, OVR 1, GAPS C05 |
| CW | Central warehouse view (contract 0.8.0, owner decision): reads every warehouse together, read-only. Neutral ID `USR-####`, no permanent location. | Owner |

One account per person. Only SA can assign more than one role (role switching is Sprint 5, out of the MVP).

## 2. Branch and access rules (apply to every row below)

1. Every request is scoped by the server to the user's active branch (or the warehouse for WA). The client never chooses the scope. (BE s2)
2. FS pick any active branch after login; every request then uses it; each switch is logged. (BE s2, OVR 1)
3. BA and WA have one permanent location. Temporary access elsewhere needs an approved request (BE s2). **That request flow is Sprint 5**, so in the MVP BA and WA cannot act outside their location. (BE s12)
4. SA acts in every location. Each action is recorded under the SA's own ID with the role and branch used. (BE s2)
   Owner decision 2026-11-24: the SA is never asked to pick a branch at login. SA lists, users and the dashboard show all branches by default, with an optional `?branch=<id>` filter to view one; every action available to SA works on any branch, and an action on a record uses that record's location (OQ-12). The server returns `must_pick_branch` true only when the role requires a working branch and none is chosen (FS); it is always false for SA.
5. **Cross-branch lookup exception:** any logged-in user sees other branches' available quantity for a selected item, as branch name and quantity only. No prices, costs, customers or sales. (BE s2, OVR 2)
6. Only active users and active branches can act; deactivated records keep their history. (BE s2)
7. Cost price is never returned for BA, FS or CW (not hidden in the screen, not serialised). (OVR 7, tasks.md 0.3)

8. **Warehouses behave like branches (contract 0.8.0, owner decision):** a WA controls and reads only what is in their own warehouse (stock, receipts, dispatches). Another warehouse is visible to WA, SA and CW only through the cross-location lookup (rule 5): name, kind and available quantity. A WA acting in another warehouse is 403 `wrong_branch`; reading another warehouse's receipt or dispatch is 404. CW reads all warehouses together and writes nothing. Section 4.11 lists the CW rows.

## 3. Per-person permissions (built; CR2 removes them for BA and FS)

**Superseded in part by CR2 (section A):** `manage_prices` can no longer be held by BA or FS (price ranges are SA and WA by role, M2) and `receive_stock` is removed for FS (receipt approval is SA and the receiving BA, M11), planned in B13.2 (D12). Until then the table below is what is built. Per-person `discount` stays unused.

| Permission | What it unlocks | Who can hold it | MVP effect | Source |
|---|---|---|---|---|
| Receive stock | Confirm a dispatch's arrival at a branch (full, partial, reject). | FS. BA and SA already have the right by role. | Yes, Sprint 1 Day 5 | OVR "Assumptions confirmed", OVR 15, BE s12 |
| Manage prices | Change the selling price in the price list. | Any role other than SA (SA has it by role). Any role may hold it (OQ-11). | Yes, price list is in the MVP | BE 3.7, OVR 7, DEC |
| Discount | Give a discount with a mandatory reason and recorded limit. | Any role (OQ-11). | **No MVP action** (Sprint 6). The flag is stored from the MVP and unused until Sprint 6 (OQ-11). | BE s6, s12 Day 28 |

Rules: only SA grants or revokes them; every grant and revoke is an audit event; a grant never widens branch scope; WA never needs "Receive stock" for the warehouse (a warehouse receipt is a WA/SA action by role).

## 4. Built-state action matrix (numbered rows)

### 4.1 Account and session

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 1 | Log in, log out | Y | Y | Y | Y | Login ID plus password; rate limited; every login and failure is logged. BE s11, s9 |
| 2 | Change own password | Y | Y | Y | Y | DEC C5 |
| 3 | Forced password change at first login after create or reset | Y | Y | Y | Y | DEC C5 |
| 4 | Create user, edit, activate, deactivate, suspend | Y | N | N | N | OVR 2, BE s2. Suspend = temporary, reversible; deactivate = permanent, history kept; both end sessions at once (OQ-14). The last active Super Admin cannot lose the role, be suspended or deactivated (OQ-26) |
| 5 | Reset a user's password (one-time password shown once) | Y | N | N | N | DEC C5 |
| 6 | Assign a role and a permanent branch | Y | N | N | N | BE s2 |
| 7 | Assign more than one role | Y | N | N | N | BE s2 (switching itself is Sprint 5) |
| 8 | Grant or revoke per-person permissions | Y | N | N | N | OVR 15 |
| 9 | View user list, last login, session history | Y | warehouse | own branch | N | BE s2. WA and BA see their own location only (OQ-5); BA also sees Front Staff currently working at their branch (OQ-26) |
| 10 | Pick or switch working branch | Y | N | N | Y | FS any active branch (must pick before working: `must_pick_branch`); BA and WA have a fixed location. SA is never asked; SA may optionally pick a context branch and works across all branches; actions on a record use that record's location (OQ-12). BE s2 |

### 4.2 Branches

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 11 | Create, edit, deactivate a branch | Y | N | N | N | OVR 2 |
| 12 | List active branches | Y | Y | Y | Y | FS needs it to choose; WA needs it to dispatch. FE 4.1, 4.7 |

### 4.3 Items and prices

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 13 | View and search items (name, SKU, brand, model) | Y | Y | Y | Y | FE 4.3, 4.5; BE 3.10 |
| 14 | See cost price | Y | Y | N | N | OVR 7, DEC C12b |
| 15 | Create and edit item as Draft, activate, set Discontinued, upload the one image | Y | Y | N | N | OVR 2 "WA manages items". BA/FS view only (OQ-7). Image: JPEG, PNG or WebP, at most 5 MB. Discontinued is final, no move back (OQ-20). Activation does not need a price (OQ-21). |
| 16 | Set selling price (price list, one row per SKU, no negatives) | Y | Grant | Grant | Grant | SA or anyone holding "Manage prices". WA does not get it by role. Sending `selling_price` on item create or edit without it is 403 (OQ-21). BE 3.7, DEC **CR2 (M2): SA and WA by role; no grant for BA or FS (B13.2).** |
| 17 | Set reorder level per item per location | Y | Y | N | N | DEC C13 (also via CSV) |
| 18 | Set optional bin label on a warehouse stock row | Y | Y | N | N | DEC, BE 3.8. SA and WA only (OQ-7) |
| 19 | CSV import of items and opening quantity per location (dry run, then commit) | Y | Y | N | N | BE 3.11, s12 Day 6. SA and WA only (OQ-6) |
| 20 | Opening-stock import carries unit cost, feeding average cost | Y | Y | N | N | DEC C12b. Cost visible to SA and WA only. |
| 43 | Add, rename, deactivate a brand (never deleted) | Y | Y | N | N | OQ-20 (owner, 2026-11-23). Everyone may view brands (row 13). |

Draft items cannot be received, dispatched or sold; only Active ones. (BE 3.9)

### 4.4 Stock

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 21 | View stock balances (on hand, reserved, available, quarantined) | all locations | warehouse in full; per-branch quantities only, no cost (OQ-8) | own branch | own branch | FE 4.4 "stock by location". Branch roles never see another branch's full stock. |
| 22 | Cross-branch quantity lookup for a selected item | Y | Y | Y | Y | Branch name and quantity only. BE s2 |
| 23 | Any stock change (receipt, dispatch, receiving, sale, cancel, resolution, import) | via service only | via service only | via service only | via service only | One stock service for all, with ledger and audit rows. tasks.md 0.3 |
| 24 | View stock ledger / movement history | N | N | N | N | Not an MVP screen; ledger and audit are written, history endpoints come in Sprint 5 (BE s12 Day 24). |

### 4.5 Warehouse receipt (supplier GRN)

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 25 | Record a supplier receipt (supplier name, lines, quantity, unit cost); increases warehouse on hand | Y | Y | N | N | SPEC 4.1, 4.4 "only authorised warehouse users"; FE 4.6 |
| 26 | Edit or delete a confirmed receipt | N | N | N | N | Never silently edited; correction is an adjustment or reversal (Sprint 4). BE s4 |
| 27 | List and view receipts | Y | Y | N | N | Cost shown. BA and FS never see receipts (OQ-8) |

### 4.6 Dispatch and branch receiving

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 28 | Create a dispatch to a branch (reserves quantity at the warehouse; in transit) | Y | Y | N | N | WA and SA only. BE s2, s5 |
| 29 | List dispatches and their status | all | all | to own branch | to own branch (when listing waiting items) | FE 4.7, 4.8 **CR2 (M6): FS gets 403 (B13.2).** |
| 30 | See what is waiting at a branch | Y | N | own branch | own branch | BE s12 Day 5 |
| 31 | Confirm receiving: quantity received per line, approve all, approve partially (note), or reject (reason) | Y | N | Y | Grant "Receive stock" | Destination only. The sender cannot approve receipt. Only accepted quantity is credited. OVR assumptions, BE s5 **CR2 (M11): SA and the receiving BA only; FS grant removed (B13.2).** |
| 32 | Cancel or edit a dispatch after creation | N | N | N | N | No cancel or amend in the MVP. Reserved stock is only released through the resolution paths (OQ-15) |

### 4.7 Shortfall (discrepancy) resolution (Sprint 2 Day 7)

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 33 | View open shortfalls | Y | Y | Y | N | FS may not view (OQ-9a) |
| 34 | Resolve: return to sender, confirm loss, record damage (mandatory note) | Y | Y | Y | N | Any admin role, within the locations it may act in (sender warehouse: WA; destination branch: BA; SA both); FS never. OVR 13, BE s5.6, DEC, OQ-9b |
| 35 | Resolve the same person's own recorded shortfall | Y (flagged) | Y (flagged) | Y (flagged) | N | Resolution is not an approval request; the audit event is flagged when it is the same person (OQ-9c) |

Contract 0.5.0: rows 33 to 35 are the action `shortfalls.resolve` (`GET /shortfalls/`, `POST /shortfalls/{id}/resolve/`); out of scope is 404, FS is 403. Rows 40, 41 and 45 are served by `GET /dashboard/` (adds low stock and recent activity) and `GET /activity-log/` (action `activity.view`, no cost, no before/after values).

For a warehouse-to-branch shortfall, WA acts for the sender side, BA for its own destination branch, SA for both (OQ-9b).

Effects per DEC: return to sender releases reserved; confirm loss releases reserved and reduces on hand; record damage releases reserved and reduces on hand at the sender and adds quarantined at the destination. Each writes ledger rows and an audit event.

### 4.8 Sales

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 36 | Record a sale in the active branch (price from price list, payment cash, mobile money or card) | Y | N | Y | Y | Blocked when quantity exceeds available stock at that branch. Also blocked while the item has no selling price (OQ-21; B-sales must enforce). WA: not listed in WA's menu or BE s6, so N. BE s6, FE 3 **CR2 (M12, M13): the seller enters the price inside the range (B13.7).** |
| 37 | Override price or give a discount during a sale | N | N | N | N | Not before Sprint 6 (DEC); only with a grant even then. **CR2 (M13): choosing a price inside the range is allowed; no role may go outside it.** |
| 38 | List sales for a branch | all | N | own branch | own branch, all its sales (OQ-10) | FE 4.10 **CR2: see M12, M22.** |
| 39 | Cancel a sale (reason required; reversal entry, original stays visible) | Y | N | Y (own branch) | N | OVR/BE s6, s13. Never an edit of the sale. **CR2 (M15): a numbered credit note is added (B14.14).** |
| 48 | See the cost snapshot on sale lines (`/costed-sales/`) | Y | N | N | N | Owner-approved 2026-11-24 (OQ-31). Cost is SA and WA only (row 14), but WA has no sales access (row 38), so SA only. Plain `/sales/` never carries cost. |
| 49 | Sales entry (`sales.record`, list at `/sales`) | Y | N | Y | Y | Same as rows 36, 38. FS: nav item (menu has 5). SA and BA: Home tile, because their menus already hold 5 items. Actions `sales.cancel` (row 39: SA, BA) and `items.import` (rows 19, 20: SA, WA) are listed in `/me` `permissions` (contract 0.4.2). |

### 4.9 Dashboard and activity

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 40 | Dashboard data (stock, in transit, low stock, recent activity) | all | warehouse | own branch | N (FS has no Home tab, FE s3) | Scoped to role and branch. BE s8 |
| 41 | Activity log list (filter user, branch, action, date) | Y | warehouse | own branch | N | WA warehouse activity, BA own branch activity (OQ-5) **CR2 (M21): scope by acting user (B14.1).** |
| 42 | Edit or delete an audit event or ledger row | N | N | N | N | Append-only for everyone, including SA. BE s9 |

### 4.10 Menu entries and Home links (OQ-23, owner-approved 2026-11-24)

Contract 0.5.2 (FQ-16): SA, WA and BA also get a Shortfalls Home tile (`/shortfalls`, rows 33 to 35) next to Activity.

Each entry is shown only to a role that holds the row it points to. Super Admin opens these four from Home (FE s3): the server returns them as `/me` `home_links`, separate from the max-5 `menu`, so they never take a nav slot. `/me` `can_assign_multiple_roles` is true only for SA (row 7).

| # | Action | SA | WA | BA | FS | Notes and source |
|---|---|---|---|---|---|---|
| 44 | Sell entry (`sales.record`) | Y | N | Y | Y | Same as row 36. SA: Home link (FE s3). BA, FS: existing nav item. |
| 45 | Activity entry (`activity.view`) | Y | warehouse | own branch | N | Same as row 41. SA, WA, BA: Home link "Activity" (FE s3; WA and BA see only their own location, OQ-25 decided 2026-11-24). |
| 46 | Find entry (`find.use`) | Y | Y | Y | Y | Rows 13 and 22. SA: Home link (FE s3). Others: existing nav item. |
| 47 | Receive entry (`dispatches.receive`) | Y | N | Y | Grant | Same as row 31. SA: Home link (FE s3). BA, FS: existing nav item. |
| 50 | Design system showcase (`design_system.view`, frontend `/design-system`) | Y | N | N | N | Owner decision (contract 0.7.0). Super Admin only; no menu entry or tile. Server refuses nothing itself (the page is frontend only); the action in `/auth/me/` `permissions` is what the frontend checks. |

### 4.11 Central warehouse (CW, contract 0.8.0)

The role code is `central_warehouse`. **Superseded by section A (B12.1, owner decision 2026-11-30):** it is no longer read-only. It acts in every warehouse (receipts, assignments, adjustments, warehouse page, stock reports) and never in a branch; no selling, no user management, no cost, no audit, no dashboard. The table below is the earlier read-only state and its read rows still hold. Super Admin creates and assigns it (rows 4 to 6); it has no permanent location.

| Row | Action | CW | Notes |
|---|---|---|---|
| 12 | List active branches | Y | |
| 13 | View and search items | Y | no cost (row 14 is N) |
| 21 | View stock balances and movements | all warehouses | warehouse rows only, no branches; no cost |
| 22 | Cross-location quantity lookup | Y | other branches and warehouses: name, kind, quantity |
| 27 | List and view receipts (`goods_receipts.view`) | all warehouses | read only; the same action lets SA and WA read (WA: own warehouse) |
| 29 | List dispatches and status | sent from any warehouse | read only |
| 46 | Find entry | Y | |

CW has no dashboard (row 40), no activity log (row 41), no user list (row 9) and no per-person write rights beyond what Super Admin grants through "Manage prices" (row 16). OQ-41 is answered by the owner decision of 2026-11-30: CW writes across every warehouse (section A).

Changed rows for WA (0.8.0): row 21 is the own warehouse plus branch quantities, row 27 own warehouse receipts, row 29 dispatches sent from the own warehouse.

### 4.12 The real menu and Home links per role (X13.1, verified 2026-12-01)

Read from `GET /auth/me/` for each role by `tests/test_x13_menus.py` (the test pins this table; change both together). `menu` is at most 5 entries; `home_links` are Home tiles.

| Role | Menu (nav, in order) | Home links |
|---|---|---|
| Super Admin | Home, Items, Warehouse, Branches, Users | Activity, Shortfalls, Sell, Find, Receive, Sales, Categories |
| Warehouse Admin | Home, Items, Receive stock, Dispatch, Find | Activity, Shortfalls, Categories |
| Branch Admin | Home, Sell, Find, Stock, Receive | Activity, Shortfalls, Sales |
| Front Staff | Sell, Find, Stock, Receive, Sales | none |
| central_warehouse | Stock, Receipts, Dispatch, Find | none |

Gaps against the CR9 navigation (each is an open question in `tasks.md`, not built here):

1. No role has a **Customers** entry (`customers.view` is held by SA, WA, BA, FS since B13.18; the screens are B14.18, F14.12 to F14.14). The menus of SA, WA, BA and FS are full (5), so it must be a Home tile or replace an entry.
2. No **Warehouse page** entry for WA, BA or CW (`warehouse.view`, M6; endpoint B13.14, screen F14.7). SA's Warehouse entry exists.
3. Front Staff see **Receive** but hold only `dispatches.waiting` (M11 removed approval): the screen can only list.
4. WA and CW have no **Stock adjustment**, **Assign to branches** or **Transfer** entry yet (B13.10 to B13.12 are endpoints only; F14.8, F14.11, F14.4).
5. BA has no **Assign to another branch** entry (`transfers.branch_to_branch`, F14.4).

## 5. Self-approval rules

1. SA may approve their own requests; every self-approval is flagged in the audit trail. (OVR 3, BE s2)
2. Every other role cannot approve their own request. (OVR 3)
3. MVP application: the user who created a dispatch cannot confirm its receipt, unless SA (flagged). The sender cannot approve receipt (BE s5, SPEC 6.2).
4. Approval-type flows (adjustments Sprint 4, branch access requests Sprint 5) reuse the same rule.
5. The person who recorded a shortfall may resolve it if an admin role; the audit event is flagged (OQ-9c).

## 6. Shortfall resolution authority (summary)

Only the admin roles (SA, WA, BA) resolve shortfalls, within the branches they may act in, with a mandatory note, through the stock service. FS can never resolve. Basic paths: return to sender, confirm loss, record damage. "Other authorised disposition" arrives with Sprint 4. (OVR 13, BE s5.6, s13 MVP)

## 7. Later-sprint actions (not built now)

Moved into Sprint 3 by the change requests and now rows of section A: branch-to-branch transfers (M10), price ranges and change requests (M2, M18 to M20), reports (M16, M17), receipts (M14), adjustments (M8). Still later, with their own rows when scheduled (see `tasks.md`): branch-level adjustments and reversals with approval and the notification centre (Sprint 4); temporary branch access requests and approval, Super Admin-only multi-role assignment and role switching (Sprint 5); split payments, daily close, partial returns and refunds (Sprint 6); price history and activity history screens, role dashboards (Sprint 7); extended reports (Sprint 8); website API keys (Sprint 10); grading and supplier records (Sprint 11).

## 8. Decided and open points

OQ-4 to OQ-19 were approved by the owner on 2026-11-23 and are folded into the cells above (IDs immutable, OQ-4; user list and activity log scope, OQ-5; CSV import, OQ-6; item management, OQ-7; WA stock view, OQ-8; shortfalls, OQ-9; FS sales list, OQ-10; Manage prices and Discount holders, OQ-11; SA context branch, OQ-12; login limits 5 per 15 minutes, 10-character passwords, 72-hour one-time password, OQ-13; suspend vs deactivate, OQ-14; no dispatch cancel in the MVP, OQ-15).

OQ-20 (brand management by SA and WA, 5 MB JPEG/PNG/WebP image, Discontinued final, dashboard fields as in the contract) and OQ-21 (only SA or a Manage prices holder sends `selling_price`; activation needs no price; sale blocked until a price exists) were approved by the owner on 2026-11-23 (contract v0.1.1). Contract v0.1.1 also limits `GET /working-branch/` to FS and SA (row 10) and serves cost only through SA/WA operations (row 14).

Still **OPEN**: OQ-22 (when an account is `pending_activation`).

## C. Online store (CR17, BST1.1)

New role **Website Admin** (`website_admin`, WSA): `shop.*` actions and its own notifications only. No stock, cost, price, user, transfer, POS or audit action and no location, so every inventory operation answers it 403. Super Admin holds every `shop.*` action. Branch Admin and Front Staff hold only `shop.orders.fulfil`, for their own branch (working branch for Front Staff). Warehouse Admin and `central_warehouse` hold none. Source: docs/STOREFRONT_PLAN.md sections 5.1 and 7. The role assignment rules are the same as for other roles: only a Super Admin creates a Website Admin, with no location and no per-person permission. Status: **Encoded** (BST1.1); the endpoints behind the actions are later CR17 rows. Defaults for the owner to confirm: see OQ-BST1-1.

| # | Action | SA | WSA | BA | FS | WA | CW | Code |
|---|---|---|---|---|---|---|---|---|
| S1 | Store content: banners, pages, collections | Y | Y | N | N | N | N | `shop.content.manage` |
| S2 | Publish items online, online item fields | Y | Y | N | N | N | N | `shop.catalogue.publish` |
| S3 | View online orders, all branches | Y | Y | N | N | N | N | `shop.orders.view` |
| S4 | Cancel and refund online orders | Y | Y | N | N | N | N | `shop.orders.manage` |
| S5 | Fulfil pickup orders (code, ready, collected, refuse) | Y | N | own branch | own working branch | N | N | `shop.orders.fulfil` |
| S6 | Online reports | Y | Y | N | N | N | N | `shop.reports.view` |
| S7 | Store settings (global and per branch, BST1.3) | Y | Y | N | N | N | N | `shop.settings.manage` |


## D. Services module (CR16, BSV1.1)

Source: docs/SERVICES_MODULE_PLAN.md section 6. The module is hidden behind `SERVICES_ENABLED` (default off): while it is off every services operation except the settings read answers 404. Branch rules: Branch Admin and Front Staff act in their own branch only (Front Staff the working branch); Super Admin and Warehouse Admin in every branch; a record in another branch is 404. `central_warehouse` and Website Admin hold none. Status: **Encoded** from BSV1.1; later steps (quotes, payments, parts, vendors, cost serializers, BSV1.4 to BSV1.7 and Release B) add their own rows here. Questions for the owner: see tasks.md OQ-BSV1-1 to OQ-BSV1-5.

| # | Action | SA | WA | BA | FS | CW | WSA | Code |
|---|---|---|---|---|---|---|---|---|
| V1 | Read customers, service types, jobs, settings | Y | Y | own branch | own working branch | N | N | `services.view` |
| V2 | Create customers and jobs; edit a job; move a job through its states (which transitions each role may take is in the state machine, plan section 4) | Y | Y | own branch | own working branch | N | N | `services.manage` |
| V3 | Assign or change the provider (technician or vendor) of a job | Y | Y | own branch | N | N | N | `services.assign` |
| V4 | Create and edit service types | Y | Y | N | N | N | N | `services.catalog.manage` |
| V5 | Change Services settings (tolerance, tax, deposit, verbal threshold, abandoned days) | Y | N | N | N | N | N | `services.settings.manage` |
| V6 | Read a job's audit trail (its events, quotes and part postings; metadata only) | Y | Y | own branch | N | N | N | `services.view` and `activity.view` |
| V7 | See a job's parts cost, vendor fees and margin (`cost` on the job, `unit_cost` and `line_cost` on a part); the job cost lines (`other_costs`) are SA and WA only | Y | Y | own branch (no `other_costs`) | N | N | N | role-gated serializers, no separate action (decision 11, plan 3.8) |
| V8 | Write quote revisions, issue them, record or decline the customer's approval; issue and return parts from stock to a job | Y | Y | own branch | own working branch | N | N | `services.manage` |
| V9 | Write off the rest of an issued part (reason required) | Y | Y | own branch | N | N | N | `services.manage` plus the admin roles of the state machine |
