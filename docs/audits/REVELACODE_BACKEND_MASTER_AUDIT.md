# RevelaCode Backend — Master Service Inventory & Improvement Blueprint

**Scope:** RevelaCode's first-party backend only.  
**Repository:** `musombi123/RevelaCode-Backend`  
**Reviewed branch:** `main`  
**Review basis:** source files, service modules, route registration, deployment configuration and selected tests inspected for this document.  
**Purpose:** establish a source-grounded baseline so future improvement work can be delivered section by section without confusing implemented code, documented architecture and unverified production behaviour.

> **Scope exclusion:** The separate RevelaAI product/service is not part of this inventory or improvement programme. The repository currently contains internal AI-related integration modules and registration references; those are recorded only as existing coupling that must be isolated from the core backend work. This document does not specify or redesign that separate service.

---

## 1. Executive summary

RevelaCode is currently a **modular Flask backend** deployed through Gunicorn. It serves the original RevelaCode account, authentication, study and platform capabilities, and a broader Jumuiya domain platform. MongoDB accessed through PyMongo is the principal persistence layer. Domain functionality is separated into Python packages and Flask blueprints, with shared identity, authorization, audit, notifications, database helpers and synchronization mechanisms.

The repository is not currently a collection of independently deployed microservices. Most domain modules run inside one Flask application process and share the same deployment/runtime boundary, while background and scheduled work is separated into worker/cron processes through Render configuration.

### Confirmed architectural facts

- Main web entry point: `main.py`.
- Web server: Gunicorn, configured by `gunicorn.conf.py`.
- Web framework: Flask and Flask Blueprints.
- Main database: MongoDB/PyMongo; database defaults to `revelacode`.
- Jumuiya shared collection namespace: `jumuiya_`.
- Biashara has a tenant-database storage layer in the same MongoDB cluster.
- Jumuiya adapts the existing RevelaCode authenticated user into its request context.
- Elimu has a school membership/permission system with distinct school roles.
- Offline synchronization is implemented in backend modules; the presence of those modules does not by itself prove every client has complete durable offline storage.
- Revenue has a dedicated module and M-Pesa Daraja STK Push/callback/query flow.
- Render configuration defines a web service, a background worker and scheduled jobs.

### Important distinction

A route, service function, model, scheduled job or architecture document proves that code or a contract exists. It does **not** automatically prove that the complete user journey works in production, that every frontend is connected correctly, or that the system has passed load, security and recovery testing. Every improvement phase must therefore combine source changes with automated tests and a staging acceptance test.

---

## 2. High-level backend architecture

```text
Web / Android / Desktop clients
             |
             | HTTPS + authenticated requests
             v
RevelaCode Flask application (main.py)
             |
             +-- Core account, authentication and security
             |
             +-- Study, Scripture and platform capabilities
             |
             +-- Jumuiya shared platform
             |      +-- Identity and roles
             |      +-- Notifications
             |      +-- Audit and shared database helpers
             |      +-- Elimu
             |      +-- Biashara
             |      +-- Shamba
             |      +-- Community
             |      +-- Faith / MissionPulse
             |      +-- Marketplace
             |      +-- Wallet ledger
             |      +-- Offline synchronization
             |
             +-- Revenue, subscriptions and payment processing
             |
             +-- Media, email, OAuth and external integrations
             |
             v
MongoDB / tenant databases
             |
             +-- Render background worker
             +-- Scheduled market-data refresh
             +-- Scheduled Elimu lifecycle work
             +-- Scheduled teacher reminders
```

This is a logical application map, not a claim that every module is independently deployed. The web application and most domain modules share one runtime. The worker and cron processes are separately configured.

---

## 3. Application bootstrap and request lifecycle

### Main files

- `main.py`
- `gunicorn.conf.py`
- `backend/db.py`
- `backend/security/`
- `backend/observability/`
- `backend/jumuiya/integration/register.py`

### Current responsibilities

1. Load environment configuration.
2. Configure application logging and slow-request threshold.
3. Create the Flask application.
4. Configure trusted proxy handling for deployment.
5. Resolve approved frontend origins and configure CORS.
6. Apply security headers and request metrics.
7. Register API rate limiting.
8. Initialize the MongoDB connection through the database module.
9. Register account, authentication, platform, study, Jumuiya and revenue routes.
10. Expose health and diagnostic endpoints.

### Existing strengths

- CORS origin resolution is explicit rather than allowing arbitrary origins.
- Custom school and company domains are checked against verified, active records.
- Custom-origin lookup uses a bounded short-lived cache.
- Proxy trust is configurable and bounded.
- Slow-request and request-correlation instrumentation exists.
- Security headers and API rate limiting have dedicated modules and tests.

### Improvement work

- Define one application factory so tests, web, CLI and workers can construct only the dependencies they need.
- Make startup phases explicit: configuration validation, database readiness, index migration, blueprint registration and readiness state.
- Separate liveness from readiness. Liveness should indicate process health; readiness should verify required dependencies without exposing secrets.
- Ensure optional module registration cannot silently produce a partially functioning production API.
- Produce a generated route manifest and compare it with the frontend API contract.
- Standardize API error envelopes, request IDs and structured logs across all blueprints.
- Add startup configuration validation with clear blocking errors for required production settings.
- Avoid performing destructive data migrations or collection deletion during ordinary web startup.

