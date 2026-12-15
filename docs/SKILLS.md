# SKILLS.md: Technical Reference for the Inventory & Warehouse System

> **Document set.** [README](README.md) · [1 Overview and Sprints](1-Overview-and-Sprints.md) · [2 Frontend](2-Frontend-Requirements.md) · [3 Backend](3-Backend-Requirements.md) · [4 DevOps](4-DevOps-Requirements.md) · `tasks.md` (workspace root) · [SKILLS](SKILLS.md) · [Gaps and actions](PROJECT_GAPS_AND_ACTIONS.md). Background only: [5 Detailed Requirements](5-Detailed-Requirements.md), [6 Functional Workflow Specification](6-Functional-Workflow-Specification.md).
>
> Section references such as "BE s3.8" use the abbreviations in Appendix C.
>
> **Revised for change requests CR1 to CR9.** The change requests win over any older text here. Built or planned status and task IDs live in `tasks.md` (workspace root); decisions D1 to D22 are listed there and pointed to in the decision log below. "Built" means verified by the audit; everything else is planned.

## Project Overview

**Purpose:** A web system for Payless4Laptops that tracks inventory across one central warehouse and several branches, records stock movements and sales, and controls who can see and do what.

**Business Objectives:**
- Know exactly how much of each item is at the warehouse and at each branch
- Move stock from the warehouse to branches, and later between branches, with a clear trail and handling of shortfalls
- Record sales so stock reduces automatically
- Give every action an owner, a time and a branch
- Show stock on the company website through a read-only public API that returns the maximum (list) price only (planned, B14.17; keys and caching Sprint 10)

**Main modules:**
- accounts, roles - Users, login IDs, roles, default workspace
- branches, branch_access - Locations, permanent branch, temporary access requests and switch log
- inventory - Items (SKU), user-defined categories and attributes, prices (ranges and branch overrides planned), stock balances
- warehouse - Goods receipts (GRN) built; warehouse summary, assignments and adjustments planned (supplier records Sprint 11)
- transfers - Dispatches and branch-to-branch transfers, receiving decisions, discrepancies
- sales - Sales, payments, cancellations built; customers, receipts, credit notes and share links planned
- stock_ledger - The append-only record of every stock movement
- approvals - Approval requests and decisions
- notifications - The single in-app notification system (planned, B12.9)
- reports - Dashboards built; sales and stock reports, schedules and stored files planned (B14.15, B14.16, B15.3)
- audit - The append-only audit trail

**Intended users:**
- **Super Admin (SA):** everything, in every branch; the only role that manages users and roles; may approve own requests (flagged).
- **Warehouse Admin (WA):** manages categories, attributes and items; sets price ranges and branch overrides (by role, no grant needed); warehouse intake, adjustments and assignment to branches; approves or rejects price change requests; stock reports for all branches and the warehouse; sees cost and warehouse-user audit events. Does not sell, approve receipts or see sales reports.
- **Branch Admin (BA):** runs one branch: sells, approves or rejects receipts for the own branch, assigns the own branch's stock to another branch, voids own-branch sales, submits price change requests, sees own-branch sales and stock reports and own-branch users' audit events, and the own branch's effective price range only. No cost, no warehouse page except own-branch assignments.
- **Front Staff (FS):** picks a branch after login, sells there at a price inside the range, downloads or shares own-branch receipts, finds items. No warehouse access, no receipt approval, no reports, no audit access, no cost, sees only the own branch's effective range.
- The final matrix (CR2) is in `design/PERMISSION_TABLE.md` (revision awaiting owner approval). A fifth role: `central_warehouse` is the all-warehouses role (owner decision 2026-11-30): not read-only, it has Super-Admin-level view and management of every warehouse, but no selling and no user management; exact action list is a default to confirm (B12.1, D10).

## Technology Stack

| Layer | Choice | Status |
|---|---|---|
| Backend | Python with Django and Django REST Framework | Approved |
| Database | PostgreSQL | Approved |
| Frontend | React | Approved |
| Frontend tooling | TypeScript, Vite, React Router, TanStack Query, react-hook-form with zod | Proposed |
| Styling and icons | Tailwind CSS with the design tokens in FE s2; Lucide icons | Proposed (Tailwind); Approved (Lucide) |
| API style | REST over JSON, versioned URLs, session-based login | Approved |
| API contract | OpenAPI document, published by the backend first | Approved (OVR s3); generator drf-spectacular [P] |
| Tests | pytest with pytest-django and factory-boy; Vitest, React Testing Library, Playwright, axe | Proposed |
| Quality tools | ruff, mypy or django-stubs, bandit, pip-audit; ESLint, Prettier, npm audit | Proposed |
| Hosting, domains, object storage | Not chosen | Open (DEVOPS s12, step O1.1; GAP-H01) |
| Error monitoring | Sentry on both sides | Proposed (BE s11 requires "error monitoring"; DEVOPS s8) |

## System Architecture

**Two repositories, one contract.** `eqp4l-backend` (Django) and `p4linventory-frontend` (React) are built and deployed separately. The OpenAPI document is the only link.

```
Browser (React)  --HTTPS, session cookie, JSON-->  Django REST API  -->  PostgreSQL
      |                                               |  |  |
      |  generated types and mocks                    |  |  +-- object storage (images, documents) [P]
      +----------- OpenAPI contract <-----------------+  +----- scheduled jobs (reminders, backups) [P]
```

**Component responsibilities:**
- **Frontend:** Shows what the API allows, reports what the API rejects. Never decides a business rule and never duplicates one. Menus and buttons are built from the user's permissions returned by the API. Item forms are built from field definitions returned by the API.
- **Backend:** Enforces every rule: permissions, branch scope, stock validation, approvals, audit. Returns data and plain-language errors that name the field at fault. Never depends on how screens look.
- **Stock service:** One service performs every stock change, inside a database transaction with row-level locks, and writes the ledger entry in the same transaction. No other code touches balances.
- **Audit service:** Writes append-only audit events for every important action.

## Coding Standards

**Backend (Django):**
- One Django app per module. Business rules live in service functions, not in views, serializers or models' `save()`.
- Views are thin: authenticate, check permission, call a service, return a serializer.
- Names: `snake_case` for Python, `PascalCase` for classes, plural nouns for URL collections, singular for model names.
- Use a custom user model from the first migration.
- Never write raw SQL for business logic. Use the ORM, with `select_for_update()` for stock rows.
- Every public function that changes data has a docstring naming the rule it enforces and the audit event it writes.

**Frontend (React with TypeScript):**
- Feature folders by screen group (`sell`, `receiving`, `items`, `users`). Shared UI components in one place (UI kit).
- Typed API client generated from the OpenAPI document. Do not hand-write request types.
- One component per task screen. One primary button per screen.
- No business logic in components. If you are about to write "if the role is X then...", stop: the API must tell the screen what is allowed.
- Every icon has a visible text label.

## Database Standards

