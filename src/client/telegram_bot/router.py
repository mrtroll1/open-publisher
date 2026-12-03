"""Explicit message router — single source of truth for all bot routing.

Text message routing (priority order inside _route_text):
  1. Group message         → handle_group_message()
  2. /command              → COMMANDS (telegram_bot/commands.py; описаны декоратором @Command у обработчиков)
  3. Admin reply-to-msg    → handle_admin_reply()
  4. FSM state active      → _FSM_HANDLERS[state]
  5. KPD receipt link      → handle_receipt_link() (non-admin only)
  6. Free text, contractor → handle_dm_text() (menu + "hand over to admin", no LLM)
  7. Free text, admin/editor → _route_dm_nl() (Brain NL)

Other message types (registered explicitly in register_all):
  - Callback queries: 7 handlers (incl. start:contractor)
  - Documents: handle_document()
  - Voice in DM: _route_voice() — admin's voice goes to Brain as text; anyone else's → handle_non_document()
  - Media (photo/sticker/etc): handle_non_document()
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from aiogram import Dispatcher, F, types
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeChat

from telegram_bot import backend_client, replies, voice
from telegram_bot.bot_helpers import get_admin_ids, is_admin
from telegram_bot.commands import ADMIN, COMMANDS, available, menu
from telegram_bot.config import BOT_USERNAME
from telegram_bot.handler_utils import (
    ThinkingMessage,
    _save_turn,
    _send_html,
    is_failure,
    resolve_environment_record,
)
from telegram_bot.handlers.admin_handlers import awaits_exact_reply, handle_admin_reply
from telegram_bot.handlers.contractor_handlers import (
    handle_amount_input,
    handle_ask_admin_callback,
    handle_contractor_text,
    handle_data_input,
    handle_dm_text,
    handle_document,
    handle_duplicate_callback,
    handle_editor_source_callback,
    handle_editor_source_name,
    handle_linked_menu_callback,
    handle_non_document,
    handle_receipt_link,
    handle_receipt_month_callback,
    handle_receipt_photo,
    handle_signed_month_callback,
    handle_start_callback,
    handle_type_selection,
    handle_update_data,
    handle_verification_code,
)
from telegram_bot.handlers.conversation_handlers import _handle_nl_reply, dispatch_nl_result, stream_with_thinking
from telegram_bot.handlers.support_handlers import (
    handle_code_rate_callback,
    handle_editorial_callback,
    handle_support_callback,
)

logger = logging.getLogger(__name__)

# ── FSM States ────────────────────────────────────────────────────────

class ContractorStates(StatesGroup):
    lookup = State()
    waiting_verification = State()
    waiting_type = State()
    waiting_data = State()
    waiting_amount = State()
    waiting_update_data = State()
    waiting_editor_source_name = State()


# ── FSM Tables ────────────────────────────────────────────────────────

# state name → handler function
_FSM_HANDLERS: dict[str, Callable] = {
    "lookup": handle_contractor_text,
    "waiting_verification": handle_verification_code,
    "waiting_type": handle_type_selection,
    "waiting_data": handle_data_input,
    "waiting_amount": handle_amount_input,
    "waiting_update_data": handle_update_data,
    "waiting_editor_source_name": handle_editor_source_name,
}

__all__ = [
    "_FSM_HANDLERS",
    "ContractorStates",
    "_dispatch_group_command",
    "_extract_bot_mention",
    "handle_group_message",
    "register_all",
    "set_bot_commands",
]


# ── Group Helpers ─────────────────────────────────────────────────────

def _extract_bot_mention(text: str, bot_username: str) -> str | None:
    prefix = f"@{bot_username}"
    if text.startswith((prefix + " ", prefix + "\n")):
        return text[len(prefix):].strip()
    return None


async def _dispatch_group_command(
    command: str, args_text: str, message: types.Message, state: FSMContext,
) -> None:
    handler = COMMANDS[command].handler
    original_text = message.text
    new_text = f"/{command} {args_text}" if args_text else f"/{command}"
    object.__setattr__(message, "text", new_text)
    try:
        await handler(message, state)
    finally:
        object.__setattr__(message, "text", original_text)


async def handle_group_message(message: types.Message, state: FSMContext) -> None:
    text = message.text or ""

    if text.startswith("/"):
        await _handle_group_command(text, message, state)
        return

    await _handle_group_nl(text, message, state)


async def _handle_group_command(text: str, message: types.Message, state: FSMContext) -> None:
    command = COMMANDS.get(_parse_command(text))
    if not command or not command.allowed(is_admin=is_admin(message.from_user.id), in_group=True):
        return
    args = text.split(maxsplit=1)
    args_text = args[1] if len(args) > 1 else ""
    await _dispatch_group_command(command.name, args_text, message, state)


def _is_group_reply_to_bot(message: types.Message) -> bool:
    return bool(message.reply_to_message
                and message.reply_to_message.from_user
                and message.reply_to_message.from_user.is_bot)


def _resolve_group_text(text: str, message: types.Message) -> str | None:
    clean = _extract_bot_mention(text, BOT_USERNAME)
    if clean is not None:
        return clean
    if _is_group_reply_to_bot(message):
        return text
    return None


async def _handle_group_nl(
    text: str, message: types.Message, _state: FSMContext,
) -> None:
    clean_text = _resolve_group_text(text, message)
    if clean_text is None:
        return
    is_reply = _is_group_reply_to_bot(message)
    kwargs = _build_nl_kwargs(clean_text, message, is_reply_to_bot=is_reply)
    thinking: ThinkingMessage | None = None

    async def _on_progress(stage: str, detail: str) -> None:
        nonlocal thinking
        txt = detail or stage
        if thinking is None:
            thinking = ThinkingMessage(message, txt)
            await thinking.__aenter__()
        else:
            await thinking.update(txt)

    kwargs["on_progress"] = _on_progress
    try:
        result = await backend_client.process_stream(**kwargs)
        await _send_group_result(message, clean_text, result, thinking)
    except Exception:
        if thinking:
            await thinking.__aexit__(None, None, None)
        logger.exception("Group NL processing failed")
        await message.answer("Не удалось обработать сообщение.")


async def _send_group_result(message, clean_text, result, thinking):
    answer = result.get("reply", str(result)) if isinstance(result, dict) else str(result)
    parent_id = result.get("parent_id") if isinstance(result, dict) else None
    run_id = result.get("run_id") if isinstance(result, dict) else None
    if thinking:
        sent = await thinking.finish_long(answer, reply_to_message_id=message.message_id)
    else:
        sent = await _send_html(message, answer, reply_to_message_id=message.message_id)
    meta = {"command": "nl_group"}
    if run_id:
        meta["run_id"] = run_id
    await _save_turn(message, sent, clean_text, answer, meta, parent_id=parent_id, failed=is_failure(result))


def _build_nl_kwargs(clean_text: str, message: types.Message, *, is_reply_to_bot: bool) -> dict:
    input_text = clean_text
    reply = message.reply_to_message
    if reply and reply.from_user and not reply.from_user.is_bot:
        input_text = f"[telegram_id={reply.from_user.id}] {clean_text}"
    kwargs = {
        "input": input_text,
        "environment_id": str(message.chat.id),
        "user_id": str(message.from_user.id),
        "chat_id": message.chat.id,  # history is this chat's, whoever of its members asks
        "commands": menu(is_admin=is_admin(message.from_user.id), in_group=True),
    }
    if is_reply_to_bot and reply:
        kwargs["reply_to_message_id"] = reply.message_id
        kwargs["reply_to_text"] = reply.text or ""
    return kwargs


# ── FSM Routing ──────────────────────────────────────────────────────

async def _route_fsm(
    message: types.Message, state: FSMContext, current_state: str,
) -> None:
    state_name = current_state.rsplit(":", maxsplit=1)[-1]
    handler = _FSM_HANDLERS.get(state_name)
    if not handler:
        return
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    await handler(message, state)


# ── Main Router ───────────────────────────────────────────────────────

_RECEIPT_LINK_RE = re.compile(r"https?://\S*(lknpd\.nalog\.ru|kpd\S*nalog)", re.IGNORECASE)


def _is_receipt_link(text: str) -> bool:
    return bool(_RECEIPT_LINK_RE.search(text))


_OWN_DOCUMENTS_RE = re.compile(r"договор|\bсч[её]т|проформ|инвойс|реквизит|\bчек|легиум", re.IGNORECASE)


async def _talks_to_brain(message: types.Message, text: str) -> bool:
    """Brain NL is for admins and editors. Everyone else is a contractor: Brain only invents answers for them.
    Editors are contractors too — messages about their documents go the deterministic way."""
    if is_admin(message.from_user.id):
        return True
    user = await backend_client.ensure_user(message.from_user.id)
    return user.get("role") == "editor" and not _OWN_DOCUMENTS_RE.search(text)


def _parse_command(text: str) -> str:
    raw_cmd = text.split(maxsplit=1)[0].lstrip("/")
    return raw_cmd.split("@", 1)[0] if "@" in raw_cmd else raw_cmd


async def _route_group(message: types.Message, state: FSMContext) -> None:
    text = message.text or ""
    if text.startswith("/"):
        # Admin group commands (env_bind, …) work in any chat — binding is what they set up
        command = COMMANDS.get(_parse_command(text))
        if command and command.group == ADMIN and is_admin(message.from_user.id):
            await command.handler(message, state)
            return
    env = await resolve_environment_record(message.chat.id)
    if env:
        await handle_group_message(message, state)


async def _route_dm_command(message: types.Message, state: FSMContext) -> None:
    command = COMMANDS.get(_parse_command(message.text))
    if command and command.allowed(is_admin=is_admin(message.from_user.id)):
        await command.handler(message, state)


async def _route_text(message: types.Message, state: FSMContext) -> None:
    text = message.text or ""
    if message.chat.type in ("group", "supergroup"):
        await _route_group(message, state)
        return
    if text.startswith("/"):
        await _route_dm_command(message, state)
        return
    if is_admin(message.from_user.id) and message.reply_to_message:
        await handle_admin_reply(message, state)
        return
    current_state = await state.get_state()
    if current_state is not None:
        await _route_fsm(message, state, current_state)
        return
    # KPD / nalog.ru receipt link from contractor
    if not is_admin(message.from_user.id) and _is_receipt_link(text):
        await handle_receipt_link(message, state)
        return
    if not await _talks_to_brain(message, text):
        await handle_dm_text(message, state)
        return
    await _route_dm_nl(message, text)


async def _route_dm_nl(message: types.Message, text: str) -> None:
    """Route DM free text through Brain NL."""
    thinking = None
    try:
        thinking, result = await stream_with_thinking(
            message, thinking, input=text)
        await dispatch_nl_result(message, text, result, thinking)
    except Exception:
        if thinking:
            await thinking.__aexit__(None, None, None)
        logger.exception("DM NL failed")
        await message.answer("Не удалось обработать.")


# ── Admin Voice ───────────────────────────────────────────────────────

async def _route_voice(message: types.Message, state: FSMContext) -> None:
    """Admin's voice message outside a flow goes to Brain as the text that was said.

    A reply to the bot keeps its conversation context. Voice never reaches the deterministic reply flows
    (answer to a contractor, Legium link, support draft, knowledge edit): a misheard word must not be sent
    or saved as is — the admin sees what was heard and is asked to send it as text.
    """
    if not is_admin(message.from_user.id) or await state.get_state() is not None:
        await handle_non_document(message, state)
        return
    text = await voice.to_text(message)
    if text is None:
        return
    if message.reply_to_message and awaits_exact_reply(message):
        await message.reply(replies.admin.voice_needs_text)
        return
    object.__setattr__(message, "text", text)
    if _is_group_reply_to_bot(message):
        await _handle_nl_reply(message, state)
        return
    await _route_dm_nl(message, text)


# ── Admin Documents ───────────────────────────────────────────────────

async def _route_admin_document(message: types.Message, state: FSMContext) -> None:
    """Route documents with /command captions from admins."""
    if not is_admin(message.from_user.id):
        return
    command = COMMANDS.get(_parse_command(message.caption))
    if command and command.audience == ADMIN:
        await command.handler(message, state)


# ── Registration ──────────────────────────────────────────────────────

def _bot_commands(*, is_admin: bool, in_group: bool = False) -> list[BotCommand]:
    return [BotCommand(command=c.name, description=c.summary)
            for c in available(is_admin=is_admin, in_group=in_group)]


async def set_bot_commands(bot) -> None:
    """Telegram's command menu, per role: everyone, group chats, each admin.

    The menu is cosmetic: a scope Telegram refuses (e.g. an admin who never opened the bot) must not stop startup.
    """
    menus = [
        (None, _bot_commands(is_admin=False)),
        (BotCommandScopeAllGroupChats(), _bot_commands(is_admin=False, in_group=True)),
        *[(BotCommandScopeChat(chat_id=admin_id), _bot_commands(is_admin=True)) for admin_id in get_admin_ids()],
    ]
    for scope, bot_commands in menus:
        try:
            await bot.set_my_commands(bot_commands, scope=scope)
        except TelegramAPIError:
            logger.warning("Command menu not set for scope %s", scope, exc_info=True)


def register_all(dp: Dispatcher) -> None:
    """Wire everything onto the dispatcher — one place to see all handlers."""
    # Callback queries
    dp.callback_query.register(handle_support_callback, F.data.startswith("support:"))
    dp.callback_query.register(handle_editorial_callback, F.data.startswith("editorial:"))
    dp.callback_query.register(handle_start_callback, F.data.startswith("start:"))
    dp.callback_query.register(handle_duplicate_callback, F.data.startswith("dup:"))
    dp.callback_query.register(handle_editor_source_callback, F.data.startswith("esrc:"))
    dp.callback_query.register(handle_linked_menu_callback, F.data.startswith("menu:"))
    dp.callback_query.register(handle_receipt_month_callback, F.data.startswith("rcpt:"))
    dp.callback_query.register(handle_signed_month_callback, F.data.startswith("signed:"))
    dp.callback_query.register(handle_ask_admin_callback, F.data.startswith("ask:"))
    dp.callback_query.register(handle_code_rate_callback, F.data.startswith("code_rate:"))

    # Single text handler — all routing in _route_text
    dp.message.register(_route_text, F.text)

    # Admin documents (e.g. /upload_to_airtable with attached CSV)
    dp.message.register(_route_admin_document, F.document, F.caption.startswith("/"))

    # Documents
    dp.message.register(handle_document, F.document)

    # Photos in DMs — potential receipt from samozanyaty
    dp.message.register(handle_receipt_photo, F.photo, F.chat.type == "private")

    # Voice in DMs — admin's is transcribed and handled as text
    dp.message.register(_route_voice, F.voice, F.chat.type == "private")

    # Other media (stickers, video, etc. + group photos)
    dp.message.register(
        handle_non_document,
        F.photo | F.sticker | F.video | F.voice | F.video_note | F.audio,
    )
