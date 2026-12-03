"""Conversation history as Claude `messages`: the reply chain when the user replied, else the chat's last turns."""

from __future__ import annotations

import json
from datetime import timedelta

from backend.config import HISTORY_MAX_CHARS, HISTORY_MAX_MESSAGES
from backend.infrastructure.repositories.postgres import DbGateway

_MESSAGE_MAX_CHARS = 3000  # one long answer must not push the rest of the dialogue out
_CET = timedelta(hours=1)  # messages.created_at is naive UTC; the system prompt speaks CET


def load_history(db: DbGateway, chat_id: int, reply_to_message_id: int | None = None,
                 reply_to_text: str = "") -> tuple[list[dict], str | None]:
    """Returns (messages, parent_id): parent_id links the new turn into the reply chain it continues.

    Messages start with a user turn and alternate roles. They may end with a user turn —
    `alternate([*messages, new_user_message])` folds the new input into it.
    """
    if not reply_to_message_id:
        return _to_messages(db.get_recent(chat_id, HISTORY_MAX_MESSAGES)), None
    replied = db.get_by_telegram_message_id(chat_id, reply_to_message_id)
    if replied:
        return _to_messages(db.get_reply_chain(replied["id"], depth=HISTORY_MAX_MESSAGES)), replied["id"]
    # The bot message being replied to was never saved (command output, notification): quote it
    recent = _to_messages(db.get_recent(chat_id, HISTORY_MAX_MESSAGES))
    if not reply_to_text:
        return recent, None
    quote = f"[Отвечаю на сообщение бота:]\n{_clip(reply_to_text)}"
    return alternate([*recent, {"role": "user", "content": quote}]), None


def alternate(messages: list[dict]) -> list[dict]:
    """Claude API shape: the first message is from the user, neighbours of one role are glued together."""
    result: list[dict] = []
    for message in messages:
        if result and result[-1]["role"] == message["role"]:
            result[-1] = {"role": message["role"], "content": f"{result[-1]['content']}\n\n{message['content']}"}
        elif result or message["role"] == "user":
            result.append(message)
    return result


def _to_messages(rows: list[dict]) -> list[dict]:
    """Rows oldest first → messages, keeping the newest that fit the character budget."""
    kept: list[dict] = []
    budget = HISTORY_MAX_CHARS
    for row in reversed(rows):
        text = _clip(row["text"].strip())
        if not text:
            continue
        if len(text) > budget:
            break
        budget -= len(text)
        kept.append(_message(row, text))
    return alternate(kept[::-1])


def _message(row: dict, text: str) -> dict:
    if row["type"] == "assistant":
        return {"role": "assistant", "content": text}
    return {"role": "user", "content": f"{_marker(row)}\n{text}"}


def _marker(row: dict) -> str:
    """When the user wrote it, who (in a group) and which run answered — agent_db finds the run in run_logs."""
    meta = _metadata(row)
    author = meta.get("author") if meta.get("channel") == "group" else None  # rows before REP-122 have none
    parts = [
        (row["created_at"] + _CET).strftime("%Y-%m-%d %H:%M"),
        author and author["name"],
        meta.get("run_id") and f"run_id={meta['run_id']}",
    ]
    return f"[{', '.join(p for p in parts if p)}]"


def _metadata(row: dict) -> dict:
    raw = row.get("metadata") or {}
    return raw if isinstance(raw, dict) else json.loads(raw)


def _clip(text: str) -> str:
    return text if len(text) <= _MESSAGE_MAX_CHARS else text[:_MESSAGE_MAX_CHARS] + "… [обрезано]"