- **Custom user model** with a unique, immutable login ID.
- **Roles** by many-to-many assignment or a dedicated user-role model. **Permanent branch** stored separately from **temporary branch access grants**.
- **Append-only tables.** The stock ledger and the audit trail accept inserts only. No application role can update or delete them. Corrections are new rows linked to the original.
- **No deleting history.** Items with transactions are Discontinued, not deleted. Deactivated users and branches keep their records. Images with history are hidden, not deleted.
- **Transactions and locks.** Every multi-step stock operation runs in one transaction with row-level locking. Duplicate submissions are blocked with idempotency keys or unique operation references.
- **No negative stock** unless an explicit exception policy exists.
- **Timestamps** are timezone-aware, stored in UTC and shown as Africa/Accra. Storing in UTC is proposed.
- **Audit fields** on editable records: created by, created at, last changed by, last changed at.
- **Money** is a fixed-point decimal in GHS with two decimal places. Never floating point.
- **Quantities** are positive whole numbers unless the unit of measure allows decimals.
- **Migrations** are committed with the code and never edited after they are applied anywhere. Add a new migration instead.
- **Keys.** Internal primary key type and public reference formats for SKU, GRN, transfer, sale, receipt and request numbers are open. Only SA-0001 and USR-0001 are given as examples.
- **Stock buckets** (on hand, reserved, in transit, quarantined or damaged, available) are named in BE s3.8, and posted to the ledger as in SPEC s11.2 (decided): dispatch moves quantity from available to reserved at the sender and marks it in transit; receipt clears the reservation and credits the destination's on hand with the approved quantity only. Available equals on hand minus reserved. How the buckets are stored is set in the ERD.
- **Ready for per-unit tracking later (GAP-C02, decided).** Stock stays at SKU-and-location level. Every stock ledger row carries a stable source reference and line ID, so a unit reference can be added later as a new optional link. No unit, barcode or serial tables are built now.
- **Entity relationships.** No ERD exists. The ERD is a Sprint 1 Day 1 deliverable and must be approved before migrations are written.
- **Retention and deletion** of personal data, logs and backups: open.

## Authentication and Authorization

**Login.** Users sign in with their login ID and password. Super Admins use SA-0001 style IDs. All other users use USR-0001 style IDs. IDs are system-generated, never changed and never reused.

**Accounts.** Create, edit, activate, deactivate and suspend accounts. Reset credentials. View last login, session history and activity. Deactivation keeps history.

**Roles.** Super Admin, Warehouse Admin, Branch Admin, Front Staff. One account per person. Only Super Admins can assign more than one role to a user.

**Branch rules.**
- Front staff choose a working branch after login. Every request then uses that branch. They can switch during the day and each switch is logged.
- Other users have one permanent branch. Working at another branch needs an approved request with a reason, approved by the destination Branch Admin or a Super Admin.
- Combined roles: a user with more than one role switches between them. Switching changes the whole view (menu, home dashboard, screens) to the selected role, the server applies only that role's permissions, and each switch is logged.
- Per-person permissions: built today as Receive stock, Manage prices and discount, granted by a Super Admin. Under CR2 and D12 the Manage prices grant is removed for BA and FS (price ranges belong to SA and WA by role) and the Receive stock grant is removed for FS (receipt approval is SA and the receiving BA); planned in B13.2.
- Cross-branch stock lookup: any logged-in user may see other branches' quantity for an item, branch name and quantity only. This is an explicit exception to branch isolation.

**Enforcement.** Every protected action is checked on the server against role, active branch and any approved access. Use permission classes plus service-layer checks for critical operations.

**Approvals.** A requester cannot approve their own request. A Super Admin can, and each self-approval is flagged in the audit trail.

## Business Rules

Only rules approved in the current documents are listed as approved. Anything marked open is not implemented until the owner answers.

**Locations and branches**
- One central warehouse and multiple branches. Each location holds its own stock balances.
- Branches can be activated and deactivated. Deactivation keeps history.
- Warehouse-to-branch assignment is restricted to Warehouse Admin and Super Admin (CR2). Branch-to-branch assignment is Super Admin, or Branch Admin for the own branch's stock only (planned, B13.12).

**Items**
- Categories and their attributes are user-defined data (CR1): no hard-coded or seeded categories, a fresh system is empty, Super Admin and Warehouse Admin create, rename, reorder and deactivate categories and define attributes (label, unit, type, required, options, searchable, show in list, help text); brand, type, model and specifications are ordinary attributes. Built: categories, attributes and JSONB values; planned cleanup of the legacy seed, `catalog.py`, `key_specs` and the required brand (B11.3, B12.2, B14.3). Barcodes are out of scope.
- Item status is Draft, Active or Discontinued. Only Active items can be received, assigned or sold.
- An item needs at least one image to become Active (built, one image; several pictures are planned P2, B15.9).
- Items with transaction history cannot be deleted. Edits are audited with before and after values. Duplicate warnings fire on matching SKU or near-identical name and model.
- Stock is a quantity per SKU at each location. Individual pieces are not tracked.

**Pricing**
- Every price record is a range: the **maximum is the list price** (no separate price field), the minimum is the lowest a seller may charge, 0 < min <= max. A base range applies to all branches; Super Admin and Warehouse Admin may add branch overrides (reason required). Effective price = override else base, used everywhere. Built today is a single `selling_price`; the range model is planned (B12.7, B12.8).
- BA and FS see only the effective range of their own selling branch; another branch is shown as its maximum only. The public API returns the maximum only, never the minimum.
- Price changes are audited. Price history screens and the below-cost warning are Sprint 7.
- Cost is recorded at warehouse receipt. Average cost is used for valuation and margin.

**Warehouse receiving**
- A receipt records supplier, items, quantities and cost, and gets a unique reference. Balance and ledger entries commit together. Duplicate submission is blocked. Receipts are never silently edited.

**Transfers**
- Warehouse Admin and Super Admin assign warehouse stock to one or more branches (several in one atomic action is planned, B13.10). Super Admin, or Branch Admin for own-branch stock, starts a branch-to-branch transfer (planned, B13.12).
- The system validates available stock and reserves it. It shows as in transit. In-transit stock cannot be sold by the sender or the receiver.
- The destination enters the quantity that arrived and chooses approve all, approve partially with a note, or reject with a reason. Only approved quantities are credited. The sender cannot approve receipt.
- At a branch, receiving (approve or reject) is done by Super Admin or the receiving Branch Admin. Front staff and Warehouse Admin cannot (CR2, D12). Built today: front staff can through a per-person grant, removed in B13.2.
- **Rejection (CR3):** stock stays with the sender until the receiving Branch Admin approves; a rejection returns it to the sender automatically (the warehouse for warehouse-to-branch, the sending branch for branch-to-branch), reason required, status Rejected, audit-logged. Planned (B13.1); built today the rejected quantity stays reserved as an open shortfall until a person resolves it.
- A short quantity on a partial receipt stays linked to the transfer as a discrepancy until resolved by return to sender, confirmed loss or recorded damage (D13). Any admin role (Super Admin, Warehouse Admin, Branch Admin) may resolve it within its allowed branches; front staff cannot. Built for dispatches; extended to branch transfers with B13.12.
- Transfers not confirmed within a set time (suggested 48 hours) trigger a reminder and appear as overdue.