### Specific finding requiring attention

`backend/jumuiya/integration/register.py` currently drops four legacy World Events collections during Jumuiya registration. The source comments describe these as prototype persistence. Even if the cleanup was intentional, a destructive `drop()` in the normal startup/registration path is a high-risk operational pattern. Replace it with a separately invoked, versioned, explicitly approved one-time migration after confirming that no required data remains. Startup must not be a data-deletion mechanism.

---

## 4. Core account, authentication and security

### Scope

The core authentication/account area is outside the Jumuiya package and is assembled by the main application. The repository also contains dedicated security modules for CORS, headers, rate limiting, origin verification, IP controls and request metrics. The Jumuiya authentication bridge is in `backend/jumuiya/integration/auth_bridge.py`.

### Jumuiya identity bridge

The bridge adapts the existing authenticated RevelaCode user to the Jumuiya request context. Shared permission helpers read the resolved user from Flask's request context, including `g.jumuiya_user`.

Shared identity utilities include:

- `current_user()`
- `current_user_id()`
- `current_user_roles()`
- `has_role()`
- `require_roles()`
- `require_all_roles()`
- `require_authenticated()`

The role helper normalizes the canonical singular role and roles array. This is useful for compatibility with older account records, but all privilege decisions still need a clear authoritative role source.

### Improvement work

- Document the full login, token refresh, logout, MFA, trusted-device and session-revocation lifecycle.
- Verify JWT algorithm, issuer, audience, expiry, key rotation and revocation semantics.
- Ensure all identity and privilege claims are server-derived; client-supplied role or user IDs must never establish authority.
- Add route-by-route authentication and authorization tests, including negative cases.
- Add rate limits for login, password reset, OTP, MFA, invitation acceptance and other abuse-sensitive endpoints.
- Add security event audit records for login failures, MFA changes, device trust, credential changes and privilege changes.
- Define account deletion, export, retention and recovery policies.
- Review CORS and custom-domain origin checks separately from route authorization: an approved Origin is not proof that the user may access a resource.

---

## 5. Shared Jumuiya Core-Zero services

### Main files

- `backend/jumuiya/core/database.py`
- `backend/jumuiya/core/permissions.py`
- `backend/jumuiya/core/errors.py`
- `backend/jumuiya/core/responses.py`
- `backend/jumuiya/core/audit.py`
- `backend/jumuiya/integration/auth_bridge.py`
- `backend/jumuiya/integration/register.py`

### Database boundary

The Jumuiya collection helper obtains the main RevelaCode database and rejects collection names that do not begin with `jumuiya_`. Index definitions are centralized in the shared database module.

This is a namespace boundary inside one MongoDB database. It is not equivalent to a separate database or a security boundary on its own.

### Shared capabilities

- Authenticated user context.
- Shared profile and role helpers.
- Standard API errors and response helpers.
- Audit logging.
- Notification delivery records.
- Collection/index management.
- Cross-domain registration and shared synchronization infrastructure.

### Improvement work

- Define Core-Zero service contracts and version them.
- Establish a canonical user ID format and eliminate ambiguous ID conversion.
- Standardize tenant/school/business context resolution.
- Make audit records append-only for security- and finance-sensitive actions.
- Add actor, subject, tenant, request ID, event type, before/after summary and timestamp to audit events.
- Add retention and query policies for audit records.
- Standardize pagination, filtering, sorting and maximum page sizes.
- Establish common schema validation and serialization utilities.
- Make all indexes declarative, versioned and observable; report index migration failures as readiness failures.
- Define transaction boundaries and idempotency rules for multi-document operations.

---

## 6. Identity and profile service

### Files

- `backend/jumuiya/identity/routes.py`
- `backend/jumuiya/identity/services.py`
- `backend/jumuiya/identity/models.py`

### Current behaviour found

- A Jumuiya profile is created automatically when an authenticated user first requests it.
- A unique profile-per-user index is defined.
- Profile updates are allow-listed to profile-owned fields such as name, bio, avatar/cover URL and position, county and town.
- Authentication credentials, roles and verification fields are not editable through the profile update service.
- Profile creation and update actions are audited.

### Improvement work

- Make profile creation race-safe using an atomic upsert backed by the unique index.
- Define avatar/cover upload validation and media ownership.
- Add profile visibility and privacy controls.
- Add normalization and validation for names, phone, location and URLs.
- Define what happens when the source account is disabled, deleted or merged.
- Test concurrent first-login profile creation and repeated update requests.

---

## 7. Elimu — education management

### Main areas inspected

