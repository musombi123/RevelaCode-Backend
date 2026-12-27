"""Immutable double-entry journal for verified RevelaCode subscription payments.

Provider callbacks never write arbitrary journal lines. Only the verified
subscription activation path calls post_subscription_payment(), which creates
a balanced, idempotent journal entry in the existing Mongo database.
"""
from __future__ import annotations

import hashlib
from decimal import Decimal, InvalidOperation

from pymongo import ASCENDING, DESCENDING
from pymongo.errors import DuplicateKeyError

from backend.jumuiya.core.audit import now_utc
from backend.jumuiya.core.database import collection

JOURNALS_COLLECTION = "jumuiya_accounting_journals"
_INDEX_READY = False


class AccountingJournalError(ValueError):
    """Raised when a verified payment cannot be safely journaled."""


def _journals():
    global _INDEX_READY
    rows = collection(JOURNALS_COLLECTION)
    if not _INDEX_READY:
        rows.create_index("journal_key", unique=True, name="uq_accounting_journal_key")
        rows.create_index([("posted_at", DESCENDING)], name="ix_accounting_journal_posted")
        rows.create_index([("source_type", ASCENDING), ("source_reference", ASCENDING)])
        _INDEX_READY = True
    return rows


def post_subscription_payment(event: dict, plan: dict, subscription: dict) -> dict:
    """Post cash received against deferred subscription revenue exactly once.

    Revenue is not recognised immediately because the service is delivered
    over the subscription period. Later recognition entries can release the
    deferred balance as the service is provided.
    """
    provider = str(event.get("provider") or "").strip().lower()
    provider_reference = str(event.get("provider_transaction_id") or "").strip()
    currency = str(event.get("currency") or "KES").strip().upper()
    if not provider or not provider_reference or currency != "KES":
        raise AccountingJournalError("A verified provider reference and KES currency are required.")

    try:
        amount = Decimal(str(event.get("amount")))
    except (InvalidOperation, TypeError, ValueError):
        raise AccountingJournalError("The verified payment amount is invalid.") from None
    if not amount.is_finite() or amount <= 0 or amount.quantize(Decimal("0.01")) != amount:
        raise AccountingJournalError("The verified payment amount must be positive and have two decimal places.")

    journal_key = hashlib.sha256(f"{provider}:{provider_reference}".encode("utf-8")).hexdigest()
    rows = _journals()
    existing = rows.find_one({"journal_key": journal_key})
    if existing:
        if (
            str(existing.get("amount")) != f"{amount:.2f}"
            or existing.get("provider") != provider
            or existing.get("provider_reference") != provider_reference
            or existing.get("user_id") != str(event.get("user_id") or "")
            or existing.get("owner_type", "user") != str(subscription.get("owner_type") or "user")
            or existing.get("owner_id", existing.get("user_id", "")) != str(subscription.get("owner_id") or event.get("user_id") or "")
        ):
            raise AccountingJournalError("The provider reference conflicts with an existing accounting journal.")
        return existing

    now = now_utc()
    document = {
        "journal_key": journal_key,
        "journal_number": "RCJ-" + journal_key[:16].upper(),
        "source_type": "subscription_payment",
        "source_reference": provider_reference,
        "provider": provider,
        "provider_reference": provider_reference,
        "provider_receipt": str(event.get("receipt") or "").strip()[:128] or None,
        "user_id": str(event.get("user_id") or ""),
        "payer_user_id": str(event.get("user_id") or ""),
        "owner_type": str(subscription.get("owner_type") or "user"),
        "owner_id": str(subscription.get("owner_id") or event.get("user_id") or ""),
        "hub": str(plan.get("hub") or subscription.get("hub") or ""),
        "plan_code": str(plan.get("code") or event.get("plan_code") or ""),
        "subscription_id": str(subscription.get("_id") or ""),
        "currency": currency,
        "amount": f"{amount:.2f}",
        "entries": [
            {
                "account_code": "1100",
                "account_name": "M-PESA clearing",
                "side": "debit",
                "amount": f"{amount:.2f}",
            },
            {
                "account_code": "2200",
                "account_name": "Deferred subscription revenue",
                "side": "credit",
                "amount": f"{amount:.2f}",
            },
        ],
        "total_debits": f"{amount:.2f}",
        "total_credits": f"{amount:.2f}",
        "status": "posted",
        "posted_at": now,
        "created_at": now,
        "immutable": True,
    }
    try:
        result = rows.insert_one(document)
        document["_id"] = result.inserted_id
    except DuplicateKeyError:
        existing = rows.find_one({"journal_key": journal_key})
        if not existing or str(existing.get("amount")) != f"{amount:.2f}":
            raise AccountingJournalError("The journal could not be safely reconciled.") from None
        return existing
    return document


def list_journals(*, page: int = 1, per_page: int = 25, hub: str | None = None) -> dict:
    if isinstance(page, bool) or page < 1:
        raise ValueError("Page must be a positive integer.")
    if isinstance(per_page, bool) or not 1 <= per_page <= 100:
        raise ValueError("per_page must be between 1 and 100.")
    query = {"status": "posted"}
    if hub:
        query["hub"] = str(hub).strip().lower()
    rows = _journals()
    total = rows.count_documents(query)
    items = []
    for row in rows.find(query).sort("posted_at", DESCENDING).skip((page - 1) * per_page).limit(per_page):
        items.append({
            "journal_number": row.get("journal_number"),
            "source_type": row.get("source_type"),
            "source_reference": row.get("source_reference"),
            "provider_receipt": row.get("provider_receipt"),
            "user_id": row.get("user_id"),
            "payer_user_id": row.get("payer_user_id") or row.get("user_id"),
            "owner_type": row.get("owner_type") or "user",
            "owner_id": row.get("owner_id") or row.get("user_id"),
            "hub": row.get("hub"),
            "plan_code": row.get("plan_code"),
            "currency": row.get("currency"),
            "amount": row.get("amount"),
            "entries": row.get("entries", []),
            "total_debits": row.get("total_debits"),
            "total_credits": row.get("total_credits"),
            "posted_at": row.get("posted_at").isoformat() if hasattr(row.get("posted_at"), "isoformat") else row.get("posted_at"),
        })
    return {
        "items": items,
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "pages": (total + per_page - 1) // per_page,
        },
    }
