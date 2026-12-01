# Frontend Requirements

**Status:** Current, revised for change requests CR1 to CR9. Applies to the `p4linventory-frontend` repo only (this copy lives in the backend docs for reference; the frontend repo keeps its own).

> **Document set.** [README](README.md) · [1 Overview and Sprints](1-Overview-and-Sprints.md) · [2 Frontend](2-Frontend-Requirements.md) · [3 Backend](3-Backend-Requirements.md) · [4 DevOps](4-DevOps-Requirements.md) · `tasks.md` (workspace root) · [SKILLS](SKILLS.md) · [Gaps and actions](PROJECT_GAPS_AND_ACTIONS.md). Background only: [5 Detailed Requirements](5-Detailed-Requirements.md), [6 Functional Workflow Specification](6-Functional-Workflow-Specification.md).

Everything the user sees and does. Business rules, data, permissions, stock logic and security are in the Backend tab ([3-Backend-Requirements.md](3-Backend-Requirements.md)). Steps are the `F` tasks in `tasks.md` (workspace root). The frontend never decides a business rule: it shows what the API allows and reports what the API rejects. Labels: **Built** means verified by the audit, **Planned** carries a `tasks.md` ID.

## 1. Principles

- One task per screen, with one big primary button.
- Minimalistic UI with simple icons, few fields, plain words, no clutter, no jargon.
- Mobile-first (360 px), also good on desktop.
- Every icon has a short text label beside it.
- The same simple layout and behaviour for every role.
- Barcodes and scanning are out of scope.

## 2. Look and feel

- Accent is an orange tint (a WCAG AA fill with white text, a light tint, a mid tone for borders and focus). Green, amber and red appear only for status. Headings, brand and big numbers use Bebas Neue; body, forms, tables, IDs and prices use Inter, both self-hosted.
- Large tap targets (at least 44 px), one simple outline icon set, tables become cards on phones, friendly empty screens, plain-language errors, light mode only.

## 3. Layout and navigation

- **Top bar:** current branch, the user's ID, branch switch (FS), notifications bell, logout.
- **Navigation:** menus are built from what the API says the user may do (server-driven menu and route guards are Built). A direct URL a role may not use shows a Forbidden page.
- **Final role visibility (CR2):**

| Area | SA | WA | BA | FS |
|---|---|---|---|---|
| Categories, attributes, items (manage) | yes | yes | no | no |
| Item list, detail, specs, maximum price | yes | yes | yes | yes |
| Price ranges and branch overrides (edit) | yes | yes | no | no |
| Price range shown | all | all | own branch only | own branch only |
| Warehouse page, intake, adjustments, assign | yes | yes | own branch's assignments only | no |
| Branch-to-branch transfer | yes | no | own branch's stock | no |
| Receipt approve or reject | yes | no | own branch | no |
| Sell, actual price in range | yes | no | own branch | own selected branch |
| E-receipt, PDF, share | all | no | own branch | own branch |
| Void or reverse a sale | yes | no | own branch | no |
| Reports | Sales and Stock, all | Stock only | Sales and Stock, own branch | none |
| Price change requests | review | review | submit and view own | none |
| Audit log | all, with filters | warehouse users | own-branch users | none |

- FS selects the branch after login. SAs have their own IDs; only SAs assign multiple roles.
- A role switcher for users with more than one role is Planned (Sprint 5).

## 4. Screens (CR9)

Every screen below needs: an entry in the role's menu, a route guard with a forbidden page, real API data (no mock data in production paths), loading, empty, error and forbidden states, validation, minimal UI, mobile layout and at least one frontend test. A fresh install shows empty states. Status is from the audit.