- `backend/jumuiya/elimu/routes.py`
- `backend/jumuiya/elimu/services.py`
- `backend/jumuiya/elimu/permissions.py`
- `backend/jumuiya/elimu/staff/`
- `backend/jumuiya/elimu/reports/`
- `backend/jumuiya/elimu/inventory/`
- `backend/jumuiya/elimu/library/`
- `backend/jumuiya/elimu/sync/`
- `backend/jumuiya/elimu/timetable/`
- `backend/jumuiya/elimu/automation/`
- `backend/jumuiya/elimu/portal_routes.py`
- `backend/jumuiya/elimu/lifecycle_worker.py`
- `backend/jumuiya/elimu/teacher_reminders.py`

### Domain capabilities represented in the backend

1. School registration, ownership and verification.
2. School membership and role authorization.
3. Staff invitations, acceptance, role assignment and removal.
4. Student records and class management.
5. Attendance.
6. Assessments and academic records.
7. Fees and finance records.
8. Timetable management.
9. Reports, report generation and publication.
10. School inventory with item and movement records.
11. Library catalogue and circulation.
12. Parent/student/public portal surfaces.
13. School public profiles and verified custom domains.
14. School synchronization connections, devices, jobs, conflicts and exports.
15. Automation, lifecycle tasks and teacher reminders.

### School roles found

- Owner
- Principal
- Bursar
- Registrar
- Teacher
- Storekeeper
- Librarian

The permission layer maps roles to granular capabilities. Examples include school, staff, student, inventory, library, finance and report permissions. School membership context is resolved by the backend; a role label selected in the frontend must not be trusted as authority.

### Notable implementation detail

Elimu synchronization is more developed than a simple batch endpoint. Its service layer documents authorization, connection provisioning/authentication, connection lifecycle, policy resolution, job lifecycle, batch ingestion, conflict listing/resolution, authoritative exports and synchronization status. It separates orchestration, reconciliation engine and persistent job queue. Supported conflict strategies include manual, cloud-wins, local-wins, latest-write and base-merge; delete handling includes tombstones or ignore.

### Improvement work

- Audit every endpoint against the role-permission matrix.
- Verify staff invitation uniqueness, expiry, resend, cancellation and acceptance idempotency.
- Add an end-to-end invitation delivery/acceptance test using the real configured email provider in staging.
- Ensure school ownership and school ID are derived from verified membership, never accepted from arbitrary payloads.
- Validate student admission number uniqueness within a school.
- Define financial records and receipt reconciliation as auditable ledgers, not only editable totals.
- Add concurrency controls for attendance, fee posting, inventory movements and library loans.
- Test report-generation failure, retry and publication lifecycle.
- Add student/parent data privacy and retention policies.
- Verify all sync conflict strategies with simultaneous edits and stale-device recovery.
- Test lifecycle and reminder workers for duplicate execution, retries, missed schedules and timezone correctness.
- Ensure public school profiles reveal only explicitly published fields.

---

## 8. Biashara — business operations

### Main files

- `backend/jumuiya/biashara/routes.py`
- `backend/jumuiya/biashara/services.py`
- `backend/jumuiya/biashara/access.py`
- `backend/jumuiya/biashara/tenant_store.py`
- `backend/jumuiya/biashara/templates.py`
- `backend/jumuiya/biashara/models.py`
- `backend/jumuiya/biashara/schemas.py`
- `backend/jumuiya/biashara/analytics/`
- `backend/jumuiya/biashara/intelligence/`
- `backend/jumuiya/biashara/contracts/`
- `backend/jumuiya/biashara/factory/`
- `backend/jumuiya/biashara/hr/`
- `backend/jumuiya/biashara/payments/`
- `backend/jumuiya/biashara/integrations/`
- `backend/jumuiya/biashara/whatsapp/`

### Domain capabilities represented

- Business onboarding and profile.
- Business membership, roles and selected-business context.
- Products and services.
- Customers.
- Orders and sales.
- Inventory movements and stock adjustment.
- Expenses and finance-related operations.
- Invoices and payment allocations/intents.
- Supplier and procurement workflows.
- Contracts.
- HR, employee records, attendance and leave.
- Factory production, machines, readings, quality checks and alerts.
- Website settings and public inquiries.
- Analytics and market/economic intelligence.
- External integrations and WhatsApp-related workflows.
- Business templates and industry-specific navigation.

### Tenant storage model — important current-source correction

The current `tenant_store.py` implementation defines:

- Central registry: `jumuiya_biashara_tenants`.
- Domain registry: `jumuiya_biashara_domains`.
- Current tenant database prefix: `rcb_`.
- Current database suffix: first 32 hexadecimal characters of SHA-256 of the business ID.
- Legacy database prefix: `revelacode_biz_`, with a 24-character digest.

The current source therefore differs from older architecture text that describes the previous `revelacode_biz_` naming convention. The source implementation must be treated as current for code review; architecture documentation should be reconciled before external use.

The tenant store identifies operational collections such as products, services, customers, orders, sales, expenses, inventory movements, invoices, payment allocations/intents, automation rules, sync jobs, production batches, quality checks, machines, employees, attendance and leave records. Company profile, membership, invitations, active-business preference, tenant registry and verified domains remain central.

