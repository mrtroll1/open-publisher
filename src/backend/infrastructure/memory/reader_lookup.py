"""Find a reader in Redefine and Republic DBs: accounts, subscriptions (web, Tribute, Apple), payments, links."""

from __future__ import annotations

_REDEFINE_USERS = """
SELECT id, email, telegram_id, google_id, facebook_id, media, had_dispute, is_imported, created_at
FROM "user"
WHERE email = lower(%(email)s) OR telegram_id = %(telegram)s
   OR id IN (SELECT user_id FROM tribute_subscription
             WHERE telegram_user_id::text = %(telegram)s OR lower(telegram_username) = lower(%(telegram)s))
"""

_TRIBUTE_COLUMNS = """id, telegram_user_id, telegram_username, user_id, period, price, amount, currency,
status, expires_at, last_event, last_event_at, linked_at, created_at, updated_at"""

_REDEFINE_USER_DETAILS = {
    "subscriptions": """
        SELECT id, type, next_type, currency, status, auto_renewal, start_date, end_date, is_promo, source,
               cancelled_at, created_at, updated_at
        FROM subscription WHERE user_id = %(id)s ORDER BY created_at DESC LIMIT 5""",
    "transactions": """
        SELECT id, subscription_id, parent_id, type, status, amount, currency_amount, currency, with_dispute, created_at
        FROM payment_transaction WHERE user_id = %(id)s ORDER BY created_at DESC LIMIT 10""",
    "payment_methods": """
        SELECT id, kind, masked_number, status, currency, created_at
        FROM payment_method WHERE user_id = %(id)s ORDER BY created_at DESC LIMIT 5""",
    "tribute_subscriptions": f"""
        SELECT {_TRIBUTE_COLUMNS}
        FROM tribute_subscription WHERE user_id = %(id)s OR telegram_user_id::text = %(telegram_id)s""",
    "tribute_payments": """
        SELECT telegram_user_id, user_id, period, price, amount, currency, event, paid_at, expires_at
        FROM tribute_payment WHERE user_id = %(id)s OR telegram_user_id::text = %(telegram_id)s
        ORDER BY paid_at DESC LIMIT 5""",
    "apple_subscriptions": """
        SELECT id, product_id, status, auto_renew_status, purchase_date, expires_date, environment
        FROM apple_iap_subscription WHERE user_id = %(id)s""",
}

_TRIBUTE_UNLINKED = f"""
SELECT {_TRIBUTE_COLUMNS}
FROM tribute_subscription
WHERE user_id IS NULL AND (telegram_user_id::text = %(telegram)s OR lower(telegram_username) = lower(%(telegram)s))
"""

_REPUBLIC_USERS = """
SELECT id, email, email_confirmed, signed_up_at, last_signed_in_at, ban, full_ban, redefine_user_id,
       redefine_subscription_active, redefine_subscription_expires_at, redefine_subscription_synced_at
FROM users
WHERE lower(email) = lower(%(email)s) OR redefine_user_id = ANY(%(redefine_ids)s::text[])
"""


class ReaderLookup:
    """Reads through the read-only query gateways; a missing gateway means that DB is skipped."""

    def __init__(self, republic=None, redefine=None):
        self._republic = republic
        self._redefine = redefine

    def find(self, email: str = "", telegram: str = "") -> dict:
        """Everything known about a reader by email and/or Telegram id or @username."""
        ids = {"email": email.strip() or None, "telegram": telegram.strip().lstrip("@") or None}
        redefine_users = self._redefine_users(ids)
        return {
            "redefine_users": redefine_users,
            "tribute_unlinked": self._redefine.execute(_TRIBUTE_UNLINKED, ids) if self._redefine else [],
            "republic_users": self._republic_users(ids["email"], [str(u["id"]) for u in redefine_users]),
        }

    def _redefine_users(self, ids: dict) -> list[dict]:
        if not self._redefine:
            return []
        users = self._redefine.execute(_REDEFINE_USERS, ids)
        for user in users:
            params = {"id": user["id"], "telegram_id": user["telegram_id"]}
            for key, sql in _REDEFINE_USER_DETAILS.items():
                user[key] = self._redefine.execute(sql, params)
        return users

    def _republic_users(self, email: str | None, redefine_ids: list[str]) -> list[dict]:
        if not self._republic:
            return []
        return self._republic.execute(_REPUBLIC_USERS, {"email": email, "redefine_ids": redefine_ids})
