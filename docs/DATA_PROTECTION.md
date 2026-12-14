# Data protection policy (Ghana Data Protection Act 2012) - B15.5

Status: working policy. The retention period is a placeholder pending the owner and legal advice (D17).

## What personal data is held
| Data | Where | Why |
|---|---|---|
| Customer name, phone, optional email | `customers_customer` | Identify the buyer, issue receipts, repeat-customer history |
| Consent wording and time | `customers_customer` (first sale) and `sales_sale` (every sale) | Proof of what the customer agreed to |
| Name, phone, email on a receipt | `sales_receipt.snapshot` (frozen) | The receipt is the customer's financial record |
| Staff name and login ID | users, receipts, audit | Accountability |

Audit events, notifications, logs and URLs never carry a customer's name, phone or email. Public receipt links
show the name only (no phone, no email).

## Who can see customer data (matches `roles/permissions.py`; a test keeps this table true)
| Role | Customers | Sales history | Edit | Notes |
|---|---|---|---|---|
| Super Admin | all | all | yes | |
| Warehouse Admin | all | all | yes | `customers.view` and `customers.edit` |
| Branch Admin | only customers with a sale at the own branch | own branch only | no | other branches are 404 |
| Front Staff | only customers with a sale at the working branch | own branch only | no | |
| central_warehouse | none | none | no | 403 |

## Consent
The client sends the wording shown at the point of collection (`customer.consent_text`). It is stored with the
sale and the time it was taken. A customer row keeps the first wording; each later sale keeps its own.

## Retention
`python manage.py customer_retention [--days N] [--dry-run]` erases the personal details of every customer with
no sale for `CUSTOMER_RETENTION_DAYS` (default 2555 days). Schedule it monthly (the scheduler is an
operations task). The command lists the references it erased and writes one `customer_erased` audit event per
customer (reference and reason only).

## Export (access request)
`python manage.py customer_export CUS-000012` prints everything held about that customer as JSON: the record,
every sale, the consent wording and receipt numbers. Hand it to the customer after checking their identity.

## Erase (deletion request)
`python manage.py customer_erase CUS-000012 --reason "Customer request <date>"` replaces name, phone, email and
consent. The row and its sales remain so totals, stock history and the ledger do not change. The phone becomes a
reserved `+999...` placeholder, so the person may later be recorded again as a new customer.

## Limits (owner to confirm)
- Frozen receipts and credit notes are append-only financial records (a database trigger forbids edits). They
  keep the name and phone for the statutory record-keeping period and are not rewritten by an erase. If the
  owner or counsel requires them erased too, that needs a decision on the append-only rule.
- Backups hold data as it was when taken; they expire under the backup retention policy (O3.7, owner decision).
- Marketing use of customer data needs its own consent wording.