Tenant provisioning includes migration leases and idempotent copy behaviour. Source records are retained during migration rather than deleted as part of the copy.

### Improvement work

- Prove tenant isolation with two real staging companies and cross-tenant denial tests.
- Verify every read, write, export, background task and integration uses the resolved tenant database.
- Ensure client-supplied business ID is only a selector; membership, ownership, verification and origin consistency must be checked server-side.
- Ensure a background worker passes explicit tenant context and never depends on request-local Flask state.
- Add a tenant migration status dashboard, recovery tooling and schema-version checks.
- Test interrupted migrations, duplicate workers, expired leases and partially copied data.
- Standardize role-to-permission mapping across every Biashara submodule.
- Make sales, inventory, invoice and payment allocation operations atomic or explicitly compensating.
- Introduce immutable stock movement and financial event records.
- Validate stock cannot become negative except through a deliberately configured policy.
- Add idempotency to order creation, sales posting, payment allocation and external callbacks.
- Separate operational analytics from statutory accounting.
- Verify all templates affect UI/workflow defaults only and never grant permissions.

---

## 9. Shamba — agriculture

### Main files

- `backend/jumuiya/shamba/routes.py`
- `backend/jumuiya/shamba/services.py`
- `backend/jumuiya/shamba/models.py`
- `backend/jumuiya/shamba/schemas.py`
- `backend/jumuiya/shamba/farm_insights.py`
- `backend/jumuiya/shamba/weather_service.py`
- `backend/jumuiya/shamba/trust/`

### Capabilities represented in the service layer

- Farmer profiles and farm ownership.
- Farm records.
- Crop records.
- Farm activities.
- Harvest records.
- Soil-test records.
- Farm health and crop-risk calculations.
- Yield analysis and crop financial calculations.
- Weather and market snapshots.
- Recommendations, alerts and dashboard summaries.
- Farm insight/context construction.

The service layer uses owner-scoped filters for farm resources. The soil-test service contains an important integrity rule: a visually inferred estimate must not overwrite a trusted numeric soil reading.

### Improvement work

- Separate measured soil data, manually entered data and estimated/derived data with explicit provenance.
- Preserve original measurements and append corrections rather than silently overwriting them.
- Define diagnostic confidence, device/source, capture time and calibration metadata.
- Ensure crop-risk and yield formulas are versioned and explainable.
- Add weather-source freshness, source attribution and fallback status.
- Add farm ownership transfer and shared-farm permission rules.
- Define harvest and market listing lifecycle, including quantity reconciliation.
- Add tests for invalid farm IDs, cross-owner access, repeated soil submissions and stale weather.
- Confirm whether any image/leaf analysis is actually implemented in this backend before describing it as a live capability. The inspected farm service proves farm insight calculations and soil-test records; it does not alone prove a complete production image-diagnostic pipeline.

---

## 10. Community — social and community platform

### Main files

- `backend/jumuiya/community/routes.py`
- `backend/jumuiya/community/services.py`
- `backend/jumuiya/community/group_services.py`
- `backend/jumuiya/community/policy.py`
- `backend/jumuiya/community/discovery.py`
- `backend/jumuiya/community/models.py`
- `backend/jumuiya/community/constants.py`
- `backend/jumuiya/community/world_events_routes.py`

### Capabilities represented

- Community posts and media references.
- Comments and reactions.
- Group-oriented workflows.
- Community feed and discovery.
- Cross-hub source references to business, farmer/farm, education, school and marketplace records.
- Notification integration.
- Policy helpers for content structure, actionability, trust, usefulness, freshness, locality and relevance.
- Discovery ranking orchestration.

The policy module deliberately separates decision logic from database operations. The service layer owns persistence and resource access; discovery orchestrates candidate retrieval and ranking.

### Improvement work

- Complete content moderation lifecycle: report, review, appeal, removal, suspension and audit.
- Add spam, abuse and rate-limit controls for posting, comments, reactions, messaging and discovery.
- Define group membership, privacy and invitation rules.
- Test private-content leakage through search, discovery and cross-hub source references.
- Add pagination cursors and stable ordering for feeds.
- Add ranking explainability, abuse resistance and freshness controls.
- Define reputation signals and prevent easy manipulation.
- Add message delivery/read states and retention rules if messaging is expected to be production-grade.
- Define media upload validation, access control and deletion lifecycle.

### World Events caution

The registration code explicitly states that legacy World Events collections are dropped and no replacement collections are created in that registration path. Source comments describe short-lived memory/device persistence. Therefore, do not assume durable server-side World Events preferences, interactions or source health without a separate persistence implementation.

---

## 11. Faith and study services

### Scope

The original RevelaCode study/scripture routes remain part of the core backend. Jumuiya also registers MissionPulse under the Faith route family.

### Capabilities to inventory in the next detailed pass

- Scripture and study-material retrieval.
- Study content health and material availability.
- SDA lesson and reference content.
- Prophecy/reference material and related study routes.
- MissionPulse organizations, memberships, cases, outreach and synchronization receipts.
- Admin-only content/document management versus public study access.

### Improvement work

