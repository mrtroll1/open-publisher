"""Thin contractor handlers — delegate to backend /interact, render response."""

from __future__ import annotations

import base64
import logging

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from telegram_bot import backend_client, commands
from telegram_bot.albums import gather_album
from telegram_bot.bot_helpers import bot, get_admin_ids, is_admin
from telegram_bot.commands import ALL, COMMANDS, CONTRACTOR, Command
from telegram_bot.config import BOT_USERNAME
from telegram_bot.handler_utils import ThinkingMessage, _send, send_typing
from telegram_bot.renderer import render

logger = logging.getLogger(__name__)

__all__ = [
    "handle_amount_input",
    "handle_ask_admin_callback",
    "handle_contractor_text",
    "handle_data_input",
    "handle_dm_text",
    "handle_document",
    "handle_duplicate_callback",
    "handle_editor_source_callback",
    "handle_editor_source_name",
    "handle_help",
    "handle_linked_menu_callback",
    "handle_manage_redirects",
    "handle_menu",
    "handle_non_document",
    "handle_receipt_link",
    "handle_receipt_month_callback",
    "handle_receipt_photo",
    "handle_sign_doc",
    "handle_signed_month_callback",
    "handle_start",
    "handle_start_callback",
    "handle_type_selection",
    "handle_update_data",
    "handle_update_payment_data",
    "handle_verification_code",
]


def _build_context(user_id: int, chat_id: int, state_name: str | None, data: dict) -> dict:
    return {
        "user_id": user_id,
        "chat_id": chat_id,
        "is_admin": is_admin(user_id),
        "fsm_state": state_name,
        "fsm_data": data,
        "admin_ids": list(get_admin_ids()),
    }


async def _interact(message: types.Message, state: FSMContext, action: str,
                    extra_payload: dict | None = None) -> None:
    payload = {"text": message.text or ""}
    if extra_payload:
        payload.update(extra_payload)
    fsm_state = await state.get_state()
    fsm_data = await state.get_data()
    ctx = _build_context(message.from_user.id, message.chat.id, fsm_state, fsm_data)

    thinking: ThinkingMessage | None = None

    async def _on_progress(stage: str, detail: str) -> None:
        nonlocal thinking
        text = detail or stage
        if thinking is None:
            thinking = ThinkingMessage(message, text)
            await thinking.__aenter__()
        else:
            await thinking.update(text)

    result = await backend_client.interact_stream(
        action=action, payload=payload, context=ctx,
        on_progress=_on_progress,
    )
    if thinking:
        await thinking.__aexit__(None, None, None)
    await render(message, state, result)


async def _interact_callback(callback: CallbackQuery, state: FSMContext,
                             action: str) -> None:
    await callback.answer()
    msg = callback.message
    fsm_state = await state.get_state()
    fsm_data = await state.get_data()
    ctx = _build_context(callback.from_user.id, msg.chat.id, fsm_state, fsm_data)

    result = await backend_client.interact_stream(
        action=action,
        payload={"callback_data": callback.data},
        context=ctx,
    )
    await render(msg, state, result)


# ── Commands ─────────────────────────────────────────────────────────

@Command("start", ALL, "Начать работу с ботом",
         returns="приветствие и кнопка «Я работаю на Republic» — с неё начинается оформление документов")
