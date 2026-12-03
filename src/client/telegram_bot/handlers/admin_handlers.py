"""Thin admin handlers — delegate to backend /interact, render response."""

from __future__ import annotations

import base64
import logging
from datetime import datetime

from aiogram import types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext

from telegram_bot import backend_client, replies
from telegram_bot.bot_helpers import bot
from telegram_bot.chat_history import fetch_chat_messages
from telegram_bot.commands import ADMIN, ALL, Command
from telegram_bot.config import TELEGRAM_API_ID, TELEGRAM_SESSION
from telegram_bot.handler_utils import (
    ThinkingMessage,
    _admin_reply_map,
    _kedit_pending,
    _support_draft_map,
    parse_month_arg,
    resolve_environment_record,
    send_typing,
)
from telegram_bot.handlers.conversation_handlers import _handle_nl_reply, handle_kedit_reply
from telegram_bot.handlers.support_handlers import _send_support_draft
from telegram_bot.renderer import render

logger = logging.getLogger(__name__)

__all__ = [
    "_handle_draft_reply",
    "awaits_exact_reply",
    "cmd_articles",
    "cmd_budget",
    "cmd_chatid",
    "cmd_env_summarize",
    "cmd_generate",
    "cmd_generate_invoices",
    "cmd_invoices",
    "cmd_lookup",
    "cmd_orphan_contractors",
    "cmd_send_global_invoices",
    "cmd_send_legium_links",
    "cmd_upload_spletnik",
    "cmd_upload_to_airtable",
    "handle_admin_reply",
]


def _interact_context(message: types.Message) -> dict:
    return {"user_id": message.from_user.id, "chat_id": message.chat.id,
            "is_admin": True, "admin_ids": []}


async def _interact_cmd(message: types.Message, state: FSMContext,
                        action: str, extra_payload: dict | None = None) -> None:
    args = message.text.split(maxsplit=1)
    payload = {"text": args[1].strip() if len(args) > 1 else ""}
    if extra_payload:
        payload.update(extra_payload)
    thinking: ThinkingMessage | None = None

    async def _on_progress(stage: str, detail: str) -> None:
        nonlocal thinking
        txt = detail or stage
        if thinking is None:
            thinking = ThinkingMessage(message, txt)
            await thinking.__aenter__()
        else:
            await thinking.update(txt)

    result = await backend_client.interact_stream(
        action=action, payload=payload,
        context=_interact_context(message), on_progress=_on_progress,
    )
    if thinking:
        await thinking.__aexit__(None, None, None)
    await render(message, state, result)


# ── Coupled commands (delegated to backend /interact) ────────────────

@Command("generate", ADMIN, "Сгенерировать документ на оплату (проформу или счёт-оферту) для контрагента",
         returns="PDF документа; рублёвый счёт — с просьбой ответить ссылкой из Легиума",
         usage="<имя> [YYYY-MM]", example="/generate Иванов 2026-11")
