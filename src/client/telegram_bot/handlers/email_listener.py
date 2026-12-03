"""Email background task."""

from __future__ import annotations

import asyncio
import logging
import os

from telegram_bot import backend_client
from telegram_bot.bot_helpers import bot, get_admin_ids
from telegram_bot.handlers.support_handlers import _send_editorial, _send_support_draft

logger = logging.getLogger(__name__)

__all__ = [
    "deliver",
    "email_listener_task",
]


async def deliver(admin_id: int, items: list[dict]) -> None:
    """Show each inbox item to the admin and confirm it to the backend.

    An item that could not be shown is not confirmed — the backend hands it out again — and does
    not stop the others.
    """
    for item in items:
        try:
            category = item.get("category")
            if category == "tech_support" and item.get("draft"):
                await _send_support_draft(admin_id, item["draft"])
            elif category == "editorial" and item.get("editorial"):
                await _send_editorial(admin_id, item["editorial"])
            elif category == "failed" and item.get("notice"):
                await bot.send_message(admin_id, item["notice"])
            else:
                continue
            await backend_client.ack_inbox(item["uid"])
        except Exception:
            logger.exception("Inbox item uid=%s was not delivered", item.get("uid"))


async def email_listener_task() -> None:
    """Background task: poll for new emails, classify, and send to admin.

    Uses backend API for inbox operations. Polls periodically since
    IMAP IDLE can't go through HTTP.
    """
    admin_ids = get_admin_ids()
    if not admin_ids:
        logger.warning("No admin IDs configured, email listener disabled")
        return
    admin_id = next(iter(admin_ids))
    poll_interval = int(os.getenv("EMAIL_POLL_INTERVAL", "300"))
    logger.info("Email listener started (poll every %ds)", poll_interval)
    while True:
        try:
            result = await backend_client.fetch_unread()
            if result and isinstance(result, list):
                await deliver(admin_id, result)
        except Exception as e:
            logger.exception("Email listener error: %s", e)
        await asyncio.sleep(poll_interval)