async def handle_start(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    user = await backend_client.ensure_user(message.from_user.id)
    await backend_client.bind_environment(message.chat.id, "dm")
    # Use DB role, not bot cache, to determine admin status
    payload = {"text": ""}
    fsm_state = await state.get_state()
    fsm_data = await state.get_data()
    ctx = _build_context(message.from_user.id, message.chat.id, fsm_state, fsm_data)
    ctx["is_admin"] = user.get("role") == "admin"
    result = await backend_client.interact_stream(
        action="start", payload=payload, context=ctx,
    )
    await render(message, state, result)


async def handle_start_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await _interact_callback(callback, state, "start_callback")


_BRAIN_ROLES = ("admin", "editor")


@Command("menu", ALL, "Что я умею: доступные вам команды и действия",
         returns="список команд, умения ассистента, подрядчику — ещё и кнопки действий", group=ALL)
async def handle_menu(message: types.Message, state: FSMContext) -> None:
    admin = is_admin(message.from_user.id)
    in_group = message.chat.type != "private"
    caps = await backend_client.capabilities(str(message.chat.id), str(message.from_user.id))
    parts = [commands.menu(is_admin=admin, in_group=in_group)]
    if caps["tools"] and (in_group or caps["role"] in _BRAIN_ROLES):
        how = (f"упомяните @{BOT_USERNAME} или ответьте на моё сообщение обычным текстом" if in_group
               else "просто напишите обычным текстом или пришлите голосовое" if admin
               else "просто напишите обычным текстом")
        parts.append(f"Ассистент — {how}:\n" + "\n".join(t["line"] for t in caps["tools"]))
    if caps["scenarios"] and not admin and not in_group:
        parts.append("Без команд:\n" + "\n".join(caps["scenarios"]))
    parts.append("Подробности: /help <команда>")
    await _send(message, "\n\n".join(parts))
    if admin:
        await state.clear()
    elif not in_group:
        await _interact(message, state, "menu")


@Command("help", ALL, "Подробности о команде или умении ассистента; без аргумента — то же, что /menu",
         returns="параметры, пример и что придёт в ответ", usage="[команда]", example="/help sign_doc", group=ALL)
async def handle_help(message: types.Message, state: FSMContext) -> None:
    name = message.text.partition(" ")[2].strip().lstrip("/")
    if not name:
        await handle_menu(message, state)
        return
    command = COMMANDS.get(name)
    in_group = message.chat.type != "private"
    if command and command.allowed(is_admin=is_admin(message.from_user.id), in_group=in_group):
        await message.answer(commands.help_text(command))
        return
    caps = await backend_client.capabilities(str(message.chat.id), str(message.from_user.id))
    tool = next((t for t in caps["tools"] if t["name"] == name), None)
    await _send(message, tool["help"] if tool else f"Не знаю «{name}». Список: /menu")


@Command("sign_doc", CONTRACTOR, "Подписать договор для выплат за все неоплаченные месяцы",
         returns="один документ на подпись: проформа (PDF) или счёт-оферта со ссылкой на Легиум; "
                 "перед этим — сумма по публикациям с разбивкой по месяцам, которую можно подтвердить или поправить")
async def handle_sign_doc(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await send_typing(message.chat.id)
    await _interact(message, state, "sign_doc")


@Command("update_payment_data", CONTRACTOR, "Обновить мои платёжные данные",
         returns="просьба прислать новые данные в свободной форме, затем — что изменилось")
async def handle_update_payment_data(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await _interact(message, state, "update_payment_data")


@Command("manage_redirects", CONTRACTOR, "Редакторам: настроить, за каких авторов я получаю деньги",
         returns="список авторов с кнопками «добавить» и «удалить»")
async def handle_manage_redirects(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await send_typing(message.chat.id)
    await _interact(message, state, "manage_redirects")


# ── FSM inputs ───────────────────────────────────────────────────────

async def handle_contractor_text(message: types.Message, state: FSMContext) -> str | None:
    await send_typing(message.chat.id)
    await _interact(message, state, "free_text")
    return None  # FSM transitions handled by renderer


async def handle_dm_text(message: types.Message, state: FSMContext) -> None:
    await _interact(message, state, "dm_text")


async def handle_type_selection(message: types.Message, state: FSMContext) -> str | None:
    await _interact(message, state, "type_selection")
    return None


async def handle_data_input(message: types.Message, state: FSMContext) -> str | None:
    await _interact(message, state, "data_input")
    return None


async def handle_verification_code(message: types.Message, state: FSMContext) -> str | None:
    await _interact(message, state, "verification_code")
    return None


async def handle_amount_input(message: types.Message, state: FSMContext) -> str | None:
    await send_typing(message.chat.id)
    await _interact(message, state, "amount_input")
    return None


async def handle_update_data(message: types.Message, state: FSMContext) -> str | None:
    await _interact(message, state, "update_data")
    return None


async def handle_editor_source_name(message: types.Message, state: FSMContext) -> str | None:
    await _interact(message, state, "editor_source_name")
    return None


# ── Callbacks ────────────────────────────────────────────────────────

async def handle_duplicate_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await _interact_callback(callback, state, "dup_callback")


async def handle_editor_source_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await _interact_callback(callback, state, "esrc_callback")


async def handle_linked_menu_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await _interact_callback(callback, state, "menu_callback")


async def handle_ask_admin_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await _interact_callback(callback, state, "ask_admin")


async def handle_receipt_month_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await _interact_callback(callback, state, "receipt_month_callback")


async def handle_signed_month_callback(callback: CallbackQuery, state: FSMContext) -> None:
    await _interact_callback(callback, state, "signed_month_callback")


# ── Files ────────────────────────────────────────────────────────────

async def handle_document(message: types.Message, state: FSMContext) -> None:
    if is_admin(message.from_user.id):
        return

    extra = {}
    if message.document:
        file = await bot.get_file(message.document.file_id)
        data = await bot.download_file(file.file_path)
        extra["file_b64"] = base64.b64encode(data.read()).decode()
        extra["filename"] = message.document.file_name or "document"
        extra["mime"] = message.document.mime_type or ""

    await _interact(message, state, "document", extra)

    # Forward the original Telegram document to admins (backend can't do this)
    admin_ids = get_admin_ids()
    for admin_id in admin_ids:
        if admin_id != message.from_user.id:
            try:
                await bot.forward_message(admin_id, message.chat.id, message.message_id)
            except Exception:
                logger.warning("Failed to forward document to admin %s", admin_id, exc_info=True)


async def handle_receipt_link(message: types.Message, state: FSMContext) -> None:
    await send_typing(message.chat.id)
    await _interact(message, state, "receipt_link")


async def handle_receipt_photo(message: types.Message, state: FSMContext) -> None:
    """Photos in DMs: a receipt from samozanyaty or a signed page from global. An album is one document."""
    if is_admin(message.from_user.id):
        return
    album = await gather_album(message)
    if not album:
        return
    if await state.get_state() is not None:
        await message.answer("Пожалуйста, отправьте текстовое сообщение.")
        return
    pages = [await _photo_b64(m) for m in album]
    extra = {
        "file_b64": pages[0],
        "filename": f"photo_{album[0].photo[-1].file_unique_id}.jpg",
        "mime": "image/jpeg",
    }
    if len(pages) > 1:
        extra["more_files_b64"] = pages[1:]
    await _interact(album[0], state, "document", extra)


async def _photo_b64(message: types.Message) -> str:
    file = await bot.get_file(message.photo[-1].file_id)
    data = await bot.download_file(file.file_path)
    return base64.b64encode(data.read()).decode()


async def handle_non_document(message: types.Message, state: FSMContext) -> None:
    await _interact(message, state, "non_document")
