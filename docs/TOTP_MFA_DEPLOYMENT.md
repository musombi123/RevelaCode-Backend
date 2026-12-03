# RevelaCode multi-factor authentication deployment

RevelaCode supports two second-factor choices for enrolled accounts:

- **Authenticator app (TOTP):** RFC 6238 six-digit codes from Google Authenticator, Microsoft Authenticator, Aegis, and compatible apps.
- **Email code:** a short-lived six-digit code sent to the account's verified email address through the existing Resend integration.

No SMS gateway or paid authenticator subscription is required.

## Configure production secrets

Before enrolling production accounts, set a persistent `MFA_ENCRYPTION_KEY` on the backend service (for example, Render → RevelaCode Backend → Environment). Generate a high-entropy value locally:

    python -c "import secrets; print(secrets.token_urlsafe(48))"

Keep the value stable across deployments. Do not commit it, put it in frontend environment variables, or share it in screenshots. The backend derives its Fernet-compatible key from this value. Changing it without a migration makes existing encrypted authenticator secrets unreadable.

The implementation retains a `JWT_SECRET` compatibility fallback, but a dedicated `MFA_ENCRYPTION_KEY` is recommended.

Email MFA requires the existing backend environment variables:

- `RESEND_API_KEY`
- `EMAIL_FROM` set to a sender/domain verified in Resend

If email delivery is not configured or a message cannot be delivered, the login challenge still permits the authenticator-app method. The backend must never return the email code in an API response.

## User experience

1. A user enables two-step verification in Account & Security, confirms their password, scans the authenticator QR code (or enters the manual key), and verifies a current six-digit code.
2. RevelaCode displays ten single-use recovery codes once. Save them securely and separately from the authenticator device.
3. On a device that has not been trusted, the user signs in with their password and chooses either the email code or authenticator app. Recovery codes remain an emergency fallback.
4. After successful verification, RevelaCode offers an explicit **Trust this device** choice. Trust is never granted automatically. Trust is never granted automatically. A trusted browser/app installation is remembered for **90 days by default**. The lifetime can be configured with `MFA_TRUSTED_DEVICE_DAYS` (1–365 days), and is extended on each successful password login from that device.
5. Subsequent password sign-ins on a trusted device do not prompt for another second factor until trust expires or is revoked. A different browser profile, cleared app data, reinstalled app, or new device has no trusted-device credential and must verify again.
6. Users can review, remove one device, or remove all devices from Account Center → Security → Trusted devices. Revocation takes effect on the next sign-in from that device.

The trusted-device credential is a cryptographically random opaque secret of at least 32 bytes. The backend stores only its SHA-256 hash in the dedicated MongoDB `trusted_devices` collection. Browser clients receive it in an HttpOnly, Secure cookie; native Android clients store it in the encrypted secure-session vault. User-Agent strings and device labels are informational only and never establish trust.

## Security controls

- Email MFA codes are six digits, valid for five minutes, stored only as keyed hashes, and single-use.
- Email resend is limited to one request per 60 seconds.
- MFA challenges expire after five minutes and allow at most five failed code attempts.
- TOTP uses 30-second time steps and a small clock-drift window.
- Recovery codes are stored as hashes and consumed atomically once each.
- Authenticator secrets are encrypted at rest.
- Trusted devices are capped at ten active devices per account.
- Password reset, account ban/lock, and account deletion revoke all trusted-device credentials and increment the session token version. Disabling MFA also revokes every trusted device.
- Login, MFA verification, and trusted-device endpoints are rate-limited.
- Privileged accounts must enroll MFA before accessing protected APIs; trusted-device recognition avoids repeated challenges on an already verified device.
- Protected API requests require a backend-issued JWT with a verified-MFA claim.

## Database migration

Before deploying this release, migrate existing embedded trusted-device hashes into the dedicated collection:

    PYTHONPATH=. python migrations/20261203_trusted_devices.py

The migration is idempotent and copies hashes only; it never reads or writes raw device tokens. The runtime continues accepting legacy embedded device records during rollout, so existing trust remains valid if the migration runs just after deployment. Keep the old embedded array until the deployment has been verified. The app continues to support the legacy `/api/auth/mfa/devices` list/revoke routes while the Account Center uses `/api/auth/trusted-devices`.

## Recovery and operations

- Disabling MFA and rotating recovery codes require the current password and a valid authenticator or recovery code.
- A privileged account that has lost both its authenticator and all recovery codes needs a controlled administrator-assisted recovery process. Do not reset MFA solely because someone can access the account's email.
- Keep backend clocks synchronized.
- Confirm Resend sender verification and delivery logs when users report missing email codes.
- Never log plaintext email codes, authenticator secrets, recovery codes, or trusted-device tokens.