- Build a strict public/private route inventory so internal admin documents cannot leak through public study endpoints.
- Standardize content metadata, source/version, publication state and locale.
- Add content integrity checks and offline-cache version contracts.
- Test material retrieval with empty, stale, unavailable and malformed content.
- Define MissionPulse organization-level permissions and audit requirements.
- Verify sync receipt uniqueness and replay handling.
- Keep admin document management separate from learner-facing study material delivery.

This section needs a dedicated endpoint-by-endpoint pass before implementation planning is finalized.

---

## 12. Marketplace

### Main files

- `backend/jumuiya/marketplace/routes.py`
- `backend/jumuiya/marketplace/services.py`
- `backend/jumuiya/marketplace/models.py`

### Current capabilities represented

- Browse active listings.
- Filter by hub and category.
- Create listings subject to a seller-tools revenue entitlement.
- Link listings to seller and source-domain records.
- Apply additional review/verification filtering to Shamba listings so unreviewed farm listings are not exposed as trusted listings.

The route requires authentication for listing retrieval and creation. Listing creation is also guarded by a revenue entitlement check.

### Improvement work

- Build the complete listing lifecycle: draft, review, active, paused, sold, expired, rejected and removed.
- Add listing ownership checks to update/delete operations.
- Add stock/quantity reservation and decrement rules.
- Define buyer enquiry, order, cancellation, refund and dispute workflows.
- Define seller verification and trust signals.
- Add image/media ownership and moderation.
- Add search, location, price-range and cursor pagination.
- Define the boundary between a marketplace listing and the authoritative source record in Biashara/Shamba/Elimu.
- Do not treat listing creation as proof that checkout, delivery, settlement or dispute resolution is implemented.

---

## 13. Wallet ledger

### Main files

- `backend/jumuiya/wallet/routes.py`
- `backend/jumuiya/wallet/services.py`
- `backend/jumuiya/wallet/models.py`

### Current behaviour found

- Authenticated user can retrieve their own ledger.
- The ledger reads transaction records from `jumuiya_transactions`.
- Balance is calculated by summing credits and debits.
- Multiple currencies trigger a conflict response rather than combining balances.
- The service comments state that transaction recording is intended for verified/internal transactions and must not be exposed as an unrestricted endpoint where clients can manufacture credits.

### Improvement work — high priority

- Replace floating-point money arithmetic with integer minor units or Decimal throughout.
- Make ledger entries immutable.
- Add double-entry accounting or a formally defined balanced journal before supporting transfers or stored-value claims.
- Enforce idempotency and unique external transaction references.
- Add pagination and date filtering; avoid returning an unbounded lifetime ledger.
- Define pending, posted, reversed, failed and disputed states.
- Add reconciliation against payment-provider and revenue records.
- Separate a wallet display ledger from a legally/financially authoritative balance.
- Add concurrency tests for simultaneous credits/debits and duplicate callbacks.
- Never trust a client-provided credit amount or payment status.

---

## 14. Revenue, subscriptions and M-Pesa

### Main files

- `backend/revenue/`
- `backend/revenue/README.md`
- `backend/revenue/mpesa.py`
- `backend/revenue/plans.py`
- `backend/revenue/subscriptions.py`
- Revenue routes registered by the main application.

### Capabilities represented

- Public plan catalogue and pricing status.
- Hub-scoped subscription availability.
- Fee preview.
- Transaction intents with idempotency keys.
- User transaction-intent history.
- Subscription/trial records and entitlement checks.
- M-Pesa Daraja STK Push initiation.
- Payment callback handling.
- STK Push Query verification.
- Checkout status and reconciliation.
- Admin plan and billing diagnostics.

The M-Pesa adapter explicitly treats the callback as a notification rather than proof of payment. Subscription activation requires a final successful STK Query result for the matching CheckoutRequestID. A pending query leaves the checkout pending for later reconciliation. The amount is derived from the backend plan catalogue, not trusted from the browser.

### Improvement work

- Test the complete sandbox lifecycle: initiation, timeout, callback, query, success, failure, duplicate callback and delayed reconciliation.
- Add provider event signature/identity validation where supported and robust callback correlation.
- Persist every state transition with immutable event history.
- Ensure plan price, currency and entitlement snapshot are retained with the transaction.
- Define refunds, reversals, cancellations, charge disputes and manual finance reconciliation.
- Add recurring subscription lifecycle only if the business model requires it; do not imply automatic renewals exist without implementation.
- Add monitoring for pending checkouts and stale reconciliation.
- Separate revenue transaction records from wallet balances and marketplace seller settlements.
- Verify that all admin finance actions require server-side finance/admin permission.
- Test idempotency under concurrent checkout requests and duplicate provider callbacks.

### Important operational distinction

A configuration-ready health response means required environment values are present and structurally valid. It does not prove that Safaricom credentials work, the callback is reachable or a real payment has completed. Production readiness requires an end-to-end live verification under controlled conditions.

---

## 15. Offline synchronization

### Main files

