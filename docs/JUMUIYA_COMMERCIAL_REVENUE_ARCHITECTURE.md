# Jumuiya Commercial Revenue Architecture

## Objective

Build one production revenue system for RevelaCode's connected hubs. A single configured M-Pesa Daraja integration and Till collect payments, while every payment retains its product, beneficiary, payer, tenant, purpose, and accounting attribution.

The system must not make payment synonymous with trust, ownership, or authorization.

## Commercial domains

| Domain | Billable object | Payer | Beneficiary / owner | Fulfilment |
|---|---|---|---|---|
| Elimu | Institutional subscription | Owner or authorised officer | School/institution | School entitlement; never a staff-member subscription |
| Jumuiya Community | Optional verification application fee | Applicant | Member, organisation, or community entity | Review workflow; badge only after approval |
| Shamba | Farmer premium subscription | Farmer | Farmer account / eligible farm workspace | Premium Shamba entitlements |
| Shamba | Loyalty recognition | Not a separate payment by default | Eligible farmer | Earned badge based on published eligibility rules; subscription alone is insufficient |
| Biashara | Business subscription | Authorised business payer | Business tenant | Business-scoped entitlements |
| Biashara | Business verification application | Business / authorised payer | Business entity | Independent review; subscription does not imply verification |

## Core invariants

1. One Daraja integration may collect all supported payments, but every checkout has an immutable product type, purpose, beneficiary type, beneficiary ID, payer user ID, hub, currency, and server-derived amount.
2. The backend derives tenant ownership and permissions from authenticated membership. A client-supplied school or business ID is never sufficient authorization.
3. Elimu subscriptions belong to the school. School staff consume school entitlements through active membership and their existing role permissions. Staff are not individually charged for institutional access.
4. Community remains free to join and use. Verification is an optional, separately priced service; paying the application fee creates a review case, not a verified badge.
5. Shamba premium subscription status is not proof of farmer identity, land ownership, produce quality, or legal standing. Loyalty recognition is earned under published, auditable criteria.
6. Biashara subscription status is not business verification. Business verification remains a separate evidence and review workflow.
7. A verified payment requires an independent Daraja STK Query result tied to the stored checkout. A callback, browser redirect, or STK initiation response alone never fulfils an order.
8. Each provider receipt/reference is idempotent across payment events, orders, subscriptions, badges, and accounting journals. A provider reference cannot be reused for a different payer, purpose, beneficiary, amount, or currency.
9. Every payment records payer separately from beneficiary. Revenue attribution is by product/hub and tenant; customer funds, tenant trading revenue, platform subscription revenue, and verification fees remain distinct.
10. Verification decisions are reviewable, auditable, revocable for cause, and never automatically approved by payment. Paid service refunds and verification status changes are separate decisions.
11. Prices remain draft until explicitly approved and published. No guessed fees or unapproved charges are enabled.
12. Existing free essential access is preserved. Expiry or failed renewal removes only the paid entitlements governed by the relevant plan.

## Target data model

### Checkout / payment order

- order ID, checkout request ID, merchant request ID
- product type: subscription or verification application
- purpose: Elimu subscription, Shamba subscription, Biashara subscription, Community verification, or Biashara verification
- beneficiary type: school, farmer, business, Community member, or Community organisation
- beneficiary ID
- payer user ID
- hub, plan code (subscription only), amount, currency
- status, idempotency key, immutable plan/product snapshot
- provider receipt, verification evidence, timestamps, reconciliation state

### Subscription

A subscription has an explicit owner type and owner ID; it is not inherently owned by the person who paid. For Elimu, owner type is school. For Biashara, owner type is business. For Shamba, owner type is farmer unless the product model later introduces a farm-organisation owner.

### Verification application and badge

A verification application records the subject, applicant, payer, fee order, evidence checklist, reviewer, decision, reason, timestamps, and history. Badge issuance is a separate event referencing an approved application or an earned loyalty rule. Badge state includes pending, active, suspended, revoked, and expiry where applicable. Public badge verification exposes only a minimal safe projection.

## Delivery sequence

1. Elimu institutional subscription ownership, checkout fencing, verified activation, membership entitlement inheritance, audit trail, and staff non-billing guarantees.
2. Shared one-time commerce order lifecycle on the same Daraja adapter, with payer/beneficiary separation and immutable accounting attribution.
3. Community paid verification application and public badge validation, while keeping ordinary Community membership free.
4. Shamba premium farmer plans and earned loyalty recognition, without pay-to-verify shortcuts.
5. Biashara business-owned subscriptions and separately paid/reviewed verification.
6. Revenue reporting, reconciliation, refunds, expiry handling, and frontend entry points for each hub.

## Release gates

- Unit and integration tests for authorization, idempotency, tenant isolation, provider verification, accounting attribution, and duplicate callback/reconciliation.
- No sandbox transaction may activate production entitlements or create production revenue.
- No live checkout is published until its exact price, terms, fulfilment policy, and Daraja production readiness are approved.
- Frontend integration follows backend contracts and remains a separate reviewed change.
