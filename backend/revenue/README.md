# Jumuiya Revenue Engine: payment-provider setup

The Revenue Engine uses the existing RevelaCode backend identity and Mongo database. It does not create a wallet or a separate database. The paid-subscription path writes a confirmed transaction to `jumuiya_revenue_transactions`, the payment event to `jumuiya_revenue_payment_events`, the checkout to `jumuiya_revenue_mpesa_checkouts`, and the subscription to `jumuiya_revenue_subscriptions`. Hub trials remain in `jumuiya_revenue_trials`.

## M-Pesa Daraja environment

Set these in the **RevelaCode-Backend** deployment environment, never in the frontend or RevelaAI:

| Variable | Purpose |
|---|---|
| `MPESA_ENV` | `sandbox` for tests or `production` for live payments |
| `MPESA_STK_URL` | Required base URL: `https://sandbox.safaricom.co.ke` for sandbox or `https://api.safaricom.co.ke` for production. Must match `MPESA_ENV`. |
| `MPESA_STK_PATH` | Required exact path: `/mpesa/stkpush/v1/processrequest` |
| `MPESA_STK_QUERY_PATH` | Required exact path: `/mpesa/stkpushquery/v1/query` |
| `REVENUE_PAYMENT_PROVIDERS` | Must include `mpesa` to enable production checkout (for example `mpesa`) |
| `MPESA_CONSUMER_KEY` | Daraja app consumer key |
| `MPESA_CONSUMER_SECRET` | Daraja app consumer secret |
| `MPESA_SHORTCODE` | Registered PayBill/Till shortcode |
| `MPESA_PASSKEY` | STK Push passkey supplied for the shortcode |
| `MPESA_CALLBACK_URL` | Public HTTPS URL ending in `/api/revenue/providers/payment-callback` (the route name intentionally avoids Safaricom-restricted callback URL keywords) |
| `MPESA_TRANSACTION_TYPE` | Use `CustomerBuyGoodsOnline` for a Till or `CustomerPayBillOnline` for a PayBill. |
| `MPESA_PARTY_B` | Numeric destination Till/PayBill. For the RevelaCode Till integration set this to `7587189` and use `CustomerBuyGoodsOnline`. Keep `MPESA_SHORTCODE` equal to the BusinessShortCode supplied for the Daraja STK credentials; do not blindly replace it with PartyB. |

Use the exact values supplied by Safaricom for the registered Daraja application and shortcode. Do not use sandbox credentials with production mode or expose keys in the browser. The endpoint URL must be only the official base host (no API path, query, or fragment); the two endpoint path variables must match the paths listed above. The backend rejects missing or mismatched endpoint configuration before enabling checkout. A real payment can be collected once production credentials, callback reachability and the matching registered shortcode are configured.

The backend reports checkout readiness at `GET /api/revenue/admin/billing/status` and in the public plans response. Use the administrator-only `GET /api/revenue/admin/mpesa/health` to test Daraja OAuth; it returns only the environment and pass/fail result, never the token or credentials. Readiness only means the required environment values are present; it does **not** prove a live Daraja payment has succeeded. The administrator-only billing status response includes `mpesa_readiness.checks` and `blocking_reasons`, which identify missing configuration gates without returning credential values. The diagnostic checks configuration shape only; it does not test the credentials with Safaricom or prove that the callback is reachable.

A platform administrator can create a draft subscription plan with `POST /api/revenue/admin/plans` and update/publish it with `PUT /api/revenue/admin/plans/{plan_code}`. The Revenue Center includes the protected plan editor, active subscription/trial summaries, verified payment totals, and the M-Pesa checkout queue. Finance admins can reconcile one checkout with `POST /api/revenue/admin/checkouts/{checkoutRequestId}/refresh`. Pausing a plan remains possible when checkout is disabled; publishing requires production readiness.

## Biashara invoice collection on the same Till

Biashara invoice STK Push uses the shared Daraja credentials and the same Till destination, but has its own callback adapter. Configure `BIASHARA_MPESA_CALLBACK_URL` to the public HTTPS endpoint `https://revelacode-backend.onrender.com/api/jumuiya/biashara/payments/settlement-notice`. The endpoint intentionally avoids provider/callback keywords in the public path. Keep `MPESA_TRANSACTION_TYPE=CustomerBuyGoodsOnline` and `MPESA_PARTY_B=7587189` for the registered RevelaCode Till. Do not change `MPESA_SHORTCODE` or `MPESA_PASSKEY` unless Safaricom's Daraja credentials were issued for a different registered shortcode; those values must match the actual STK BusinessShortCode and passkey.

Shamba premium subscriptions use the central Revenue Engine checkout and its separate `MPESA_CALLBACK_URL`; they do not use the Biashara invoice callback. Biashara invoice payment allocation remains tenant-scoped and occurs only after a correlated Daraja STK Query and callback receipt/amount/payer validation.

## Checkout and confirmation