- `backend/jumuiya/core/offline_sync_routes.py`
- `backend/jumuiya/core/offline_sync.py`
- `backend/jumuiya/elimu/sync/`

### Shared Jumuiya sync behaviour found

The shared mutation protocol validates:

- Stable event IDs.
- Supported module/entity/operation combinations.
- JSON record structure and size limits.
- Positive record versions.
- Optional business and record identifiers.
- Device identity and update metadata.

The inspected shared sync dispatcher supports Elimu, Biashara and Shamba. Examples include Elimu students, fees, attendance and assessments; Biashara products, inventory movements, sales and expenses; and Shamba crops, soil tests, activities and harvests. Each domain write is delegated to its existing service and permission rules. Offline stock sync does not allow stale stock-balance replacement; it uses add/remove movements.

A unique receipt index exists for user plus event ID, and a status/update index supports receipt lookup.

### Elimu sync is a separate, richer workflow

Elimu has dedicated connection/device/job/conflict/record models, a reconciliation engine and a persistent queue. It supports multiple conflict strategies and tombstone delete handling.

### Improvement work

- Define one canonical offline protocol shared by Web, Android and Desktop.
- Make the client outbox durable in SQLite on native clients; backend endpoints cannot guarantee client persistence.
- Specify event schema versioning and backwards compatibility.
- Make duplicate event replay return the original receipt/result.
- Define conflict semantics per entity, not only one global default.
- Define dependency ordering (e.g. create farm before crop; create student before attendance).
- Define retry/backoff, dead-letter handling and operator visibility.
- Add sync cursor/watermark and incremental pull contracts.
- Add device registration, revocation and per-device audit.
- Test app termination, device restart, network loss, repeated batches, partial batch failure and concurrent edits.
- Keep high-risk HR, credentials and payment settlement online-only until a complete offline authorization and conflict model exists.
- Document exactly which entities are offline-capable and which are read-only/offline-unavailable.

---

## 16. Notifications and communications

### Main files

- `backend/jumuiya/notifications/`
- Resend-backed Elimu staff invitation workflows.
- Other email/OAuth/integration modules in the backend.

### Current notification service behaviour found

- Creates notification records in `jumuiya_notifications`.
- Lists notifications for the authenticated user with a bounded limit.
- Marks one notification as read using both notification ID and user ID.
- Marks all of the user's unread notifications as read.
- Notification indexes are scoped by user/read state/time.

### Improvement work

- Separate in-app notification creation from email/SMS/push delivery.
- Introduce a durable delivery outbox and provider-specific adapters.
- Add delivery attempts, retries, provider response IDs and failure reasons.
- Make notification creation idempotent for domain events.
- Add user preferences, quiet hours and channel consent.
- Add expiry and retention policies.
- Add push-token registration and device revocation if push notifications are supported.
- Ensure one user's notification ID cannot be used to read or mutate another user's notification.

---

## 17. Media, files and external integrations

### Known integration families in the repository

- Cloudinary/media storage and image processing.
- Resend email.
- Google OAuth.
- Safaricom Daraja M-Pesa.
- WhatsApp/business integration surfaces.
- Weather and market-data sources.
- Public domain verification and custom-domain routing.

### Improvement work

- Centralize outbound HTTP configuration: timeout, retry policy, connection pooling and circuit breaker.
- Store provider credentials only in deployment secrets.
- Redact credentials, tokens, phone numbers and sensitive payloads from logs.
- Validate uploaded file type from content, size, dimensions and ownership.
- Use signed/private media URLs for sensitive records.
- Add malware scanning or a documented risk policy for uploaded documents.
- Add provider health and failure metrics.
- Define webhook authentication, replay prevention and event idempotency.
- Maintain a provider integration register with owner, environment, callback URL, secrets required, rate limits and recovery procedure.

---

## 18. Background processing and scheduled jobs

### Render configuration found

- Web service: `revelacode-api`, started by Gunicorn.
- Worker: `revelacode-background-worker`, started with `python -m backend.background_worker`.
- Cron: Biashara market-data refresh every six hours.
- Cron: Elimu student lifecycle daily.
- Cron: Elimu teacher reminders every five minutes.

The background worker has a separate entry point and deliberately does not import the Flask web app. It starts background jobs and waits as a long-running process.

### Improvement work

- Ensure every job is idempotent.
- Add distributed locking where multiple processes could run the same task.
- Add bounded retries and dead-letter handling.
- Persist job execution state, last success, last failure and duration.
- Add alerting for missed schedules and repeated failures.
- Ensure all times use explicit UTC storage and documented local-time display.
- Test worker shutdown/restart and interrupted job recovery.
- Verify that cron jobs have the same required environment configuration as the web service.
- Do not treat a Render YAML schedule as proof that the job has executed successfully.

---

## 19. Database, data integrity and migrations

### Current database pattern

The core database module creates a PyMongo client with configurable connection timeouts and pool limits, performs a ping and exposes the selected database. Jumuiya collections use a strict prefix helper. Biashara tenant storage uses a central registry plus company-specific databases in the same MongoDB cluster.

### Improvement work

