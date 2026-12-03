"""Inbox — approval workflow state and deterministic methods.

LLM classify/assess stays in brain/dynamic.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass

from backend.brain.dynamic.assess_editorial import AssessEditorial
from backend.brain.dynamic.classify_inbox import ClassifyInbox
from backend.commands.draft_support import TechSupportHandler
from backend.config import (
    AUTOMATED_SENDERS,
    CHIEF_EDITOR_EMAIL,
    EMAIL_MAX_ITEMS_PER_POLL,
    EMAIL_POLL_BUDGET,
    SUPPORT_ADDRESSES,
)
from backend.infrastructure.gateways.email_gateway import EmailGateway
from backend.infrastructure.repositories.postgres import DbGateway
from backend.models import EditorialItem, InboxCategory, IncomingEmail, PendingItem, SupportDraft

logger = logging.getLogger(__name__)

FAILURES_BEFORE_NOTICE = 3  # the admin is told once, on this failed attempt
# An item the bot did not confirm is handed out again. A bot that never confirms (an older
# version) gets it MAX_HAND_OUTS times in all.
REDELIVER_AFTER = 600  # seconds
MAX_HAND_OUTS = 3


@dataclass
class _Delivery:
    item: PendingItem
    handed_out: int = 0
    last: float = 0.0


def is_automated(email: IncomingEmail) -> bool:
    """Notifications, monitoring and auto-replies: nobody to answer, so no LLM.

    Our own contact forms send from the support addresses on behalf of a reader — never automated.
    """
    sender = email.from_addr.lower()
    if sender in SUPPORT_ADDRESSES:
        return False
    return email.auto_submitted or any(re.search(pattern, sender) for pattern in AUTOMATED_SENDERS)


class InboxWorkflow:
    """Approval workflow state and deterministic routing for inbox items."""

    def __init__(self, tech_support: TechSupportHandler,
                 email_gw: EmailGateway | None = None, db: DbGateway | None = None,
                 classifier: ClassifyInbox | None = None,
                 assessor: AssessEditorial | None = None):
        self._tech_support = tech_support
        self._email_gw = email_gw or EmailGateway()
        self._db = db or DbGateway()
        self._classifier = classifier
        self._assessor = assessor
        self._pending_support: dict[str, SupportDraft] = {}
        self._pending_editorial: dict[str, EditorialItem] = {}
        self._poll_lock = threading.Lock()
        self._outbox: dict[str, _Delivery] = {}

    # --- Full process flow ---

    def process(self, email: IncomingEmail) -> PendingItem | None:
        """Classify and handle an incoming email. Returns pending item or None."""
        if is_automated(email):
            logger.info("Skipping automated email from %s: %s", email.from_addr, email.subject)
            return None
        category = self.classify_by_address(email)
        if category == "unknown" and self._classifier:
            result = self._classifier.run(email.as_text(), {})
            category = result.get("category", "ignore")
        if category == InboxCategory.TECH_SUPPORT:
            return self._handle_support(email)
        if category == InboxCategory.EDITORIAL:
            return self._handle_editorial(email)
        return None

    def _handle_support(self, email: IncomingEmail) -> PendingItem | None:
        if email.uid in self._pending_support:
            return None
        draft = self._tech_support.draft_reply(email)
        return self.register_support_draft(email, draft) if draft else None

    def _handle_editorial(self, email: IncomingEmail) -> PendingItem | None:
        if not CHIEF_EDITOR_EMAIL or not self._assessor:
            return None
        result = self._assessor.run(email.as_text(), {})
        if not result.get("forward", False):
            return None
        item = EditorialItem(email=email, reply_to_sender=result.get("reply", ""))
        return self.register_editorial(email, item)

    # --- Deterministic classification ---

    def classify_by_address(self, email: IncomingEmail) -> str:
        """Rule-based classification by recipient address."""
        if email.to_addr in SUPPORT_ADDRESSES:
            return InboxCategory.TECH_SUPPORT
        return "unknown"

    # --- Support handling (deterministic parts) ---

    def register_support_draft(self, email: IncomingEmail, draft: SupportDraft) -> PendingItem:
        decision_id = self._db.save_message(
            text=draft.draft_reply, environment="email", type="system",
            metadata={"task": "SUPPORT_ANSWER", "status": "PENDING",
                      "input_message_ids": [email.message_id], **self._agent_metadata(draft)},
        )
        draft.decision_id = decision_id
        self._pending_support[email.uid] = draft
        return PendingItem(category=InboxCategory.TECH_SUPPORT, uid=email.uid, draft=draft)

    def is_support_pending(self, uid: str) -> bool:
        return uid in self._pending_support

    # --- Editorial handling (deterministic parts) ---

    def register_editorial(self, email: IncomingEmail, item: EditorialItem) -> PendingItem:
        decision_id = self._db.save_message(
            text=item.reply_to_sender or "", environment="email", type="system",
            metadata={"task": "ARTICLE_APPROVAL", "status": "PENDING",
                      "input_message_ids": [email.message_id]},
        )
        item.decision_id = decision_id
        self._pending_editorial[email.uid] = item
        return PendingItem(category=InboxCategory.EDITORIAL, uid=email.uid, editorial=item)

    # --- Approval: tech support ---

    def approve_support(self, uid: str) -> SupportDraft | None:
        draft = self._pending_support.pop(uid, None)
        if not draft:
            return None
        em = draft.email
        try:
            self._email_gw.send_reply(
                em.reply_to or em.from_addr, em.subject,
                draft.draft_reply, em.message_id, from_addr=em.to_addr,
            )
        except Exception:
            # Not sent, or sent with the answer lost: the draft stays for the admin to decide.
            self._pending_support[uid] = draft
            raise
        if draft.decision_id:
            self._db.update_metadata(draft.decision_id, {"status": "APPROVED", "decided_by": "admin", "output": draft.draft_reply})
        self._email_gw.mark_read(uid)
        self._tech_support.save_outbound(uid, draft)
        return draft

    def revise_support(self, uid: str, instruction: str) -> SupportDraft | None:
        """Admin replied to the draft: redo it following the instruction."""
        draft = self._pending_support.get(uid)
        if not draft:
            return None
        self._tech_support.revise(draft, instruction)
        self._db.update_metadata(draft.decision_id, self._agent_metadata(draft))
        return draft

    def execute_support_actions(self, uid: str) -> SupportDraft | None:
        """Admin confirmed the proposed DB changes: run them."""
        draft = self._pending_support.get(uid)
        if not draft:
            return None
        self._tech_support.execute_actions(draft)
        self._db.update_metadata(draft.decision_id, self._agent_metadata(draft))
        return draft

    @staticmethod
    def _agent_metadata(draft: SupportDraft) -> dict:
        return {"findings": draft.findings, "run_id": draft.run_id, "instructions": draft.instructions,
                "actions": [a.model_dump() for a in draft.actions]}

    def skip_support(self, uid: str) -> None:
        draft = self._pending_support.pop(uid, None)
        if draft and draft.decision_id:
            self._db.update_metadata(draft.decision_id, {"status": "REJECTED", "decided_by": "admin"})
        self._tech_support.discard(uid, draft=draft)

    def get_pending_support(self, uid: str) -> SupportDraft | None:
        return self._pending_support.get(uid)

    # --- Approval: editorial ---

    def approve_editorial(self, uid: str) -> EditorialItem | None:
        item = self._pending_editorial.pop(uid, None)
        if not item:
            return None
        if item.decision_id:
            self._db.update_metadata(item.decision_id, {"status": "APPROVED", "decided_by": "admin"})
        self._forward_to_editor(item.email)
        if item.reply_to_sender:
            self._email_gw.send_reply(
                item.email.reply_to or item.email.from_addr,
                f"Re: {item.email.subject}", item.reply_to_sender,
            )
        self._email_gw.mark_read(uid)
        return item

    def skip_editorial(self, uid: str) -> None:
        item = self._pending_editorial.pop(uid, None)
        if item and item.decision_id:
            self._db.update_metadata(item.decision_id, {"status": "REJECTED", "decided_by": "admin"})

    def get_pending_editorial(self, uid: str) -> EditorialItem | None:
        return self._pending_editorial.get(uid)

    # --- Email access (used by listener) ---

    def poll(self) -> list[PendingItem]:
        """Handle the unread letters not handled yet. Returns the items to show to the admin.

        A letter counts as handled only after process() went through: one that failed is left for a
        later poll and does not stop the others. An item is handed out until the bot confirms it
        with ack(): the response of a poll may never reach the bot.
        """
        if not self._poll_lock.acquire(blocking=False):
            logger.info("Gmail poll skipped: the previous one is still running")
            return []
        try:
            self._handle_unread()
            return self._hand_out()
        finally:
            self._poll_lock.release()

    def ack(self, uid: str) -> None:
        """The bot has shown the item to the admin."""
        self._outbox.pop(uid, None)

    def _handle_unread(self) -> None:
        unread = self._email_gw.list_unread_ids()
        skip = self._db.emails_to_skip(unread)
        todo = [uid for uid in unread if uid not in skip]
        logger.info("Gmail poll: %d unread, %d to handle", len(unread), len(todo))
        deadline = time.monotonic() + EMAIL_POLL_BUDGET
        created = 0
        for n, uid in enumerate(todo):
            if created >= EMAIL_MAX_ITEMS_PER_POLL or time.monotonic() > deadline:
                logger.info("Gmail poll: %d letters left for the next poll", len(todo) - n)
                break
            email = None
            try:
                email = self._email_gw.fetch(uid)
                item = self.process(email)
                if item:
                    self._outbox[uid] = _Delivery(item)
                    created += 1
                self._db.mark_email_processed(uid, item.category if item else "ignored")
            except Exception as e:
                logger.exception("Email uid=%s failed, will be retried", uid)
                self._record_failure(uid, email, e)

    def _record_failure(self, uid: str, email: IncomingEmail | None, error: Exception) -> None:
        try:
            attempt = self._db.mark_email_failed(uid, repr(error))
        except Exception:
            logger.exception("Email uid=%s: the failure was not recorded", uid)
            return
        # A draft that exists is the better news: the letter is only handled again, nobody is told.
        if attempt == FAILURES_BEFORE_NOTICE and uid not in self._outbox:
            letter = f"письмо от {email.from_addr}, тема «{email.subject}»" if email else f"письмо {uid} (не скачалось из Gmail)"
            notice = (f"Не удалось обработать {letter}. Попыток: {attempt}, ошибка: {repr(error)[:500]}.\n"
                      "Попытки продолжаются, письмо остаётся непрочитанным в Gmail.")
            self._outbox[uid] = _Delivery(PendingItem(category=InboxCategory.FAILED, uid=uid, notice=notice))

    def _hand_out(self) -> list[PendingItem]:
        """Items not confirmed by the bot: new ones at once, the others again after a pause, a few times."""
        now = time.monotonic()
        due = []
        for uid, delivery in list(self._outbox.items()):
            if not self._waits_for_admin(delivery.item):
                self._outbox.pop(uid, None)
                continue
            if delivery.handed_out and now - delivery.last < REDELIVER_AFTER:
                continue
            delivery.handed_out += 1
            delivery.last = now
            due.append(delivery.item)
            if delivery.handed_out >= MAX_HAND_OUTS:
                self._outbox.pop(uid, None)
        return due

    def _waits_for_admin(self, item: PendingItem) -> bool:
        if item.category == InboxCategory.TECH_SUPPORT:
            return item.uid in self._pending_support
        if item.category == InboxCategory.EDITORIAL:
            return item.uid in self._pending_editorial
        return True

    def idle_wait(self, timeout: int = 300) -> bool:
        return self._email_gw.idle_wait(timeout)

    # --- Internal ---

    def _forward_to_editor(self, email: IncomingEmail) -> None:
        body = (
            f"Переслано автоматически.\n\n"
            f"От: {email.from_addr}\n"
            f"Тема: {email.subject}\n"
            f"Дата: {email.date}\n\n"
            f"{email.body}"
        )
        self._email_gw.send_reply(
            CHIEF_EDITOR_EMAIL,
            f"Fwd: {email.subject}",
            body,
        )