**Sales**
- Sales are recorded in the branch the user is working in. The system blocks a sale when any quantity exceeds stock available at that branch.
- The seller enters an actual price per line, prefilled with the maximum; the server rejects any line outside the branch's effective [min, max] inclusive, for every role including Super Admin; sale lines snapshot maximum, minimum, actual price and discount (CR8). Planned (B13.7, B13.8); built today the price comes from the price list and cannot be sent.
- Customer name and contact are required on every sale, email optional (CR5a, planned B13.9); stored under Ghana DPA 2012 rules with consent wording (D17).
- Every sale gets an e-receipt (CR5b, planned): sequential immutable number, PDF download, share by email and by an expiring revocable secure link; the receipt never shows the minimum price or a discount against the range. Completed sales are never edited; void or reverse (SA, BA own branch, reason) issues a numbered credit note.
- Payment methods: cash, mobile money, card built; split payments Sprint 6.
- Sale confirmation, stock deduction, ledger entry and audit event succeed or fail together.
- Completed sales are never edited. Cancel (void), refund and exchange use reversal workflows linked to the original sale. Super Admin and Branch Admin (own branch) may cancel with a reason (built; credit note planned).
- Daily close: each branch reconciles cash and mobile money totals with recorded sales; variances are logged (Sprint 6).

**Adjustments and reversals**
- Adjustment types: damaged, expired, count variance, found stock, entry correction, restockable return. Every adjustment has a mandatory reason and approval where policy requires.
- A reversal is a separate compensating movement linked to the original, which stays visible.

**Warehouse module (CR7, planned unless noted).** Warehouse page per item (total, unassigned, in transit, assigned) with attribute filters and low and zero flags for SA and WA; BA sees only own-branch assignments; FS none. Intake by SA and WA creates unassigned stock (built as a goods receipt). Assignment to branches, over-assignment blocked, stock stays with the warehouse until the receiving BA approves; rejected stock returns to unassigned. Adjustments (damage, loss, found, count) need a reason and are append-only. Quantity-based, no serial numbers (D9).

**Reports (CR5c, planned).** Sales report (SA all branches, BA own branch) and stock report (SA and WA all branches plus warehouse, BA own branch); FS none, WA no sales report. Scheduled daily, weekly and monthly in Africa/Accra with downloadable history, plus on-demand ranges; PDF and CSV, XLSX optional; immutable, audited.

**Notifications.** One in-app system first, optional email on top, no second mechanism (D14, planned B12.9). Events: assignments and decisions, rejections, price change requests and report failures now; low stock, overdue transfers and pending approvals later. Notifications never grant permissions or approve anything.

**Audit (CR4).** Read-only for everyone including Super Admin; Front Staff have no access (403 on every audit endpoint, no menu, page, widget or export); Branch Admin sees events by users of the own branch; Warehouse Admin events by warehouse users; Super Admin everything with filters for role or job type, date range, branch, action type and user, scoped in the backend query (planned B14.1; built today the scope is by event location). Required events include category, attribute, item, price and range changes, intake, adjustment, assignment, receipt and rejection, sale entered against list price and blocked out-of-range attempts, receipt download and share, report generation and download, price change requests and user changes; no customer contact details or cost in before and after values. Each event records user ID, role and workspace, active branch, action, reference, previous and new values, timestamp and IP or device. Events include logins, failed logins, logouts, account and role changes, branch access and switches, receipts, dispatches, receiving decisions, transfers, sales, cancellations, refunds, exchanges, role switches, shortfall resolutions, adjustments, approvals, exports and sensitive admin changes.

**Public API.** Read-only catalogue: search and filter by category and searchable attributes, availability, branch price. It returns the maximum (list) price only, never the minimum, and exposes no costs, customers or sales data. Planned B14.17 (throttled, unauthenticated); hashed API keys, rate limits, product detail and caching Sprint 10.

## Workflow Implementation Standards

**Status vocabularies** (use these exact words in the database, API and screens).

| Object | Statuses | Source |
|---|---|---|
| Item | Draft, Active, Discontinued | BE s3.2 |
| Transfer | Draft, Dispatched, In transit, Partially received, Completed, Rejected, Under investigation | SPEC s5.4, decided (no separate "pending") |
| Branch access request | Pending, Approved, Rejected, Expired, Revoked | SPEC s3.3 |
| Sale | Completed, Cancelled, Refunded, Exchanged | Decided (replaces SPEC s7.1; "Voided" is not used) |
| Account | Active, Pending activation, Suspended, Deactivated | Proposed from SPEC s2.1, s2.5 |

**Rules for every workflow:**
1. Define the starting point, who starts it, the permission required, the preconditions, the main path, the decisions, the rejection path, the error path, the notifications, the data changes, the final state and the audit event before writing code.
2. Status changes happen only through service functions that check the allowed transitions.
3. A process that changes stock, writes a ledger entry and writes an audit event does all three in one transaction.
4. Approval workflows record requester, approver, decision, reason and time. The requester cannot approve their own request, except a Super Admin, which is flagged.
5. Rejections keep the original data visible and record a reason. Nothing is deleted.
6. Reversals and corrections create new linked records. Never edit a confirmed transaction.
7. Every state-changing request is safe to retry. Send and honour an idempotency key.
8. Notifications are side effects. A failed notification never rolls back a stock change. They never grant permission.
9. Every workflow has a documented failure case: what the user sees and what state the data is left in.

## API Development Standards

- **Contract first.** The backend publishes the OpenAPI document on Sprint 1 Day 1 and keeps it current. The frontend builds on it with mock responses. Changing the contract: propose, agree with the owner, update the contract file, then adjust both sides. Breaking changes only at a sprint boundary.
- **Versioned URLs.** Pattern `/api/v1/<plural-noun>/`.
- **Methods.** GET reads and never changes data. POST creates or performs an action. PATCH changes part of a record. DELETE is rarely used because history is kept.
- **Session login.** Authenticate by session cookie.
- **Lists are paginated.**
- **One error format** with plain-language messages naming the field at fault.
- **Validation.** Every request is validated by the backend. Never trust the client for permissions, prices, branch or quantities.
- **Permissions.** Each endpoint declares the permission it needs. The response never includes data the user may not see (for example cost).
- **Field definitions.** The API returns the field definitions for each item category so forms are built from them.
- **Idempotency.** State-changing endpoints for receipts, dispatches, transfers and sales accept an idempotency key.
- **Performance.** Search and the product list respond in about two seconds under normal load.
- **Website API.** Separate, read-only, API key and rate limits, no costs, customers or sales data.

## Security Standards

All of these are approved unless marked proposed.