- Maintain a canonical data dictionary for every collection and tenant collection.
- Add schema validation at the application boundary and, where appropriate, MongoDB collection validation.
- Version all indexes and migrations.
- Review unique indexes for race safety and legacy duplicate data.
- Define TTL indexes only for records with explicit expiry semantics.
- Add backup/restore drills and point-in-time recovery verification.
- Define data retention, deletion and archival policies.
- Add query profiling and slow-query budgets.
- Bound all list queries and avoid accidental unbounded scans.
- Review pool sizing across web workers, cron jobs and background workers; aggregate connections matter.
- Add transaction or compensation strategy for operations spanning collections or tenant databases.

---

## 20. API contracts and frontend compatibility

### Improvement work

- Generate a complete route inventory from the running Flask app.
- Publish an OpenAPI contract for every public API group.
- Standardize response envelope, errors, pagination and timestamps.
- Version breaking API changes.
- Define compatibility rules for older Android/Desktop builds.
- Add contract tests between frontend API clients and backend schemas.
- Keep deprecated routes observable before removal.
- Test CORS preflight from production web, Android WebView and Tauri origins.
- Verify that public endpoints do not require a user token while private endpoints consistently do.
- Maintain a route ownership table: endpoint, module, service function, permission, collection, client consumer and tests.

---

## 21. Test strategy and quality gates

The repository contains tests for selected route contracts, identity methods, security headers, CORS isolation, origin cache, process lifecycle, request metrics, IP guard, Shamba soil-test service, notifications, Elimu routes and Biashara service/order routes, among others.

The next improvement programme should establish a consistent test pyramid:

1. **Unit tests:** validators, calculations, policy decisions, serializers and pure functions.
2. **Service tests:** ownership, tenant scoping, business rules and state transitions using deterministic database fakes or isolated MongoDB.
3. **Route tests:** authentication, authorization, validation, response contracts and error behaviour.
4. **Integration tests:** MongoDB indexes, worker queues, email, M-Pesa sandbox, media provider and domain verification.
5. **End-to-end tests:** real frontend journeys against a staging backend.
6. **Resilience tests:** provider timeout, duplicate events, partial writes, worker restart and database outage.
7. **Security tests:** cross-user, cross-school, cross-business and cross-device denial.
8. **Performance tests:** concurrency, query latency, connection-pool pressure, sync batch size and large tenant isolation.

Every improvement PR should include:
- A clear acceptance criterion.
- Tests for success and failure paths.
- Migration/backward-compatibility notes.
- Observability for the new behaviour.
- A staging verification procedure.
- Rollback instructions for schema or data changes.

---

## 22. Highest-priority findings to validate

| Priority | Area | Finding / risk | Required action |
|---|---|---|---|
| P0 | Startup/data safety | Jumuiya registration drops legacy World Events collections during registration. | Replace with reviewed one-time migration; no destructive startup operations. |
| P0 | Authorization | Shared helpers exist, but every route still requires route-by-route proof. | Build permission matrix and cross-user/tenant denial suite. |
| P0 | Biashara tenancy | Current tenant prefix differs from older architecture documentation. | Reconcile docs and test provisioning/migration/isolation on staging. |
| P0 | Finance | Wallet ledger uses float arithmetic and derives balance from transaction rows. | Establish immutable money ledger and Decimal/minor-unit rules. |
| P0 | Revenue | Payment callback must never be treated as final payment proof. | Preserve STK Query verification and test duplicate/delayed callback cases. |
| P1 | Offline | Backend sync exists, but native SQLite durability and client recovery are separate requirements. | Define full cross-client outbox/pull/conflict contract. |
| P1 | Elimu | Staff, student, finance and sync flows span multiple services. | End-to-end school lifecycle tests and permission matrix. |
| P1 | Marketplace | Listing workflows do not by themselves prove fulfilment or settlement. | Define order, reservation, cancellation, dispute and settlement lifecycle. |
| P1 | Community | Discovery/policy exist; moderation and durable World Events persistence need explicit review. | Complete moderation lifecycle and storage decision. |
| P1 | Operations | Worker/cron definitions exist, but schedule configuration is not execution evidence. | Add job status, alerting, retries and recovery tests. |
| P2 | API contracts | Route/service surface is broad and may drift from frontend consumers. | Generate route manifest/OpenAPI and contract tests. |
| P2 | Observability | Request metrics exist; domain-level business metrics need standardization. | Add correlation IDs, traces, structured domain events and dashboards. |

---

## 23. Proposed improvement programme

Work should proceed in controlled phases. Do not rewrite all services at once.

### Phase 0 — Baseline and safety
- Freeze a known-good branch/commit.
- Capture route manifest, environment-variable inventory and collection/index inventory.
- Remove destructive startup migration behaviour.
- Reconcile tenant architecture documentation with current code.
- Run existing tests and record failures before changing anything.

### Phase 1 — Core-Zero foundation
- Identity contract.
- Permission and tenant context.
- Error/response contract.
- Audit event contract.
- Notification outbox.
- Database/index migration framework.
- API versioning and route manifest.

