# Inventory & Warehouse System

## Project Overview

A web system for Payless4Laptops that tracks inventory across one central warehouse and several branches, records stock movements and sales, and controls who can see and do what.

## Document Map

Every project document is a Markdown file in this folder. **Order of precedence:** change requests CR1 to CR9 win over everything; then files 1 to 4; files 5 and 6 are background and carry a "superseded by change requests" note. `tasks.md` (workspace root, outside this repo) is the single task file and holds the verified status, the sprint plan and decisions D1 to D22; `SKILLS.md` follows files 1 to 4. Statements in these documents are labelled built (verified by the audit) or planned (with a `tasks.md` ID).

| File | What it covers | Status |
|---|---|---|
| [1-Overview-and-Sprints.md](1-Overview-and-Sprints.md) | Shared decisions, roles, the API contract, the 11-sprint plan and release tags | Current, revised for CR1 to CR9 |
| [2-Frontend-Requirements.md](2-Frontend-Requirements.md) | Screens (CR9 list), role visibility, look and feel, frontend tests (`p4linventory-frontend`) | Current, revised for CR1 to CR9 |
| [3-Backend-Requirements.md](3-Backend-Requirements.md) | Generic categories and attributes, price ranges, warehouse module, transfers, sales, customers, receipts, reports, audit access, public API, security (`eqp4l-backend`) | Current, revised for CR1 to CR9 |
| [4-DevOps-Requirements.md](4-DevOps-Requirements.md) | Environments, hosting, CI/CD, backups, monitoring, releases, scheduler, report storage, email, migration gate | Railway live; hosted backup gate remains open |
| `tasks.md` (workspace root) | The single task file: verified status, enforced rules, every step (`B`, `F`, `O`, `X`, `DOC`) for Sprints 1 to 11, decisions D1 to D22 | Current; not part of this repo |
| [design/PERMISSION_TABLE.md](design/PERMISSION_TABLE.md) | CR2 final permission matrix (section A, awaiting owner approval) and the approved built-state rows (section B) | Revised |
| [design/ERD.md](design/ERD.md) | Built data model and the planned CR1 to CR9 model | Revised, awaiting owner approval |
| [api/README.md](api/README.md) | Contract 0.9.0 notes, changelog and the endpoint groups for the change requests, labelled built or planned | Revised |
| [RUNBOOK.md](RUNBOOK.md) | Operations: backup, restore, rollback, migration approval, scheduler, report storage and alerts | Revised |
| [SKILLS.md](SKILLS.md) | Technical standards, coding rules, AI agent rules, install register, glossary | Current, derived from 1 to 4 |
| [PROJECT_GAPS_AND_ACTIONS.md](PROJECT_GAPS_AND_ACTIONS.md) | Open decisions and gaps found across the documents, with recommended answers | Open items |
| [5-Detailed-Requirements.md](5-Detailed-Requirements.md) | Earlier detailed requirements (11 November 2026); fixed categories, single price and similar statements are superseded | Background, superseded in part |
| [6-Functional-Workflow-Specification.md](6-Functional-Workflow-Specification.md) | Original workflow specification: workflows, GRN and transfer fields, stock rules, Django app layout; rejection rule superseded by CR3 | Background, superseded in part |
| [CLAUDE_CODE_PROMPT_SPRINTS_1-2.md](CLAUDE_CODE_PROMPT_SPRINTS_1-2.md), [CLAUDE_CODE_RESUME_PROMPT.md](CLAUDE_CODE_RESUME_PROMPT.md) | Historical agent prompts for Sprints 1 and 2 | Historical, superseded by `tasks.md` |

## Business Objectives

- Know exactly how much of each item is at the warehouse and at each branch
- Move stock from the warehouse to branches and between branches, with a clear trail; a rejected receipt returns the stock to the sender
- Record sales so stock reduces automatically
- Give every action an owner, a time and a branch
- Price every item as a range (maximum = list price) with branch overrides, so sellers can discount only inside the allowed range
- Give every sale customer details and an e-receipt (PDF, email, secure link), and report on sales and stock per role
- Show stock and the maximum price on the company website through a read-only public API (planned)

## Technology Stack

**Backend:** Python with Django and Django REST Framework  
**Database:** PostgreSQL  
**Frontend:** React  
**Frontend tooling:** TypeScript, Vite, React Router, TanStack Query, react-hook-form with zod (proposed)  
**Styling and icons:** Tailwind CSS (proposed), Lucide icons  
**API style:** REST over JSON, versioned URLs, session-based login  
**API contract:** OpenAPI document published by the backend (generator `drf-spectacular`, proposed)

Approval status of each choice is in `SKILLS.md`, Technology Stack.

## Architecture

The project consists of two independent repositories with one OpenAPI contract:

- **`eqp4l-backend`:** Django REST API (business logic, validation, permissions)
- **`p4linventory-frontend`:** React frontend (UI, navigation, API consumption)

Both live under the GitHub user `maximusntibrey` and are built and deployed separately. The OpenAPI document is the only link between the two repositories, ensuring consistency and preventing duplication of business rules.

## Development Approach

1. **Two independent repositories** - Backend and frontend are separate projects
2. **Backend owns business logic** - All validation, permissions, and data operations happen in Django
3. **Frontend depends on backend API** - React components built from API field definitions
4. **Mock responses first** - Frontend development starts with mock responses until real backend exists
5. **API contract first** - OpenAPI document published before frontend development

## Key Features

### User Roles and Permissions

Final permissions are the CR2 matrix in `design/PERMISSION_TABLE.md`.

- **Super Admin:** Full access to everything, every branch
- **Warehouse Admin:** Categories, attributes and items; price ranges and branch overrides; warehouse intake, adjustments and assignment; price change request decisions; stock reports; sees cost. Does not sell or approve receipts
- **Branch Admin:** Runs one branch: sells, approves or rejects receipts, assigns own-branch stock to another branch, voids sales, requests price changes, own-branch reports and audit; no cost
- **Front Staff:** Sells at a price inside the range at the branch chosen after login, downloads or shares own-branch receipts, finds items; no warehouse, reports or audit; no cost

### Core Operational Processes

Built means verified by the audit; planned carries a `tasks.md` ID.

1. **Categories and attributes:** user-defined, nothing seeded (built, with a legacy seed and catalogue code still to be removed: B11.3, B12.2)
2. **Price ranges:** base range and branch overrides, maximum = list price (planned: B12.7, B12.8)
3. **Warehouse intake:** goods receipt (built); warehouse page, assign to several branches, adjustments (planned: B13.10, B13.11, B13.14)
4. **Branch receiving:** approve all, part or none (built); a rejection returns stock to the sender automatically (planned: B13.1; built today it stays reserved as a shortfall)
5. **Shortfall resolution:** return, loss, damage for short quantities (built)
6. **Branch-to-branch transfers:** SA, or BA for own-branch stock (planned: B13.12)
7. **Sales:** stock deduction with ledger and audit (built); actual price inside the range, customer details, e-receipt with PDF, email and link (planned: B13.7, B13.9, B14.11, B14.13, B15.2)
8. **Reversals:** cancel (built); void with a credit note (planned: B14.14)
9. **Reports:** sales and stock, scheduled and on demand (planned: B14.15, B14.16, B15.3)
10. **Cross-branch lookup and CSV import:** built (import still has legacy columns: B14.10)
11. **Notifications and price change requests:** planned (B12.9, B15.7)

## Repository Structure

Each repository is separate. The layouts below are the planned top level of each.

```
eqp4l-backend/                   # Django REST API
├── eqp4l/                       # Django project settings
├── accounts/                    # Users, login IDs, authentication
├── roles/                       # Roles, permissions, default workspace
├── branches/                    # Branch locations
├── branch_access/               # Temporary branch access requests, switch log
├── inventory/                   # Items, categories, attributes, prices, stock balances, CSV import
├── warehouse/                   # Goods receipts (GRN); warehouse summary and adjustments planned
├── transfers/                   # Dispatches, receiving, shortfalls; branch-to-branch planned
├── sales/                       # Sales, payments, cancellations; customers and receipts planned
├── stock_ledger/                # Append-only stock movement records and idempotency keys
├── audit/                       # Append-only audit trail
├── (planned) notifications/, reports/   # Single notification system; report engine and files
├── README.md, AGENTS.md, RUNBOOK.md, .env.example, docs/ (SKILLS.md and the documents above)
├── requirements.txt
└── pyproject.toml

p4linventory-frontend/           # React app
├── src/
│   ├── components/              # Shared UI kit
│   ├── pages/                   # Feature folders: sell, receiving, items, users, ...
│   └── services/                # Generated API client
├── public/                      # Static assets
├── README.md, AGENTS.md, .env.example, docs/ (its own copy of the documents)
└── package.json, vite.config.ts
```

Each repo keeps its own copy of the documents in its `docs/` folder. There is no per-repo task file: `tasks.md` lives once in the workspace root.

## Getting Started

### Prerequisites

- Git 2.29 or higher
- Python 3.12+ (for backend)
- Node.js LTS (for frontend)
- Docker and Docker Compose (local backend and PostgreSQL)

### Setup

1. **Clone both repositories**:
   ```bash
   git clone https://github.com/maximusntibrey/eqp4l-backend.git
   git clone https://github.com/maximusntibrey/p4linventory-frontend.git
   ```