- **Passwords** are hashed. Use a modern algorithm such as Argon2.
- **Sessions** are secure and expire. Cookies are secure and HTTP-only. HTTPS everywhere.
- **Rate limiting** on login. Failed and successful logins are logged.
- **Server-side permission checks** on every protected action. Never rely on the frontend.
- **Input.** Validate type, length and range on every field. Use the ORM and parameterised queries. Escape output (React does this by default; never use `dangerouslySetInnerHTML` with user data). Validate uploaded file type and size on the server, and do not trust the file name.
- **Secrets** never go in code or git. They live in environment variables or the host's secret store. `.env` is git-ignored.
- **Sensitive data.** Cost is visible only to Super Admin and Warehouse Admin. Cross-branch lookup shows branch name and quantity only. The website API shows no costs, customers or sales.
- **Personal data.** Customer name and phone, staff details and IP addresses: protect and limit. Retention rules: open.
- **Audit.** Audit trail and ledger are append-only. Exports are audited.
- **Dependencies.** Pin versions, scan for known problems before every release, update one dependency at a time.
- **Unauthorised operations.** A user must never be able to: act outside their role, see another branch's data (except the lookup), approve their own request (except Super Admin, flagged), edit the ledger or audit trail, or change cost or price without permission.

## Testing Standards

**Required areas:** role permissions, branch isolation (with the cross-branch lookup exception), partial receiving, transfer discrepancies, stock concurrency, reversals, audit immutability.

**Test types:**
- **Unit tests** for service functions: stock service, ID generator, validation rules, price and cost calculations.
- **Integration tests** for each API endpoint: allowed role succeeds, every other role is refused, wrong branch is refused, bad input returns the standard error.
- **Workflow tests** for each complete flow: receive, dispatch, branch receive (all, partial, reject), discrepancy resolution, sale, cancel, adjustment, access request. Check balances, ledger rows and audit events after each.
- **Permission tests** as a matrix: every role against every protected endpoint. The matrix comes from the approved permission table.
- **Concurrency tests:** two simultaneous sales or dispatches of the last unit. Exactly one succeeds.
- **Regression tests:** the full suite runs on every pull request. A bug fix includes a test that failed before the fix.
- **Frontend:** component tests for the item form and validation, lists and filters, the sell flow and the receiving flow; end-to-end smoke test against staging; UI checks for 360 px width, labelled icons and keyboard-only use.
- **Acceptance tests:** measurable pass or fail scripts for each release.

## Development Rules for AI Agents

These are mandatory.

1. **Check the development gate.** Read tasks.md rule 0.7 and the status of the critical gaps in PROJECT_GAPS_AND_ACTIONS.md. If development is not authorised, write no application code.
2. **Inspect before changing.** Always read the existing code and the files you will touch before modifying them.
3. **Read the requirements.** Before implementing a feature, read the relevant sections of the requirements documents (files 1 to 4), this file, and the matching step in tasks.md.
4. **Never invent business rules.** If a rule is missing, vague or tagged open, stop, add a line under "Open questions" in tasks.md, and ask the owner.
5. **Flag incomplete requirements before implementing**, not halfway through.
6. **Never bypass permissions.** No shortcut, backdoor, debug switch or temporary override that skips a permission, branch or approval check.
7. **Never duplicate existing functionality** without writing down why. Reuse the stock service, the audit service and the shared UI components.
8. **Never make unrelated changes.** One purpose per branch and pull request.
9. **Never remove existing functionality** without the owner's authorisation.
10. **Keep modules consistent** with the approved architecture. A new app, table or endpoint that is not in the plan needs approval.
11. **Update documentation** whenever a change alters documented behaviour: requirements, workflows, API contract, this file.
12. **Test affected workflows** after every change, and run the repo's single check command.
13. **Never claim a feature is complete without evidence:** passing tests, the check command output, and for screens a look at the running page.
14. **Respect the two repositories.** Backend work only in `eqp4l-backend`. Frontend work only in `p4linventory-frontend`. Never edit one while in the other.
15. **Follow the git rules** in tasks.md section 1: identity, branches, one commit per step, pull requests, no force pushes. Fixes, patches and updates follow section 1.7. _(Applied in the end-of-day cycle (owner))_
16. **Do not install or add dependencies** that are not vetted. Record every install in Appendix A.
17. **Never expose or log secrets, passwords or personal data.**
18. **Stop and ask** if any of these happens: a rule seems wrong, two documents disagree, a task needs data or access you do not have, a step would delete data, or a change would affect production.

## Project Completion Standards

**A feature is done only when all of these are true:**
1. It matches a written requirement and no unresolved open decision applies.
2. The backend enforces every rule, and the frontend only shows and reports.
3. Tests exist for the happy path, each rejection path, each permission, and each failure path. They were run and passed, and the real output is recorded.
4. The repo's single check command is green (lint, type check, security scan, tests, build).
5. It writes the right ledger and audit entries where relevant.
6. Documentation is updated: requirements, workflow, API contract, this file, tasks.md ticks.
7. For screens: works at 360 px, tap targets at least 44 px, every icon labelled, keyboard use works, status not shown by colour alone.
8. The change went through a pull request, was merged by the rules in tasks.md section 1, and the step was ticked in the same pull request.

## Appendix A: Install register

One register per repository. Record every tool, package and skill installed. Nothing is installed without vetting (tasks.md 2.1). T.0 passed (pip in python:3.12-slim and npm on host both installed a test package).

