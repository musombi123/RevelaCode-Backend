# RevelaCode Offline-First + RevelaAI Delivery Plan

This branch introduces the first shared API and client persistence contracts. It does not claim that every hub is already fully offline-enabled or that external SMS/WhatsApp providers are configured.

## Current repository boundary

- Flask remains the authenticated application edge.
- Existing Elimu sync remains intact at `/api/jumuiya/elimu/sync`.
- The new cross-hub batch endpoint is `POST /api/jumuiya/sync/batch`, capped at 100 events and authenticated through the existing Jumuiya identity bridge.
- The new event-message endpoint is `POST /api/jumuiya/revelaai/automate`. It uses fixed, reviewed event templates and bounded context; it never asks a user for a prompt. The shared Elimu/Jumuiya API queue now sends supported offline student, fee, attendance, assessment, product, stock movement, sale, expense, crop, soil-test, farm activity and harvest writes through the same native outbox.
- The shared API offline queue now routes these supported create/append events into the SQLite outbox: Elimu students, fees, attendance and assessments; Biashara products, inventory add/remove movements, sales and expenses; Shamba crops, soil tests, activities and harvests. These call existing domain services during sync. Selected Biashara business IDs are persisted with each outbox event and revalidated against membership/role checks server-side. Community and Faith message templates are present; community/Faith record writes are not yet in the offline dispatcher.
- Stock movements accept append-only `add` and `remove` events. Offline `set` operations are rejected because a stale stock snapshot must never overwrite a newer balance.

## API rate-limiting configuration

Flask now applies route-scoped limits to every `/api/*` request. Current defaults are 12 requests/minute for login and MFA verification, 60/minute for sync, 90/minute for RevelaAI automation, 180/minute for other writes and 600/minute for other reads.

- Set `REDIS_URL` to the production Redis endpoint to make counters shared across Gunicorn workers and instances.
- Set `REVELACODE_REQUIRE_REDIS_RATE_LIMIT=1` in production to fail closed with HTTP 503 if Redis is missing or unavailable.
- Without Redis, the process uses a bounded in-memory fallback for local development only. This is not distributed protection and must not be used to claim 100K readiness.
- Responses include `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Policy` and `Retry-After` on throttling.

These are initial route-class defaults, not final capacity tuning. Tune after observing real user traffic, including Kenyan mobile-carrier NAT behavior, and load testing the selected Redis service.

## Ordered implementation

1. Complete the native SQLite adapters for Android and Tauri, with transactional record+outbox writes and encrypted payload/database storage.
2. Wire all create/append forms to `saveLocally()`; verify that user-facing forms receive `Saved ✓` only after the local transaction commits.
3. Wire reconnect/startup sync to send at most 100 queued events to `/api/jumuiya/sync/batch`. Acknowledge only `completed` events; keep `processing` and rejected events locally visible.
4. Add idempotency receipts and failure recovery for each remaining hub; do not replay a money event with an uncertain previous outcome.
5. Connect approved SMS, WhatsApp, email and push providers. Until a real dispatcher is configured, the automation API reports `provider_not_configured` or `queued_for_dispatch`; it never claims delivery.
6. Enforce organization-level automation policy, 2FA gates for privileged roles, audit events and retention controls.
7. Run the offline acceptance test and then k6/load tests against the deployed stack. A 100,000-traffic claim is not made until those tests pass.


## Current API-to-outbox mapping

The shared frontend API queue maps supported offline mutations by exact route and HTTP method; other writes retain the existing guarded queue policy and high-risk operations are not made replayable by a broad wildcard. Supported paths are:

- Elimu: `POST /students`, `PUT /students/{id}`, `POST /fees`, `POST /attendance`, `POST /assessments`.
- Biashara: `POST /products`, `PUT /products/{id}`, `POST /inventory/{product_id}/adjust`, `POST /sales`, `POST /expenses`.
- Shamba: `POST /farms/{farm_id}/crops`, `/activities`, `/soil-tests`, and `/harvests`.

Biashara stock level updates are not accepted as offline product edits. Stock must be recorded as a positive `add` or `remove` movement and is applied using an atomic database increment. Offline farm creation, school inventory, uploads/scans, invitations, wallet/payment processing, and Community/Faith writes remain online-only until dedicated stable-ID and replay contracts are built.

## Server-side sync receipt schema (MongoDB)

`jumuiya_offline_sync_receipts`:
- `user_id`, `device_id`, `event_id` (unique with user_id)
- `module`, `entity`, `fingerprint`, `client_version`, `client_updated_at`
- `status`: processing | completed | failed
- `record_id`, `error_code`, `error_message`, `created_at`, `updated_at`, `completed_at`

