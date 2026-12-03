"""Голосовое администратора → текст. Без aiogram: сообщение приходит снаружи."""

from __future__ import annotations

import logging

from telegram_bot import backend_client

logger = logging.getLogger(__name__)

MAX_SECONDS = 300
MAX_BYTES = 5 * 1024 * 1024
_TG_MAX = 4096


async def to_text(message) -> str | None:
    """Распознать голосовое и показать распознанное. None — дальше идти не с чем, ответ уже отправлен."""
    voice = message.voice
    if voice.duration > MAX_SECONDS or (voice.file_size or 0) > MAX_BYTES:
        await message.reply(f"Голосовое длиннее {MAX_SECONDS // 60} минут не распознаю — пришлите короче или текстом.")
        return None
    await message.bot.send_chat_action(message.chat.id, "typing")
    try:
        file = await message.bot.get_file(voice.file_id)
        audio = await message.bot.download_file(file.file_path)
        text = await backend_client.transcribe(audio.read(), voice.mime_type or "audio/ogg")
    except Exception:
        logger.exception("Voice transcription failed")
        await message.reply("Не удалось распознать голосовое — пришлите ещё раз или текстом.")
        return None
    if not text:
        await message.reply("Не расслышал речь в голосовом — пришлите ещё раз или текстом.")
        return None
    await message.reply(f"🎙 {text}"[:_TG_MAX])
    return text