| Screen | Status today | Task |
|---|---|---|
| App shell: role menu, FS branch selector | Built; Categories has no menu key | F13.2, F12.1 |
| Category Manager | Built (`/categories`), not in menu | F13.2 |
| Attribute Manager | Partial: lacks unit, searchable, show-in-list, help text, date type | F13.5 |
| Dynamic item list (columns and filters from attributes) | Partial: first 3 attributes, no filters, Brand fixed | F11.3, F14.3 |
| Add and Edit Item with price section and "Different price for specific branches" | Partial / wrong: Brand required, single price | F14.6, F14.3 |
| Item detail | Partial: single price, brand | F14.5 |
| BA request price change, BA My requests, SA/WA requests list (approve, reject) | Planned | F15.10 |
| Warehouse page (total, unassigned, in transit, assigned; attribute filters; low and zero flags) | Planned: `/warehouse` is a "Not built yet" stub | F14.7 |
| Intake form | Partial: goods receipt screen | F14.8 |
| Assign-to-branches (several branches, over-assignment message) | Partial: one branch | F14.11 |
| Assignments list; BA incoming assignments approve or reject | Partial | F15.3, F13.1 |
| Adjustment form; movement history | Planned | F15.4 |
| BA branch transfer; receipt approve or reject with reason (stock returns to the sender) | Partial | F14.4, F13.1 |
| Sell screen: customer name, contact, email (prompted), price per line prefilled with the maximum, range check | Partial / wrong: no customer fields, no price entry | F14.10, F15.12 |
| Sale confirmation; sales list and detail | Partial | F14.10, F15.5 |
| E-receipt view and PDF | Planned | F15.5 |
| Share by email and link; public receipt page (no login, mobile friendly) | Planned | F15.6 |
| Void or reverse screen | Partial: cancel without credit note | F15.7 |
| Reports page: Sales and Stock tabs per role, history daily, weekly, monthly, on-demand form, download | Planned | F15.8 |
| Audit log screen with per-role scope and SA filters | Built for the old scope model | F14.1, F14.9 |
| Notification bell wired to the single notification system | Planned (widget unverified) | F15.9 |
| Fresh-install empty states | Partial | F13.3 |
| End-to-end flow tests (10 steps) | Planned | X15.4 to X15.8 |

Other built screens (login, branch selection, users, branches, stock, Find, CSV import, shortfalls, dashboard) stay; Brand and condition fields are removed from them in F14.3 and F15.13.

## 5. Behaviour rules for the new screens

- **Categories:** an empty system shows "create your first category" to SA and WA, and "ask an admin" to everyone else.
- **Item form:** choosing a category loads its attributes; unit and help text are shown; required attributes block activation. Price section: base minimum and maximum, 0 < min <= max, inline validation; "Different price for specific branches" opens a branch picker with min and max per branch and a required reason. BA and FS cannot reach it.
- **Price display:** the maximum is the list price. BA and FS see only their own branch's effective range. Another branch's stock shows that branch's maximum only.
- **Sell:** the price per line is prefilled with the maximum and may be lowered; out-of-range is blocked immediately with a clear message, and the server rechecks. Customer name and contact are required, email is prompted; consent wording is shown at collection. Contact details are masked for roles that may not see them.
- **Rejection:** reason required; wording states that the stock returns to the sender.
- **Receipts:** never show the minimum price or a discount against the range.
- **Reports:** tabs depend on the role; WA sees Stock only.
- **Audit log:** no menu entry, page, dashboard widget or export for FS.

## 6. Forms and messages

Inline validation next to each field with the API's plain-language messages; confirmation after saving; a confirm step for risky actions (void a sale, deactivate a user); session expiry sends the user to login without silently losing work.

## 7. Responsive design and accessibility

Works at 360 px with no sideways scrolling; keyboard navigation; readable contrast; status never by colour alone; every icon labelled; English only.

## 8. Performance and reliability

Paginated lists, debounced search, loading states, retry on errors. No business logic duplicated in the frontend.

## 9. Frontend tests

- One test per CR9 screen (route guard, forbidden state, loading, empty and error states) and a screen checklist (F15.15); a role-by-screen matrix (X15.3); a guard that no screen uses mock data in production paths (X15.9).
- The 10-step end-to-end flow in real-API mode: category and item with ranges, warehouse intake and assignment with one approval and one rejection, sale with customer details, PDF, email and link, reports per role and a price change request, audit per role and forbidden screens (X15.4 to X15.8).
- Built today: about 35 vitest files and 21 Playwright specs (counts quoted from the audit, not re-run). Playwright is not in CI.

## 10. Frontend plan

The authoritative plan is in `tasks.md` (workspace root). Sprint 3 (`v1.1.0`) carries all CR1 to CR9 screens, in this order: contract sync (F14.2), role visibility (F12.1), rejection UI (F13.1), audit screen (F14.1), item and price screens (F14.3, F14.6), warehouse (F14.7, F14.8, F14.11), sell (F14.10), receipts, sharing, void, reports and notifications (F15.5 to F15.9), price requests (F15.10, P2), end-to-end tests. Sprints 4 to 11 are listed in `tasks.md`.

## 11. Frontend acceptance criteria

### Sprint 3 exit (Planned)

- Every screen in the CR9 table is built, reachable from the role-based menu, uses the real API and shows no placeholder.
- The 10-step flow passes for all four roles as automated tests.
- Each role sees only its own screens; forbidden URLs show the Forbidden page; the interface works at 360 px.

### MVP (`v1.0.0`)

Delivered and verified by the audit: login and branch selection, items, stock, receiving, dispatch, branch receiving, sell, cancel, shortfalls, Find, import, dashboard and activity log (with the CR corrections above reopening several of them).