async def cmd_generate(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_generate")


@Command("articles", ADMIN, "Статьи контрагента за месяц",
         returns="список публикаций контрагента за месяц (по умолчанию — прошлый)",
         usage="<имя> [YYYY-MM]", example="/articles Иванов 2026-11", group=ALL)
async def cmd_articles(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_articles")


@Command("lookup", ADMIN, "Информация о контрагенте (автор, редактор, корректор…)",
         returns="карточка контрагента: тип, роль, издания, email, привязан ли Telegram, есть ли банковские данные",
         usage="<имя>", example="/lookup Иванов", group=ALL)
async def cmd_lookup(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_lookup")


@Command("generate_invoices", ADMIN, "Сгенерировать счета за месяц всем контрагентам из бюджета",
         returns="сводка: сколько счетов создано по типам и какие ошибки (без месяца — за прошлый)",
         usage="[YYYY-MM]", example="/generate_invoices 2026-10")
async def cmd_generate_invoices(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_batch_generate")


@Command("send_global_invoices", ADMIN,
         "Отправить контрагентам в Telegram неотправленные проформы (EUR) за месяц",
         returns="сколько проформ отправлено (без месяца — за прошлый)",
         usage="[YYYY-MM]", example="/send_global_invoices 2026-10")
async def cmd_send_global_invoices(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_send_global")


@Command("send_legium_links", ADMIN,
         "Отправить контрагентам в Telegram сохранённые ссылки на Легиум за месяц",
         returns="сколько ссылок отправлено (без месяца — за прошлый)",
         usage="[YYYY-MM]", example="/send_legium_links 2026-10")
async def cmd_send_legium_links(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_send_legium")


@Command("orphan_contractors", ADMIN, "Сверить бюджет за месяц с контрагентами",
         returns="имена из бюджета, которым не соответствует ни один контрагент (без месяца — за прошлый)",
         usage="[YYYY-MM]", example="/orphan_contractors 2026-10")
async def cmd_orphan_contractors(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_orphans")


@Command("remind_receipts", ADMIN, "Напомнить самозанятым о чеках (без месяца — за все месяцы)",
         returns="список тех, кому отправлено напоминание",
         usage="[YYYY-MM]", example="/remind_receipts 2026-11")
async def cmd_remind_receipts(message: types.Message, state: FSMContext) -> None:
    await _interact_cmd(message, state, "admin_remind_receipts")


@Command("upload_to_airtable", ADMIN,
         "Загрузить расходы из банковской выписки в Airtable (подпись к CSV-файлу)",
         returns="сколько записей загружено и сколько требуют проверки; без курса — по текущему, он будет назван",
         usage="[курс EUR→RUB]", example="/upload_to_airtable 92.5")
async def cmd_upload_to_airtable(message: types.Message, state: FSMContext) -> None:
    """Parse an attached bank statement CSV and upload expenses to Airtable."""
    text = message.text or message.caption or ""
    args = text.split(maxsplit=1)

    if not message.document:
        await message.answer(replies.admin.upload_usage)
        return

    await send_typing(message.chat.id)

    file = await bot.get_file(message.document.file_id)
    file_bytes = await bot.download_file(file.file_path)
    file_b64 = base64.b64encode(file_bytes.read()).decode()

    result = await backend_client.interact(
        action="admin_upload_statement",
        payload={"file_b64": file_b64, "rate": args[1].strip() if len(args) > 1 else ""},
        context={"user_id": message.from_user.id, "chat_id": message.chat.id, "is_admin": True},
    )
    await render(message, state, result)


@Command("upload_spletnik", ADMIN, "Загрузить выписку ТБанка (Сплетник) в Airtable (подпись к CSV-файлу)",
         returns="сколько записей загружено и сколько требуют проверки")
async def cmd_upload_spletnik(message: types.Message, state: FSMContext) -> None:
    """Parse an attached T-Bank (Сплетник ИП) statement CSV and upload revenue + expenses to Airtable."""
    if not message.document:
        await message.answer(replies.admin.upload_spletnik_usage)
        return

    await send_typing(message.chat.id)

    file = await bot.get_file(message.document.file_id)
    file_bytes = await bot.download_file(file.file_path)

    result = await backend_client.interact(
        action="admin_upload_tbank_statement",
        payload={"file_b64": base64.b64encode(file_bytes.read()).decode()},
        context={"user_id": message.from_user.id, "chat_id": message.chat.id, "is_admin": True},
    )
    await render(message, state, result)


# ── Already-clean commands (use backend_client directly) ─────────────

@Command("budget", ADMIN, "Собрать бюджетную таблицу выплат за месяц (по умолчанию — прошлый)",
         returns="ссылка на Google-таблицу", usage="[YYYY-MM]", example="/budget 2026-11")
async def cmd_budget(message: types.Message, _state: FSMContext) -> None:
    """Generate the budget payments sheet."""
    args = message.text.split(maxsplit=1)
    month = parse_month_arg(args)

    await message.answer(replies.admin.budget_generating.format(month=month))
    await send_typing(message.chat.id)

    try:
        result = await backend_client.command(
            "budget", month,
            environment_id=str(message.chat.id),
            user_id=str(message.from_user.id),
        )
        url = result.get("url", str(result)) if isinstance(result, dict) else str(result)
        await message.answer(replies.admin.budget_done.format(url=url))
    except Exception as e:
        logger.exception("Budget generation failed")
        await message.answer(replies.admin.budget_error.format(error=e))


@Command("invoices", ADMIN, "Уже сгенерированные счета за месяц (по умолчанию — текущий)",
         returns="список счетов: контрагент, сумма, статус, ссылка",
         usage="[имя] [YYYY-MM]", example="/invoices Иванов 2026-11")
async def cmd_invoices(message: types.Message, _state: FSMContext) -> None:
    """List already-generated invoices: /invoices [name] [YYYY-MM]."""
    raw = (message.text.split(maxsplit=1)[1:] or [""])[0].strip()
    await send_typing(message.chat.id)
    result = await backend_client.command(
        "get_invoices", raw,
        environment_id=str(message.chat.id),
        user_id=str(message.from_user.id),
    )
    invoices = result.get("invoices", []) if isinstance(result, dict) else []
    month_label = result.get("month", "") if isinstance(result, dict) else ""
    name_filter = result.get("filter") if isinstance(result, dict) else None
    if not invoices:
        await message.answer(f"Счетов за {month_label} не найдено.")
        return
    header = f"Счета за {month_label}"
    if name_filter:
        header += f" ({name_filter})"
    lines = [f"{header}:\n"]
    for inv in invoices:
        status = inv.get("status", "")
        link = inv.get("gdrive_path") or inv.get("legium_link") or ""
        line = f"• {inv['contractor_name']} — {inv['amount']} {inv['currency']} [{status}]"
        if link:
            line += f" {link}"
        lines.append(line)
    await message.answer("\n".join(lines))


@Command("env_summarize", ADMIN, "Извлечь знания из истории чата, привязанного к окружению",
         returns="сколько единиц знаний извлечено", group=ADMIN)
async def cmd_env_summarize(message: types.Message, _state: FSMContext) -> None:
    """Pull chat history from Telegram and extract knowledge for the environment."""
    # Check env binding
    env = await resolve_environment_record(message.chat.id)
    if not env:
        await message.answer(replies.admin.env_summarize_no_env)
        return

    if not TELEGRAM_API_ID or not TELEGRAM_SESSION:
        await message.answer(replies.admin.env_summarize_no_telethon)
        return

    # Detect forum topic
    topic_id = getattr(message, "message_thread_id", None)

    thinking: ThinkingMessage | None = None

    async def _on_progress(stage: str, detail: str) -> None:
        nonlocal thinking
        txt = detail or stage
        if thinking is None:
            thinking = ThinkingMessage(message, txt)
            await thinking.__aenter__()
        else:
            await thinking.update(txt)

    try:
        # Fetch history from Telegram via Telethon
        await _on_progress("fetch", "Загружаю историю чата...")
        since = _parse_last_summarized(env)
        messages = await fetch_chat_messages(message.chat.id,
                                             topic_id=topic_id, since=since)
        if not messages:
            if thinking:
                await thinking.__aexit__(None, None, None)
            await message.answer(replies.admin.env_summarize_no_messages)
            return

        await _on_progress("fetch", f"Загружено {len(messages)} сообщений")

        # Send to backend for processing
        result = await backend_client.env_summarize_stream(
            messages=messages,
            environment=env["name"],
            on_progress=_on_progress,
        )

        count = result.get("count", 0) if isinstance(result, dict) else 0
        if thinking:
            await thinking.finish_long(f"Извлечено {count} единиц знаний из истории чата.")
        else:
            await message.answer(f"Извлечено {count} единиц знаний из истории чата.")

    except Exception as e:
        logger.exception("env_summarize failed")
        if thinking:
            await thinking.__aexit__(None, None, None)
        await message.answer(replies.admin.env_summarize_error.format(error=e))


def _parse_last_summarized(env: dict) -> datetime | None:
    last = env.get("last_summarized_at")
    if isinstance(last, str):
        return datetime.fromisoformat(last)
    if isinstance(last, datetime):
        return last
    return None


# ── Utility ──────────────────────────────────────────────────────────

@Command("chatid", ADMIN, "Показать ID этого чата", returns="ID чата")
async def cmd_chatid(message: types.Message, _state: FSMContext) -> None:
    await message.answer(f"Chat ID: `{message.chat.id}`", parse_mode="Markdown")


# ── Admin reply routing ──────────────────────────────────────────────

_LEGIUM_PATTERN = "sign.legium.io/"
_LEGIUM_PROMPT_MARKER = "ссылкой из Легиума"
_QUESTION_MARKER = "Вопрос от "  # contractor question forwarded by ask_admin


async def _try_legium_reply(message, state, key) -> bool:
    entry = _admin_reply_map.get(key)
    if entry:
        contractor_tg, contractor_id = entry
        payload = {"text": message.text.strip(), "contractor_id": contractor_id,
                   "contractor_telegram": contractor_tg}
    else:
        # Fallback: detect legium URL + invoice notification in replied-to message
        text = (message.text or "").strip()
        reply_msg = message.reply_to_message
        reply_text = (reply_msg.text or reply_msg.caption or "") if reply_msg else ""
        if _LEGIUM_PATTERN not in text or _LEGIUM_PROMPT_MARKER not in reply_text:
            return False
        # Parse contractor name from "Name (type) — month" format
        name = reply_text.split("(")[0].strip() if "(" in reply_text else ""
        if not name:
            return False
        payload = {"text": text, "contractor_name": name}
    try:
        result = await backend_client.interact(
            action="admin_legium_reply",
            payload=payload,
            context={"user_id": message.from_user.id, "chat_id": message.chat.id, "is_admin": True},
        )
        await render(message, state, result)
        _admin_reply_map.pop(key, None)
    except Exception as e:
        await message.answer(replies.invoice.legium_send_error.format(error=e))
    return True


def awaits_exact_reply(message: types.Message) -> bool:
    """The replied-to message starts a deterministic flow: the reply is sent or saved word for word."""
    reply = message.reply_to_message
    text = reply.text or reply.caption or ""
    key = (message.chat.id, reply.message_id)
    return (text.startswith(_QUESTION_MARKER) or _LEGIUM_PROMPT_MARKER in text
            or key in _admin_reply_map or key in _support_draft_map or key in _kedit_pending)


async def handle_admin_reply(message: types.Message, state: FSMContext) -> None:
    reply = message.reply_to_message
    if not reply:
        return
    if (reply.text or "").startswith(_QUESTION_MARKER):
        result = await backend_client.interact(
            action="admin_answer",
            payload={"text": message.text, "reply_text": reply.text},
            context={"user_id": message.from_user.id, "chat_id": message.chat.id, "is_admin": True},
        )
        await render(message, state, result)
        return
    key = (message.chat.id, reply.message_id)
    if await _try_legium_reply(message, state, key):
        return
    uid = _support_draft_map.get(key)
    if uid:
        await _handle_draft_reply(message, uid)
        del _support_draft_map[key]
        return
    if await handle_kedit_reply(message):
        return
    await _handle_nl_reply(message, state)


async def _handle_draft_reply(message: types.Message, uid: str) -> None:
    """A reply to a support draft is an instruction to redo it; the new draft comes as a new message."""
    status = await message.reply(replies.tech_support.revising)
    draft = await backend_client.revise_support(uid, message.text.strip())
    if not draft:
        await status.edit_text(replies.tech_support.expired)
        return
    await status.delete()
    try:
        await message.reply_to_message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await _send_support_draft(message.chat.id, draft)