| Date | Repo | Name | Version | Purpose | Vetted by | Notes |
|---|---|---|---|---|---|---|
| 2026-11-30 | backend | (none) | - | Sprint 3 Day 12 steps B11.3, B12.2 to B12.7, X12.1 | backend-dev | No package or tool installed. B12.4 uses `django.contrib.postgres.indexes.GinIndex` (part of the pinned Django, no extension needed for `jsonb_path_ops`); X12.1 uses the standard library `hashlib`. |
| 2026-12-01 | backend | (none) | - | Sprint 3 Day 13 steps B12.1, B13.1 to B13.12, B13.16 to B13.21, B13.3 to B13.5, B14.21, X13.1 | backend-dev | No package or tool installed. B13.3 uses the throttling classes that ship with djangorestframework and the default Django cache; no Redis or other dependency. |
| 2026-12-05 | backend | (none) | - | Sprint 3 Day 15 steps B15.2 to B15.5, B15.7 to B15.10, X14.2, X15.1, X15.2 and the receipt PDF redesign | backend-dev | No package or tool installed. The receipt PDF uses Pillow (already a runtime pin, used for item images) to shrink the logo; e-mail uses Django's own mail backends (no provider package); report history and the retention command use the Django ORM and PostgreSQL advisory locks. The email provider and sending domain stay an owner decision (OQ-56). |
| 2026-12-04 | backend | reportlab | 5.1.3 | receipt and report PDFs (B14.13, B14.15, B14.16; O3.10, D16) | backend-dev (owner approved 2026-12-04) | PyPI, checked on PyPI/package metadata: BSD licence, pure Python wheel (no system packages; the optional C accelerator is not used), requires pillow (already pinned, 13.0.0) and charset-normalizer 3.5.3 (new, pure transitive). Pinned with hashes in requirements.txt (runtime image); pip-audit run in scripts/check.sh. 5,000-row report PDF about 3.6 s (tests/test_report_render.py). |
| 2026-12-04 | backend | XlsxWriter | 3.3.5 | report XLSX export (B14.15, B14.16; O3.10) | backend-dev (owner approved 2026-12-04) | PyPI: BSD-2-Clause, pure Python, no dependencies, write-only (no parser, so no untrusted-file attack surface). Pinned with hashes. 5,000 rows about 0.3 s. Text is always written as strings (formula injection closed). |
| 2026-12-07 | backend | gitleaks | v8.30.1 | secret scanning in CI, pre-commit and on demand (O4.1) | backend-dev | MIT, official image `zricethezav/gitleaks` pinned by digest `sha256:c00b6bd0...bb7f` (CI) and official pre-commit hook repo `gitleaks/gitleaks` rev v8.30.1; version confirmed with `gitleaks version` and GitHub releases. Seeded fake AWS key in a throwaway repo aborted the pre-commit hook (exit 1). Full history scan clean with `.gitleaks.toml` (6 test-fixture password hits allowlisted under tests/ only). |
| 2026-12-07 | backend | pre-commit | 4.7.0 | runs the hooks locally (O4.1) | backend-dev | PyPI, `pip index versions` shows 4.7.0 latest; installed in a scratch venv outside the repo for verification only; developers install it with `scripts/dev.ps1 hooks`. Not added to requirements-dev (host tool, not an image dependency). |
| 2026-12-07 | backend | docker base images | python:3.12-slim, postgres:18 | digest pinning (O4.2) | backend-dev | Digests read with `docker inspect` after `docker pull`; python `sha256:5b5fe805...5016`, postgres `sha256:64c8b0d3...9328`. No new packages. |
| 2026-12-04 | backend | charset-normalizer | 3.5.3 | transitive of reportlab (now also a runtime pin) | backend-dev | Already pinned in requirements-dev.txt (via requests); now in requirements.txt too. |
| - | backend | pip-tools | 7.7.0 | pinned requirements (compile with hashes) (T.5) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | Django | 5.2.19 | web framework, 5.2 LTS, custom user model later (T.6) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | djangorestframework | 3.18.3 | REST API (T.6) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | drf-spectacular | 0.30.0 | generates the OpenAPI contract (T.7) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | psycopg-binary | 3.3.9 | PostgreSQL driver (psycopg 3) (T.8) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | django-environ | 0.14.0 | env-driven settings (T.8) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | argon2-cffi | 25.1.0 | Argon2 password hashing (T.9) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | django-cors-headers | 4.9.0 | CORS for the frontend origin (T.10) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | django-filter | 26.2 | list filtering (T.10) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | Pillow | 13.0.0 | image validation and optimisation (T.10) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | pytest | 9.2.0 | test runner (T.11) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | pytest-django | 4.14.0 | Django test integration (T.11) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | pytest-cov | 7.1.0 | coverage gate (T.11) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | factory-boy | 3.3.3 | test data factories (T.11) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | ruff | 0.17.6 | lint and format (T.12) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | mypy | 2.4.1 | type check (T.12) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | django-stubs | 6.1.2 | Django typing plugin for mypy (T.12) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | djangorestframework-stubs | 3.18.2 | DRF typing plugin for mypy (T.12) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | bandit | 1.9.4 | security lint (T.12) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | pip-audit | 2.10.1 | dependency vulnerability scan (T.12) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | gunicorn | 27.0.1 | production WSGI server (T.13) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | whitenoise | 6.12.0 | static files (T.13) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | sentry-sdk | 3.0.0 | error monitoring (starts only with SENTRY_DSN) (T.13) | backend-dev | PyPI; pinned with hashes in requirements*.txt; maintained, permissive licence; pip-audit clean on install date |
| - | backend | python:3.12-slim (Docker) | 3.12.16 | runtime and CI interpreter (T.5) | backend-dev | official Docker image |
| - | backend | postgres:18 (Docker) | 18 | local database via Compose (moved from 16 on 2026-12-04 to match production 18.7; volume pgdata18 at /var/lib/postgresql) | backend-dev | official Docker image |
| - | backend | pg_dump / pg_restore (from postgres:18 image) | 18 | backup and scripted restore test, scripts/backup.sh and scripts/restore-test.sh (T.14) | backend-dev | official image; restore test run on the local DB, passed |
| - | backend | pre-commit config (ruff v0.17.6 hook + local secret-check script) | n/a | T.3 hooks | backend-dev | config only; the `pre-commit` tool itself is not installed yet |
| - | backend | (no new installs) | n/a | Day 3 B3 built with the existing pinned stack only | backend-dev | nothing added to requirements*.txt |
| - | backend | (no new installs) | n/a | Day 6 B6 (sales, find, CSV import, cancel) built with the existing pinned stack only (stdlib `csv`) | backend-dev | nothing added to requirements*.txt |

## Appendix B: Glossary

Proposed wording. The documents use several words for the same thing. Use these terms in code, screens and documents once approved.

| Term | Meaning |
|---|---|
| Location | A place that holds stock: the central warehouse or a branch |
| Branch | A business location other than the warehouse |
| Product | The model-level record, for example "HP 250 G9" |
| Variant or SKU | A sellable configuration of a product, with its own price and stock |
| Item | Everyday word for a product or SKU. Avoid in technical names |
| Receipt or GRN | The goods received note for stock arriving at the warehouse |
| Dispatch | The warehouse sending stock to a branch |
| Transfer | Stock moving from one location to another. A dispatch is a warehouse-to-branch transfer |
| In transit | Stock that has left the sender and is not yet accepted by the receiver |
| Discrepancy | A difference between what was sent and what was accepted |
| Reversal | A new entry that cancels the effect of an earlier one without deleting it |
| Cancel | A sale undone with a reason (status Cancelled). "Void" is not used |
| Workspace | The part of the system a role works in after login (for example Warehouse) |
| Active branch | The branch the user is currently working in |
| Permanent branch | The branch a non-front-staff user belongs to |
| Super Admin | The role with full access. Written with a space |

## Appendix C: Source documents and precedence

Order of authority (decided by the owner): OVR, FE, BE and DEVOPS win. DET and SPEC are background and are kept in sync with them. This file and tasks.md follow OVR, FE, BE and DEVOPS. Change requests CR1 to CR9 win over all of them.