### Phase 2 — Elimu
- School onboarding and verification.
- Staff invitation lifecycle.
- Student/class/attendance/assessment.
- Fees and financial reconciliation.
- Reports, timetable, inventory and library.
- Public school profile/domain.
- Elimu offline sync and worker lifecycle.

### Phase 3 — Biashara
- Business onboarding and membership.
- Tenant provisioning and migration.
- Product/service/customer/order/sales.
- Inventory and procurement.
- Invoices, expenses and financial events.
- HR and payroll preparation.
- Factory/quality.
- Analytics and integrations.

### Phase 4 — Shamba
- Farmer/farm ownership.
- Crops, activities and harvest.
- Soil measurements and provenance.
- Weather and market data.
- Recommendations/alerts.
- Marketplace source linkage.

### Phase 5 — Community and Marketplace
- Posts, comments, reactions and groups.
- Messaging and notifications.
- Moderation and trust.
- Discovery ranking.
- Listing lifecycle.
- Buyer/seller order lifecycle and settlement boundaries.

### Phase 6 — Faith and study
- Content catalogue and publication lifecycle.
- Public/private access separation.
- Offline study materials.
- MissionPulse organization and membership.
- Content integrity and sync.

### Phase 7 — Money and payments
- Immutable financial event model.
- Revenue/subscription entitlements.
- M-Pesa reconciliation.
- Wallet ledger redesign.
- Refund/reversal and finance admin controls.
- Marketplace settlement only after the underlying ledger is ready.

### Phase 8 — Offline-first and native clients
- Shared sync contract.
- SQLite schema/versioning.
- Durable outbox.
- Pull cursors.
- Conflict resolution.
- Device lifecycle and recovery.
- Android, Windows, macOS and Linux acceptance tests.

### Phase 9 — Production hardening
- Load and soak tests.
- Security review.
- Backup/restore drills.
- Provider failure drills.
- Observability dashboards and alerts.
- Deployment/rollback runbooks.
- Release acceptance checklist.

---

## 24. Definition of done for each backend section

A section is not considered improved merely because code has been added. It is complete only when:

- The service contract is documented.
- The data model and indexes are documented.
- Authentication and authorization are tested.
- Cross-tenant and cross-user denial cases pass.
- Input validation and error responses are consistent.
- Duplicate/retry behaviour is safe.
- Audit events are recorded where required.
- Offline behaviour is explicit (supported, unsupported or read-only).
- Automated tests pass.
- The frontend contract is verified.
- Staging acceptance tests pass.
- Logs and metrics make failures diagnosable.
- Migration and rollback procedures are documented.

---

## 25. Source files reviewed

The following files were inspected as part of the baseline:

- `main.py`
- `backend/db.py`
- `backend/jumuiya/integration/register.py`
- `backend/jumuiya/core/database.py`
- `backend/jumuiya/core/permissions.py`
- `backend/jumuiya/identity/services.py`
- `backend/jumuiya/biashara/services.py`
- `backend/jumuiya/biashara/access.py`
- `backend/jumuiya/biashara/tenant_store.py`
- `backend/jumuiya/elimu/services.py`
- `backend/jumuiya/elimu/permissions.py`
- `backend/jumuiya/elimu/staff/services.py`
- `backend/jumuiya/elimu/reports/services.py`
- `backend/jumuiya/elimu/inventory/services.py`
- `backend/jumuiya/elimu/library/services.py`
- `backend/jumuiya/elimu/sync/services.py`
- `backend/jumuiya/shamba/services.py`
- `backend/jumuiya/community/services.py`
- `backend/jumuiya/community/group_services.py`
- `backend/jumuiya/community/policy.py`
- `backend/jumuiya/marketplace/services.py`
- `backend/jumuiya/wallet/services.py`
- `backend/jumuiya/notifications/services.py`
- `backend/revenue/README.md`
- `backend/revenue/mpesa.py`
- `backend/background_worker.py`
- `backend/jumuiya/biashara/intelligence/jobs/update_market_data.py`
- `render.yaml`
- `docs/research/PLATFORM-AND-BACKEND-ARCHITECTURE.md`
- `docs/BIASHARA_CORE_ZERO_ARCHITECTURE.md`

This is a source-grounded baseline, not a complete line-by-line audit of every route, module, database query or production deployment. Faith/study, original account/authentication internals, every Biashara submodule, every Elimu submodule, media handling and all external-provider integrations still need dedicated deeper passes before their implementation phases.

---

## Final direction

RevelaCode's backend should evolve as one coherent platform with explicit shared contracts and well-isolated domain services—not as a collection of disconnected features. Core-Zero should provide identity, authorization, tenant context, audit, notifications, data integrity, API contracts and synchronization foundations. Elimu, Biashara, Shamba, Community, Faith, Marketplace, Wallet and Revenue should then implement their own domain rules on top of those foundations.

The immediate first engineering task should be **Phase 0: baseline and safety**, followed by Core-Zero. That sequence reduces the risk of building new functionality on top of inconsistent permissions, tenant boundaries, financial records or migration behaviour.