1. An authenticated client calls `POST /api/revenue/checkout` with only `plan_code` and a Kenyan `phone`, plus an `Idempotency-Key` header. The amount is taken from the backend plan catalogue.
2. The backend creates a tracked checkout record before calling Daraja STK Push.
3. The public callback is `POST /api/revenue/providers/payment-callback` and is treated as a notification. The backend queries the same Daraja `CheckoutRequestID`; only a final successful result for that checkout can activate a subscription. Do not configure the legacy `/providers/mpesa/callback` alias as the callback URL: Safaricom callback URL restrictions reject provider keywords and the readiness check requires the safe `payment-callback` path.
4. Subscription activation and the confirmed revenue transaction are idempotent. A retry repairs a missing transaction-history entry where an earlier successful activation was already recorded.
5. An authenticated customer can poll `GET /api/revenue/checkout/{checkoutRequestId}` (owner-only; the server runs an STK Query fallback after 30 seconds) or call `POST /api/revenue/checkout/{checkoutRequestId}/refresh` to request immediate reconciliation.

A browser redirect, an unsigned callback body, an STK initiation response, or a pending query is not proof of payment. If Daraja returns no final `ResultCode`, checkout remains awaiting verification; it must not grant access.

## Trial and entitlement behavior

Each metered hub offers a one-time 30-day trial: Elimu, Biashara, Shamba, Smart AI, Marketplace and Faith. Community is permanently free and is excluded from trials and member subscriptions because the open hub is supported by sponsored advertising. Trial starts for metered hubs are recorded once per user/hub, and a repeat request cannot reset or extend the saved trial. The backend entitlement service checks the active trial or current paid subscription for designated premium capabilities; Community entitlements are always allowed without querying trials, subscriptions, or billing.

RevelaAI consults the same RevelaCode backend for image generation, document analysis, voice, Live Vision, persistent memory, and USECT-ZERO engineering-tool dispatch. Approved Core Mesh operators also need Smart AI automation entitlement before Genesis tools can execute from chat. A billing-service outage blocks these premium operations but does not block ordinary free text chat.

## Plan publication and current limits

Plans default to `proposed`; those are not approved public prices. A platform administrator must review and publish a monthly or yearly hub plan before it becomes eligible for checkout. The admin Revenue Center exposes the plan status and verified payment totals.

This release does not claim that automatic renewals, payment refunds, advertising campaign fulfilment, marketplace seller settlement/commissions, or stored-value wallet funding are enabled. Monthly, per-term and yearly subscription checkout are the supported Daraja billing intervals. These other revenue lines require their respective fulfillment, accounting and reconciliation contracts before charging customers.

The finance-only accounting journal is available at `GET /api/revenue/admin/ledger/journals`. Each verified subscription payment creates an immutable balanced journal: debit M-PESA clearing (1100), credit deferred subscription revenue (2200). Revenue recognition as service is delivered is a separate accounting event; provider fees and settlement are not fabricated without provider statement data.

RevelaAI storage preference endpoints are `GET /api/revenue/storage/me` and `PUT /api/revenue/storage/me` with `{"mode":"local"}`, `{"mode":"cloud"}`, or `{"mode":"hybrid"}`. Local mode is always available. Cloud/hybrid selection requires an active AI subscription with a positive `storage_quota_gb` and Cloudinary credentials (`CLOUDINARY_URL` or all of `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, and `CLOUDINARY_API_SECRET`). The private storage API is:
- `GET /api/revenue/storage/files` — list the authenticated user's cloud files and usage.
- `POST /api/revenue/storage/files` — upload multipart field `file`; supports image, video, PDF, DOCX, XLSX, PPTX, TXT and CSV files up to 100 MB.
- `GET /api/revenue/storage/files/{file_id}/download` — owner-only, five-minute signed download URL.
- `DELETE /api/revenue/storage/files/{file_id}` — delete the owner's cloud file and release quota.

Uploads are stored using Cloudinary's `authenticated` delivery type; public delivery URLs are never returned. Per-user quota reservations are atomic, and upload failure rolls back the reservation. Listing, downloading and deleting existing files remain available after a subscription expires so users can retrieve or remove their data; new uploads require an active plan and cloud/hybrid mode. Image/PDF/Office file signatures and text encoding are checked, but this release does not include malware scanning. Do not upload executable files or treat content validation as antivirus protection.

The subscription catalogue supports `month`, `term`, and `year` intervals. Term plans carry a bounded `duration_days` value (1–180 days; default 120). Newly added prices remain `proposed` and cannot charge until an administrator explicitly publishes them.

The general signed provider endpoint `POST /api/revenue/providers/verified-payment` is separately available to trusted adapters. It requires `REVENUE_PROVIDER_WEBHOOK_SECRET` (at least 32 characters) and a matching `X-Revenue-Signature: sha256=<HMAC-SHA256(raw request body)>`. Its caller must verify payment with the provider before signing the canonical event. Daraja's direct integration uses its own server-side status query.