| Abbrev. | File | Date | Role in this file |
|---|---|---|---|
| OVR | [1-Overview-and-Sprints.md](1-Overview-and-Sprints.md) | Undated | Current (decisions, contract, sprints) |
| FE | [2-Frontend-Requirements.md](2-Frontend-Requirements.md) | Undated | Current |
| BE | [3-Backend-Requirements.md](3-Backend-Requirements.md) | Undated | Current |
| DEVOPS | [4-DevOps-Requirements.md](4-DevOps-Requirements.md) | | Proposed DevOps plan, not owner-approved |
| DET | [5-Detailed-Requirements.md](5-Detailed-Requirements.md) | 11 November 2026 | Background, synced (barcodes deferred, no dates, sprint plan) |
| SPEC | [6-Functional-Workflow-Specification.md](6-Functional-Workflow-Specification.md) | Undated, synced | Background, in sync. Source of workflows, stock movement rules and Django app layout |
| tasks.md | `tasks.md` (workspace root) | Current | The single task file: verified status, Sprints 1 to 11, enforced rules, decisions D1 to D22. Wins for task IDs and the plan |
| GAPS | [PROJECT_GAPS_AND_ACTIONS.md](PROJECT_GAPS_AND_ACTIONS.md) | | Open decisions and gaps |

All documents were converted from PDF to Markdown. The original PDFs are kept in `_source-pdfs/`.

## Appendix D: Critical decisions

All critical gaps were decided by the owner and development is authorised (tasks.md rule 0.7). The answers, the remaining high and medium gaps, and the decision log are in [PROJECT_GAPS_AND_ACTIONS.md](PROJECT_GAPS_AND_ACTIONS.md).

| Gap | Decision |
|---|---|
| GAP-C01 | Barcodes, labels, scanning and per-unit tracking are deferred |
| GAP-C02 | Stock at SKU-and-location level; ledger rows carry a stable source reference and line ID; unit link added later; no unit tables now |
| GAP-C03 | The 9-sprint plan in OVR, no calendar dates, sales in the MVP |
| GAP-C04 | OVR, FE, BE and DEVOPS win; DET and SPEC are background and kept in sync |
| GAP-C05 | Front staff pick any active branch; combined roles use a role switcher that changes the whole view |
| GAP-C06 | Permission matrix approved on Sprint 1 Day 1; per-person permissions granted by Super Admin from the user edit screen until Sprint 5. Superseded in part by CR2 and D12: no `manage_prices` or `receive_stock` grants for BA and FS |
| GAP-C07 | Stock buckets and movements follow SPEC s11.2 |
| GAP-C08 | Basic dispatch shortfall resolution in the MVP; any admin role resolves, front staff cannot. Superseded in part by CR3: full rejections return stock automatically (D13) |

## DECISION LOG (working copy)

