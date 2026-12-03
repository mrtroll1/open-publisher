"""Channel-independent tech support: identify the reader, run the support agent, keep the thread."""

from __future__ import annotations

import json
import logging
import time
import uuid

from backend.brain.prompt_loader import load_template
from backend.commands.support_agent import SupportAgent, SupportCase
from backend.config import CLAUDE_MODEL_FAST
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway
from backend.infrastructure.gateways.repo_gateway import RepoGateway
from backend.infrastructure.repositories.postgres import DbGateway
from backend.infrastructure.repositories.postgres.message_repo import normalize_email_subject
from backend.models import IncomingEmail, SupportDraft

logger = logging.getLogger(__name__)

MAX_LOOKUP_EMAILS = 3
_DIRECTIONS = {"inbound": "<<< входящее", "draft_rejected": "--- черновик, не отправлен"}


def _as_json(data) -> str:
    return json.dumps(data, ensure_ascii=False, default=str, indent=1)


class TechSupportHandler:
    """Turns a support email into a draft: findings, proposed DB fixes and a reply. No email sending."""

    def __init__(self, llm: ClaudeGateway, agent: SupportAgent, db: DbGateway | None = None):
        self._llm = llm
        self._agent = agent
        RepoGateway().ensure_repos()
        self._db = db or DbGateway()
        self._db.init_schema()

    def draft_reply(self, email: IncomingEmail) -> SupportDraft | None:
        """None when the letter was written by a machine and needs no answer."""
        msg_id = self._save_inbound(email)
        who = self._identify(email)
        if who.get("automated"):
            logger.info("Support email uid=%s is automated, no draft", email.uid)
            return None
        draft = SupportDraft(email=email, can_answer=False, draft_reply="",
                             request=self._request(email, msg_id, who))
        draft._inbound_msg_id = msg_id
        self._apply(draft, self._agent.run(draft.request))
        return draft

    def revise(self, draft: SupportDraft, instruction: str) -> None:
        """Redo the draft following the admin's instruction. Unconfirmed DB changes are dropped."""
        draft.instructions.append(instruction)
        self._apply(draft, self._agent.run(draft.request + self._revision(draft)))

    def execute_actions(self, draft: SupportDraft) -> None:
        self._agent.execute(draft.pending_actions())

    @staticmethod
    def _apply(draft: SupportDraft, case: SupportCase) -> None:
        draft.draft_reply, draft.findings, draft.can_answer = case.reply, case.findings, case.can_answer
        draft.actions = [a for a in draft.actions if a.result] + case.actions
        draft.run_id = case.run_id
        logger.info("Support agent run %s for uid=%s: can_answer=%s, actions=%d",
                    case.run_id, draft.email.uid, case.can_answer, len(case.actions))

    def _save_inbound(self, email: IncomingEmail) -> str:
        # A retry after a failed attempt: the letter is already in the thread.
        existing = self._db.find_inbound_email(email.uid)
        if existing:
            return existing
        parent_id = self._db.find_email_parent(
            in_reply_to=email.in_reply_to, subject=email.subject,
        )
        sender = self._db.get_or_create_by_email(email.from_addr)
        return self._db.save_message(
            text=email.body, environment="email", type="user",
            user_id=sender["id"], parent_id=parent_id,
            metadata=self._inbound_metadata(email),
        )

    @staticmethod
    def _inbound_metadata(email: IncomingEmail) -> dict:
        return {
            "email_message_id": email.message_id,
            "from": email.from_addr, "to": email.to_addr,
            "subject": email.subject, "date": email.date,
            "in_reply_to": email.in_reply_to or "",
            "normalized_subject": normalize_email_subject(email.subject),
            "direction": "inbound", "uid": email.uid,
        }

    # --- Agent input ---

    def _request(self, email: IncomingEmail, msg_id: str, who: dict) -> str:
        history = self._db.get_thread_history(msg_id)
        emails = (who.get("emails") or [email.reply_to or email.from_addr])[:MAX_LOOKUP_EMAILS]
        telegram = who.get("telegram") or ""
        found = [
            f"### find_reader(email={addr!r}, telegram={telegram!r})\n"
            + _as_json(self._agent.lookup.find(addr, telegram))
            for addr in emails
        ]
        return "\n\n".join(filter(None, [
            "## Письмо\n" + self._email_text(email),
            self._format_thread(history) if len(history) > 1 else "",
            "## Что уже найдено\n" + "\n\n".join(found),
        ]))

    @staticmethod
    def _email_text(email: IncomingEmail) -> str:
        return (f"From: {email.from_addr}\nReply-To: {email.reply_to}\nTo: {email.to_addr}\n"
                f"Date: {email.date}\nSubject: {email.subject}\n\n{email.body}")

    @staticmethod
    def _revision(draft: SupportDraft) -> str:
        done = "\n".join(f"- [{a.db}] {a.sql} — {a.result}" for a in draft.actions if a.result)
        instructions = "\n".join(f"{i}. {text}" for i, text in enumerate(draft.instructions, 1))
        return "\n\n".join(filter(None, [
            "",
            "## Твой предыдущий разбор\n" + draft.findings,
            "## Твой предыдущий черновик ответа\n" + draft.draft_reply,
            "## Уже выполненные изменения в базах\n" + done if done else "",
            "## Указания Луки\n" + instructions,
            "Переделай разбор и ответ по последнему указанию, учитывая предыдущие. Предложенные, но не "
            "подтверждённые изменения сброшены: если они всё ещё нужны, предложи их заново.",
        ]))

    def save_outbound(self, _uid: str, draft: SupportDraft) -> None:
        inbound_id = getattr(draft, "_inbound_msg_id", None)
        if not inbound_id:
            return
        self._db.save_message(
            text=draft.draft_reply, environment="email", type="assistant",
            parent_id=inbound_id,
            metadata={
                "email_message_id": f"<outbound-{uuid.uuid4().hex}>",
                "from": draft.email.to_addr,
                "to": draft.email.reply_to or draft.email.from_addr,
                "subject": draft.email.subject,
                "direction": "outbound",
                "normalized_subject": normalize_email_subject(draft.email.subject),
            },
        )

    def discard(self, _uid: str, draft: SupportDraft | None = None) -> None:
        if not draft:
            return
        inbound_id = getattr(draft, "_inbound_msg_id", None)
        if inbound_id:
            self._db.save_message(
                text=draft.draft_reply, environment="email", type="assistant",
                parent_id=inbound_id,
                metadata={
                    "email_message_id": f"<draft-rejected-{uuid.uuid4().hex}>",
                    "direction": "draft_rejected",
                    "normalized_subject": normalize_email_subject(draft.email.subject),
                },
            )

    def _identify(self, email: IncomingEmail) -> dict:
        """Cheap pass before the agent: is there a person to answer, and how to find them."""
        prompt = load_template("email/support-identify.md", {"EMAIL": self._email_text(email)})
        t0 = time.time()
        result = self._llm.call(prompt, CLAUDE_MODEL_FAST)
        self._db.save_message(
            text=prompt, environment="email", type="system",
            metadata={"task": "SUPPORT_TRIAGE", "model": CLAUDE_MODEL_FAST,
                      "result": json.dumps(result), "latency_ms": int((time.time() - t0) * 1000)},
        )
        return result

    @staticmethod
    def _format_thread(history: list[dict]) -> str:
        lines = ["## История переписки"]
        for msg in history:
            meta = msg.get("metadata") or {}
            direction = _DIRECTIONS.get(meta.get("direction"), ">>> исходящее")
            from_addr = meta.get("from", "")
            date = meta.get("date", "")
            subject = meta.get("subject", "")
            lines.append(f"\n[{direction}] От: {from_addr} | {date}")
            lines.append(f"Тема: {subject}")
            lines.append(msg["text"] or "")
        return "\n".join(lines)