Receipts are user-scoped. A repeated event ID with a different fingerprint is rejected. A completed event returns the original receipt. An event with an uncertain previous outcome is not executed again.

## SQLite target schema

Native databases use tenant/user scope on every table and a transactional outbox. The native adapters must create these tables and indexes before enabling the application data path:

```sql
CREATE TABLE users (
  scope TEXT NOT NULL, record_id TEXT NOT NULL, payload BLOB NOT NULL,
  version INTEGER NOT NULL, updated_at TEXT NOT NULL, device_id TEXT NOT NULL,
  PRIMARY KEY(scope, record_id)
);
CREATE TABLE students (
  scope TEXT NOT NULL, record_id TEXT NOT NULL, payload BLOB NOT NULL,
  version INTEGER NOT NULL, updated_at TEXT NOT NULL, device_id TEXT NOT NULL,
  PRIMARY KEY(scope, record_id)
);
CREATE TABLE fees (
  scope TEXT NOT NULL, event_id TEXT NOT NULL, record_id TEXT,
  payload BLOB NOT NULL, created_at TEXT NOT NULL, device_id TEXT NOT NULL,
  PRIMARY KEY(scope, event_id)
);
CREATE TABLE inventory (
  scope TEXT NOT NULL, event_id TEXT NOT NULL, record_id TEXT NOT NULL,
  payload BLOB NOT NULL, created_at TEXT NOT NULL, device_id TEXT NOT NULL,
  PRIMARY KEY(scope, event_id)
);
CREATE TABLE transactions (
  scope TEXT NOT NULL, event_id TEXT NOT NULL, record_id TEXT,
  payload BLOB NOT NULL, created_at TEXT NOT NULL, device_id TEXT NOT NULL,
  PRIMARY KEY(scope, event_id)
);
CREATE TABLE crops (
  scope TEXT NOT NULL, record_id TEXT NOT NULL, payload BLOB NOT NULL,
  version INTEGER NOT NULL, updated_at TEXT NOT NULL, device_id TEXT NOT NULL,
  PRIMARY KEY(scope, record_id)
);
CREATE TABLE sync_queue (
  event_id TEXT PRIMARY KEY, scope TEXT NOT NULL, module TEXT NOT NULL,
  entity TEXT NOT NULL, operation TEXT NOT NULL, record_id TEXT, business_id TEXT,
  payload BLOB NOT NULL, device_id TEXT NOT NULL, version INTEGER NOT NULL,
  updated_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, created_at TEXT NOT NULL
);
CREATE INDEX idx_sync_queue_scope_status_created
  ON sync_queue(scope, status, created_at);
CREATE TABLE record_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, module TEXT NOT NULL,
  entity TEXT NOT NULL, record_id TEXT NOT NULL, payload BLOB NOT NULL,
  version INTEGER NOT NULL, archived_at TEXT NOT NULL
);
```

Financial rows are append-only by `event_id`; they are never last-write-wins. Mutable profile/student/crop rows use version-checked last-write-wins and preserve the previous encrypted payload in `record_history`.

## RevelaAI event coverage

Templates currently cover:
- Elimu: fee due in 7 days, 3 days, due today, 3 days overdue, absent learner, exam results, staff payroll.
- Biashara: low stock, customer balance due, daily sales summary, supplier reorder draft, staff shift reminder.
- Shamba: planting guide, watering reminder, harvest window, pest alert, school marketplace harvest draft.
- Community/Faith: post suggestion, group-chat summary, SDA lesson reminder, prophetic study summary.

The generated message is persisted in `jumuiya_revelaai_message_outbox`. The current branch does not pretend that a provider has delivered it.

## Required acceptance test

1. Disable Wi-Fi/data.
2. Create 20 students; add fee records; record attendance and an assessment; add products and stock movements; create crop/soil/activity/harvest records.
3. Confirm every local write commits to SQLite and appears in the pending queue without a network error.
4. Re-enable connectivity.
5. Sync in batches of no more than 100.
6. Confirm each event has one completed server receipt, each locally acknowledged event disappears from pending, and duplicate resubmission returns the existing receipt.
7. Re-submit a money event with the same event ID and same payload; confirm no second financial mutation. Re-submit with the same ID but changed payload; confirm a conflict.
8. Verify tenant isolation, audit logs, encrypted database backups and role/2FA behavior.
9. Load test API and queue workers separately before accepting the 100,000-traffic target.
