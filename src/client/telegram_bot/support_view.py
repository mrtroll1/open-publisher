"""How a support draft looks to the admin: message text and buttons. Pure — no Telegram calls."""

from __future__ import annotations

from telegram_bot import replies

_TG_LIMIT = 4096


def _is_pending(action: dict) -> bool:
    return not action["result"]


def _format_actions(actions: list[dict]) -> str:
    if not actions:
        return ""
    pending = any(_is_pending(a) for a in actions)
    header = replies.tech_support.actions_header if pending else replies.tech_support.actions_done_header
    lines = [
        replies.tech_support.action.format(n=n, db=a["db"], reason=a["reason"], sql=a["sql"],
                                           outcome=a["result"] or f"затронет строк: {a['rows']}")
        for n, a in enumerate(actions, 1)
    ]
    return "\n".join([header, *lines])


def _draft_header(draft: dict) -> str:
    if not draft["draft_reply"]:
        return replies.tech_support.draft_header_no_reply
    return replies.tech_support.draft_header if draft.get("can_answer") else replies.tech_support.draft_header_uncertain


def format_draft_text(draft: dict) -> str:
    header = f"From: {draft['from_addr']}\n"
    reply_to = draft.get("reply_to", "")
    if reply_to and reply_to != draft["from_addr"]:
        header += f"Reply-To: {reply_to}\n"
    findings = f"{replies.tech_support.findings_header}\n{draft['findings']}" if draft.get("findings") else ""
    text = "\n\n".join(filter(None, [
        f"{header}Subject: {draft['subject']}\n\n{draft['body']}",
        findings,
        _format_actions(draft.get("actions", [])),
        f"{_draft_header(draft)}\n{draft['draft_reply']}".strip(),
        replies.tech_support.reply_hint,
    ]))
    return text[:_TG_LIMIT]


def draft_buttons(draft: dict) -> list[tuple[str, str]]:
    """(label, callback_data) pairs. The reply is written as if the DB fixes are done,
    so it can be sent only once they are confirmed and executed."""
    uid = draft["uid"]
    buttons = []
    if any(_is_pending(a) for a in draft.get("actions", [])):
        buttons.append((replies.tech_support.btn_execute, f"support:exec:{uid}"))
    elif draft["draft_reply"]:
        buttons.append((replies.tech_support.btn_send, f"support:send:{uid}"))
    buttons.append((replies.tech_support.btn_skip, f"support:skip:{uid}"))
    return buttons