| Date | Decision | By |
|---|---|---|
| 2026-11-30 | B12.1 default (agent, awaiting owner): `central_warehouse` is the warehouse side of WA over every warehouse (receipts, assignment, adjustment, warehouse page, stock reports) and never a branch; no selling, users, cost, catalogue, prices, audit, dashboard or shortfall resolution. Questions in PERMISSION_TABLE.md section A. | Agent |
| 2026-12-08 | B17.6 (CR15, owner approved): additive `/locations/` beside `/branches/` (same views, operation ids `locations*`), `location_type` beside `branch_type`/`kind`, `location_id` and `location_name` beside the branch names on location-shaped rows (activity log, branch-availability, every `Branch` shape), `location_id` accepted as alias of `branch_id` on the activity log, and the Super Admin menu label "Branches and warehouses" (key and path unchanged). Branch-only rows (price overrides, promotions, price requests, branch adjustments, warehouse summary assignments, reconciliation, sales, reports) keep `branch_*` because they are correct. Old names stay until the frontend moves (F17.5) and are removed only at a sprint boundary. Contract 1.5.0. | Owner (agent built) |
| 2026-12-08 | B18.1 (CR18, owner approved): Name and Brand are locked, required, text attributes of every category (`Attribute.locked_role`, keys `name` and `brand`); the item name is the typed Name (`Item.name` = `dynamic_attributes.name`); `Item` gets `brand` and `display_name` (brand + name, brand not repeated); both are required on item create and whenever `dynamic_attributes` is sent; B13.21 (system-made name) and the B14.10 name/brand column drop are reversed. Categories made without them (ORM, old data) get them on first item write (`ensure_locked_attributes`, idempotent, locked). Migration `inventory.0024` adds them to existing categories, adopts a text/select attribute already keyed name or brand, renames a clashing other-type attribute to `<key>_old`, backfills `dynamic_attributes.name` from the existing item name, and invents no brand; local only until the owner approves the release. Contract 1.6.0. | Owner (agent built) |
| 2026-12-08 | BSV1.1 (CR16, ERD owner approved): new `services` app, additive migration `services.0001` (local only until the release approval): settings row, number counters (SJ, SR, SI, VP gap-free under a row lock; SQ derives from the job), service types, customer profile and branch link, vendors, jobs, quotes and lines, parts, handoffs, costs, customer and vendor payments (append-only ledgers with database triggers), invoices, timeline. Feature flag `SERVICES_ENABLED` (env, default off): every services operation except the settings read answers 404. Five `services.*` actions (PERMISSION_TABLE section D). Contract 1.7.0. See OQ-BSV1-1. | Owner (agent built) |
| 2026-12-08 | BST1.2 (CR17): publish rule settled (Active, priced, `show_on_website`, switched only by `PATCH /online-items/{id}/`); new `shop` app (`ItemOnline`, `ApiKey`, migration `shop.0001`); hashed API keys (SHA-256, shown once, replay re-derived from the Idempotency-Key), per-key rate limit (default 600/min, anonymous 60/min), public categories, branches and product detail, three-state availability (few = at or below the reorder level, else 3), ETag and short `Cache-Control`; CI no-leak suite `tests/test_bst1_2_no_leak.py`. Contract 1.8.0. See OQ-BST1-2. | Owner (agent built) |
| 2026-12-09 | BSV1.2 (CR16): service customers reuse the sales `Customer` (profile and branch-link tables added, nothing existing changed); duplicate phone is 409 `duplicate_phone` with `use_existing` to link; service type catalogue seeded once. Contract 1.9.0. See OQ-BSV1-2. | Owner (agent built) |
| 2026-12-09 | BSV1.3 (CR16): jobs with optimistic `version`, timeline, one transition endpoint, table-driven state machine (`services/state_machine.py`, exactly the plan's moves, role sets and guards). Contract 1.10.0. See OQ-BSV1-1 and OQ-BSV1-3. | Owner (agent built) |
| 2026-12-09 | BST5.1 (CR17): store CMS in `shop` (migration `shop.0002`, `shop_cmsrevision` append-only): six block kinds, drafts, schedule window, preview links (hashed, 24 h), content revisions and rollback, image upload through the existing validated path with required alt text, public `/public/content/`, `/public/pages/{slug}/`, `/public/preview/{token}/`. Contract 1.11.0. See OQ-BST5-1. | Owner (agent built) |
| 2026-12-11 | BST1.3 (CR17): store settings in `shop` (migration `shop.0003`): one global row (unpaid-order hold 120 min, cash on pickup needs a verified account, 2 open cash orders, 3 no-show strikes, contact phone, email, address) and one row per branch (pickup on or off, opening hours per weekday). `shop.settings.manage` only (Super Admin, Website Admin); every change audited with old and new values, a no-op writes no row; pickup cannot be on without hours. Contract 1.12.0. See OQ-BST1-3. | Owner (agent built) |
| 2026-12-11 | BSV1.4 (CR16): quotes in `services/quotes.py`: revisions SQ-<job>-<n>, one draft at a time, draft editable, issued revision frozen (totals a snapshot, tax half-up on taxable lines), issue supersedes earlier issued or approved ones, approval record by staff (name, method, note, recorder, time) with expiry and the verbal threshold, decline with reason. Timeline kinds `quote` and `part` (migration `services.0003`, a widened CHECK). The job guard also refuses an approval recorded before the job last went back to `quoted`. Contract 1.13.0. See OQ-BSV1-4. | Owner (agent built) |
| 2026-12-11 | BSV1.6 (CR16): parts through the stock service only (`services/parts.py`): `service_job_issue` and `service_job_return` movements with source type `service_job` (migration `stock_ledger.0005`, widened CHECKs; `services.0004` adds the returns table whose id is the ledger line of each return), issue blocked by short stock, returns linked to the issue row and capped at what is on the job, admin write-off with a reason. Cost is the average-cost snapshot at issue. Contract 1.14.0. See OQ-BSV1-5. | Owner (agent built) |
| 2026-12-11 | BSV1.7 (CR16): role-gated cost and margin (`cost` on the job detail, `unit_cost` and `line_cost` on a part): Super Admin and Warehouse Admin all, Branch Admin own-branch without the job cost lines, Front Staff and others nothing; margin = charge - parts - vendor fees - job cost lines. `GET /service-jobs/{id}/events/` (needs `services.view` and `activity.view`, metadata only). Leak test on every services route and a services permission matrix with wrong-branch cases. Contract 1.15.0. See OQ-BSV1-6. | Owner (agent built) |
| 2026-12-12 | BSV1.6 follow-up (CR16, reviewer findings): a part write-off on a collected job is 409 `job_closed` and writes nothing; `update_quote` on a draft writes `service_quote_edited` (field names only, no values); a part issued with no cost row carries `cost_known=false` (`services.0005`, default true for older rows; key shown with `unit_cost` to cost roles only). Contract 1.16.0. Branch Admin own-branch cost visibility unchanged (CR16 wins, per tasks.md). | Owner (agent built) |
| 2026-12-14 | BSV1.5 (CR16): customer payments ledger in `services/payments.py` over the append-only `ServicePayment`: deposit, part payment, final payment, refund, and a reversing entry for any mistake (never an edit). Every entry has a gap-free SR receipt number, a frozen `snapshot` (migration `services.0006`, additive) the receipt PDF is drawn from (`services/documents.py`, same look as the sales receipt), a timeline entry (kind `payment`) and an audit row in the same transaction; `Idempotency-Key` plus the unique `operation_id` on the row so a retry never charges twice; the job row lock serialises clerks. Overpayment is blocked (cap = approved quote, or the current issued quote for a deposit); a final payment must equal the balance; refunds never exceed paid, never Front Staff, and a Branch Admin only before work starts (status before in_progress, no parts, no handoff). Intake receipt PDF with the draft abandoned-device wording and a password FLAG only. Contract 1.17.0. See OQ-BSV1-7. | Owner (agent-built) |
| 2026-12-14 | BST2.1 (CR17): store customer accounts in the new app `shop_accounts` (migration `shop_accounts.0001`, additive, local only): phone plus a 6 digit SMS code, no password (decision 14); codes stored as a keyed hash, 10 minutes, 5 guesses, once; 5 wrong codes lock the account 15 minutes; every refusal is the same `invalid_code`, request-code answers the same 202 for any number (enumeration safe); throttles per address, per phone (1 a minute, 5 an hour) and per signed-in customer. Session = opaque token (hash stored) in `Authorization: Customer <token>`, never a staff session or cookie. SMS through an adapter (`fake` default; `hubtel` fails loudly until the owner supplies keys: gate). Profile, up to 10 addresses, export, deletion, link to the in-store customer by verified phone, purge of unverified accounts after 30 days (`purge_unverified_shop_accounts`). Contract 1.18.0. See OQ-BST2-1 and OQ-BST2-2. | Owner (agent-built) |
| 2026-12-14 | BST2.2 (CR17): server-side cart (`shop_accounts/cart.py`): item and quantity only; every read re-validates against the live catalogue with the public rules (`published_items`, `effective_ranges` maximum at the pickup branch, three-state availability, no quantity); guest carts by secret token (`X-Guest-Cart`, hash stored) merged at sign-in or by `POST /shop/cart/merge/` (idempotent, never doubles); limits 1 to 10 per item and 20 lines; the cart reserves nothing. Contract 1.19.0. See OQ-BST2-3. | Owner (agent-built) |
| 2026-12-14 | B20.1: release regression suite `tests/test_b20_1_release_regression.py` (contract version, changelog and hash agree; operation ids unique; no missing migration; newest migrations additive only; sale, receipt, adjustment and reversal keep one consistent ledger; payments and carts never move stock; staff and customer auth stay separate). No tag made. | Owner (agent-built) |
| 2026-12-11 | O4.5: concurrency load harness (`tests/load_harness.py`, `tests/test_o4_5_load.py`): small by default in the normal check, full volume with `LOAD_TEST=1 LOAD_ITEMS=3000 LOAD_WORKERS=24 LOAD_HOT_STOCK=50`. Staging data volume defined as 3,000 SKUs at the warehouse and two branches (9,000 balance rows and opening ledger rows). Numbers in docs/RUNBOOK.md "Concurrency load tests". See OQ-O4-5. | Owner (agent built) |
| 2026-12-11 | Carry-over: `seed_dev` now puts an existing dev login back on its current `.env` password and activates it (before, only the first run set passwords, so WA-0001 and BA-0001 of an older database were refused). Local only (DEBUG). `scripts/api-smoke.py` passes for SA, WA, BA and FS. | Owner (agent built) |
| - | No git workflow DURING a day: no branches, PRs or worktrees while building. Git runs only in /sync, the END-OF-DAY CYCLE, /emergency-push, or when the owner says "push". tasks.md 0.1 steps 2-3, the git parts of 0.5, section 1, the G and S*.G steps, and SKILLS rule 15 apply there. They are marked "Applied in the end-of-day cycle (owner)" and are not deleted. Everything else stays in force: scope, quality, testing, security, honesty, gates, stock/ledger/audit/permission rules, accessibility, and "done only with evidence". | Owner |
| 2026-12-04 | B14.4 (CR3, D13): short receipts keep the manual resolution path (the short quantity stays reserved at the sender as a flagged discrepancy until return to sender, confirm loss or record damage, note required). No automatic migration of legacy rejected dispatches: they use the existing resolve actions. | Owner |
| - | B1.1 permission table (eqp4l-backend/docs/design/PERMISSION_TABLE.md) approved. | Owner |
| - | B1.2 ERD (eqp4l-backend/docs/design/ERD.md) approved, including new tables idempotency_keys and dispatch_resolutions. | Owner |
| - | OQ-4 to OQ-19: proposed answers approved as written. | Owner |
| - | Frontend supporting packages approved: @vitejs/plugin-react, @tailwindcss/vite, jsdom, @eslint/js, typescript-eslint, eslint-plugin-react-hooks, globals, @types/react, @types/react-dom, @types/node. eslint 9.39.5 (deprecated) accepted until eslint-plugin-jsx-a11y supports ESLint 10. | Owner |
| - | GAP-M10 / OQ-3: keep local zip snapshots for the whole project; database backup retention decided when hosting (O1.1) is chosen. | Owner |
| - | FIX-4 approved: Idempotency-Key on every state-changing request (not only the 3 stock POSTs). Contract becomes v0.1.1. | Owner |
| - | FIX-5 approved: snake_case status codes in the database and API, mapped 1:1 to the SKILLS status words shown on screens; account status 'Pending activation' (pending_activation) added. Contract v0.1.1. | Owner |
| - | OQ-20 approved: Super Admin and Warehouse Admin can add, rename and deactivate brands (seeded list; endpoints in v0.1.1); image limit 5 MB, JPEG/PNG/WebP; Discontinued is final (no re-activation); dashboard shell fields as in the contract. | Owner |
| - | OQ-21 approved: an item can be activated without a selling price, but cannot be sold until a price exists; only Super Admin or a 'Manage prices' holder may send selling_price. | Owner |
| - | OQ-22 approved: an account created (or reset) by a Super Admin starts as pending_activation and becomes active after the user's first password change; pending_activation is set only by the system, never via the status endpoint. | Owner |
| - | Brands: a deactivated brand can be reactivated (SA or WA) and cannot be chosen for new items (400). | Owner |
| - | OQ-23 approved: add permission and menu codes for Sell, Activity, Find and Receive to the contract with B3.4 (dashboard shell), so Super Admin Home opens them from server data. | Owner |
| - | Contract v0.1.2 approved: a generic `conflict` error code (409) used for duplicate stock posts instead of idempotency_conflict, and the 429 response documented on /auth/password/. Publish at the start of Day 3; the frontend re-syncs. | Owner |
| - | Super Admin and branches: a Super Admin is never asked to pick a branch at login. Super Admin works across ALL branches: lists and dashboard default to all branches, with an optional branch filter to view one branch, and every action available to them can be performed on any branch (actions on a record use that record's location, OQ-12). /me exposes `must_pick_branch` (true only when the user's role requires a working branch and none is chosen; always false for Super Admin). | Owner |
| - | Contract v0.1.2 also approved: /me `home_links` (Sell, Activity, Find, Receive Home tiles, separate from the max-5 menu) and /me `can_assign_multiple_roles` (true only for Super Admin). | Owner |
| - | OQ-26 decided: (1) Deactivated is final (suspend for temporary cases). (2) Last-Super-Admin guard: the system must always keep at least one active Super Admin; removing the SA role from, suspending or deactivating the last active SA is refused. (3) A Branch Admin's user list includes users whose permanent branch is theirs AND Front Staff currently working at their branch. (4) Password reset is refused for a deactivated user. | Owner |
| - | OQ-25 (backend) decided: Warehouse Admin and Branch Admin open the Activity log from a Home tile (home_links), showing only their own location's activity (OQ-5). | Owner |
| - | FIX-34 kept: Sentry uses sentry-sdk 3.0.0 `data_collection` (user_info false, stack_frame_variables false, cookies off, http_bodies []) because include_local_variables/send_default_pii do not exist in 3.0.0. | Owner |
| - | Approved for the next contract version: /me `all_branches` (true when the user works across all branches, e.g. Super Admin), so the frontend stops inferring it. | Owner |
| - | Change requests CR1 to CR9 supersede older text in this set (generic categories, final CR2 matrix, transfer rejection return, audit access, customers, e-receipts, reports, price ranges and branch overrides, warehouse module, screens). Barcodes remain out of scope. Revised documents that carry an approval status (permission table, ERD) await the owner's approval. | Owner (change requests) |
| 2026-12-11 | Review fixes (agent): migration inventory 0024 (CR18) stays as is: the owner approved CR18 for release; it reaches staging and production only through develop, which needs the owner's go-ahead. FIX-2 decision: rollback checks completeness only when the block is published (a draft may be incomplete, as on edit). FIX-4 decision: a branch that links an existing customer by phone sees the name, reference and phone only (OQ-BSV1-2); email, address and notes stay hidden from that branch (`ServiceCustomerBranch.details_visible`, migration services.0002). FIX-7 decision: permission checks run before the flag, so roles without access get 401/403 whether the flag is on or off, and a role with access gets 404 on services routes while it is off (settings read excepted, it reports `enabled`). | agent |
| 2026-12-14 | Review fixes FIX-1 to FIX-3 (agent): a per-phone code throttle no longer answers 429 (it leaked recent activity on a number); the answer is the same 202 and nothing is sent, the per-address throttle keeps the 429. Contract 1.19.1 (wording only). Refund role check runs before the reason check. Open for the owner: OQ-BST2-4, OQ-BSV1-8. |
| 2026-12-15 | BST6.1 (agent, CR19): store design gaps built additively, contract 1.20.0, migrations `shop.0004` and `shop.0005` (local only). Item shelves (featured, best seller, new arrival, each with an order), a readable unique slug per online item (made once, kept, 301 from the id address and from old slugs, `GET /public/items/by-slug/{slug}/`), five new CMS kinds (category tile, menu, footer, social, trust) and slide and promo fields on the existing CMS endpoints, public branch address, phone, map link and hours. No new dependency. Open for the owner: OQ-BST6-1 to OQ-BST6-4. | agent |
| - | Decisions D1 to D22 are recorded in `tasks.md` "Decisions and open questions": D1 JSONB values with relational definitions; D2 existing-data migration with dry run, approval and a separate 0007 release; D3 report formats PDF, CSV, optional XLSX; D4 customer details; D5 sequential gap-free receipt number; D6 range enforced for every role including SA; D7 branch override prefilled from base, reason required; D8 range visibility; D9 quantity-based stock, serials flagged; D10 `central_warehouse` kept read-only outside the matrix; D11 CR2 assignment wording read as warehouse-to-branch and branch-to-branch; D12 no FS receipt approval, no price or receiving grants for BA and FS; D13 auto-return only on full rejection; D14 one notification system; D15 Railway cron scheduler; D16 pure-Python PDF engine; D17 placeholder retention pending owner and legal confirmation; D18 `v1.1.0` for CR1 to CR9; D19 Sprint 3 scope kept although over capacity; D20 to D22 process notes (subagent concurrency, single task file, CLAUDE.md hosting note). Each is a default applied until the owner changes it. | Owner (defaults applied) |

- 2026-12-07 (Day 16, B16.1 to B16.3): no new dependency installed.
- 2026-12-08 (Day 18, B17.6, B18.1): no new package or tool installed.
- 2026-12-11 (review fixes): no new package or tool installed.
- 2026-12-14 (review fixes FIX-1 to FIX-3): no new package or tool installed.