2. **Set up git identity** in each repository (locally, never globally):
   ```bash
   git config user.name "maximusntibrey"
   git config user.email "maximuslambertntibrey.mln@gmail.com"
   ```

3. **Backend setup** (`eqp4l-backend`):
   - Copy `.env.example` to `.env` and fill in local values (never commit `.env`)
   - Start PostgreSQL with the repo's Docker Compose file (step O1.2)
   - Install Python dependencies, run migrations, load seed data
   - Start the Django server

4. **Frontend setup** (`p4linventory-frontend`):
   - Copy `.env.example` to `.env`
   - Install Node.js dependencies
   - Generate the API client from the OpenAPI contract
   - Start the Vite development server

The Docker Compose file for local work lives in `eqp4l-backend` and runs Django and PostgreSQL. The frontend runs with the Vite dev server (DevOps section 2). Passwords and secrets come from `.env`, never from the compose file.

## Development Workflow

| Sprint | Days | Goal | Release |
|---|---|---|---|
| 1 | 1 to 5 | Setup, login, users and branches, items and stock, warehouse flow | `sprint-1-demo` (no release). Done |
| 2 | 6 to 10 | Sales, find, CSV import, dashboard and activity log, hardening, deployment | `v1.0.0` (MVP). Done |
| 3 | 11 to 15 | All change requests CR1 to CR9 | `v1.1.0`. In progress |
| 4 | 16 to 20 | Branch-level adjustments and reversals, notification centre, reminders, carry-over | `v1.2.0` |
| 5 | 21 to 25 | Branch access requests, SA-only multi-role assignment, security review | `v1.3.0` (Phase 1 complete) |
| 6 | 26 to 30 | Split payments, daily close, partial returns and refunds | `v2.1.0` |
| 7 | 31 to 35 | Role dashboards, sales history filters, price history and activity history screens | `v2.2.0` |
| 8 | 36 to 40 | Extended reports: ageing, valuation, margin, operational history | `v2.3.0` |
| 9 | 41 to 45 | Audited exports, structured logging, media policy | `v2.4.0` |
| 10 | 46 to 50 | Website integration: hashed API keys, rate limits, product detail, caching | `v2.5.0` |
| 11 | 51 to 55 | Inspection and grading, supplier records, final hardening | `v2.6.0` (Phase 2 complete) |

No calendar dates are attached. Each sprint ends with the frontend running against the real backend. The step-by-step list is the workspace-root `tasks.md`.

## Testing

Run tests for both repositories with the repo's single check command (lint, type check, security scan, tests, build):

**Backend tests:**
```bash
cd eqp4l-backend
echo "Waiting for PostgreSQL..."
while ! pg_isready -h localhost -p 5432; do
    sleep 1
done
make check    # or pytest for tests only
```

**Frontend tests:**
```bash
cd p4linventory-frontend
npm run check  # or npm test for tests only
```

**Smoke tests (after every staging and production deployment, DevOps section 9):**
1. `/health/` endpoint responds OK
2. Log in as SuperAdmin
3. Open dashboard and item list
4. Stock screen loads
5. Find search returns results, with other branches showing name and quantity only
6. HTTPS, CORS and secure cookie settings are correct
7. No new errors in monitoring after 15 minutes

## Key Rules

1. **Two repositories only** - One frontend, one backend
2. **Backend owns business logic** - Never duplicate rules in frontend
3. **API contract is sacred** - Breaking changes only at sprint boundaries
4. **Append-only history** - No deleting transactions, only adding corrections
5. **Row-level locking** - Single stock service for all operations
6. **Permission enforcement** - Server-side checks for every protected action
7. **Cost visibility** - Only SuperAdmin and Warehouse Admin see costs
8. **Audit trail** - Every action logged with full context
9. **Change requests win** - Where an older document disagrees with CR1 to CR9, the change request applies
10. **Task file** - `tasks.md` in the workspace root is the only task file; no per-repo task list exists

## Issues and Known Limitations

- **Out of scope or not scheduled:** barcodes (out of scope), labels, scanning, per-piece records and serials, POS integration, bundles, stocktake, repair tracking, SMS notifications, offline mode (Backend section 14)
- **Open decisions:** listed in `PROJECT_GAPS_AND_ACTIONS.md`. All critical gaps (GAP-C01 to GAP-C08) were answered on 2026-11-18 and development is authorised
- **Hosting:** Railway production and staging are live (step O1.1 decided). Open: hosted backups with retention, email provider and sending domain, report storage retention (`tasks.md` O3.7, O3.12, O3.14)
- **Production migration risk:** auto-migrate is on for production; the destructive category migration needs a dry run, owner approval and a verified backup first (B11.4 to B11.6, O3.6)

## Support

For questions or issues, refer to the project documents in the Document Map above and review `SKILLS.md` for technical standards and conventions.
