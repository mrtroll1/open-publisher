"""Admin voice messages — said out loud, handled as text, and the admin sees what was heard."""

import asyncio
import io
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "client"))

from telegram_bot import backend_client, voice

from backend.infrastructure.gateways import transcription_gateway
from backend.infrastructure.gateways.transcription_gateway import TranscriptionGateway

ROUTER = Path(__file__).parent.parent / "src" / "client" / "telegram_bot" / "router.py"


def _message(duration=12, file_size=40_000):
    message = MagicMock()
    message.voice = MagicMock(duration=duration, file_size=file_size, file_id="f1", mime_type="audio/ogg")
    message.reply = AsyncMock()
    message.bot.send_chat_action = AsyncMock()
    message.bot.get_file = AsyncMock(return_value=MagicMock(file_path="voice/f1.oga"))
    message.bot.download_file = AsyncMock(return_value=io.BytesIO(b"ogg-bytes"))
    return message


def _to_text(message, transcribe):
    with patch.object(backend_client, "transcribe", transcribe):
        return asyncio.run(voice.to_text(message))


def _replies(message):
    return [call.args[0] for call in message.reply.await_args_list]


# ── Bot: voice → text ────────────────────────────────────────────────


def test_voice_becomes_text_and_admin_sees_what_was_heard():
    message = _message()
    transcribe = AsyncMock(return_value="сколько статей вышло в ноябре")

    text = _to_text(message, transcribe)

    assert text == "сколько статей вышло в ноябре"
    transcribe.assert_awaited_once_with(b"ogg-bytes", "audio/ogg")
    assert _replies(message) == ["🎙 сколько статей вышло в ноябре"]


def test_long_voice_is_refused_without_download():
    message = _message(duration=voice.MAX_SECONDS + 1)
    transcribe = AsyncMock()

    assert _to_text(message, transcribe) is None
    message.bot.get_file.assert_not_awaited()
    transcribe.assert_not_awaited()
    assert "не распознаю" in _replies(message)[0]


def test_heavy_voice_is_refused():
    message = _message(file_size=voice.MAX_BYTES + 1)

    assert _to_text(message, AsyncMock()) is None
    message.bot.get_file.assert_not_awaited()


def test_voice_at_the_limit_is_accepted():
    message = _message(duration=voice.MAX_SECONDS, file_size=voice.MAX_BYTES)

    assert _to_text(message, AsyncMock(return_value="да")) == "да"


def test_silence_is_reported_not_sent_to_brain():
    message = _message()

    assert _to_text(message, AsyncMock(return_value="")) is None
    assert "Не расслышал" in _replies(message)[0]


def test_failed_transcription_is_reported():
    message = _message()

    assert _to_text(message, AsyncMock(side_effect=RuntimeError("402"))) is None
    assert "Не удалось распознать" in _replies(message)[0]


def test_shown_transcript_fits_one_telegram_message():
    message = _message()

    text = _to_text(message, AsyncMock(return_value="а" * 5000))

    assert len(text) == 5000
    assert len(_replies(message)[0]) == 4096


def test_client_sends_audio_to_backend_as_base64():
    response = MagicMock()
    response.json.return_value = {"result": "привет"}
    request = AsyncMock(return_value=response)

    with patch.object(backend_client, "_request_with_retry", request):
        text = asyncio.run(backend_client.transcribe(b"ogg", "audio/ogg"))

    assert text == "привет"
    assert request.await_args.kwargs["json"] == {"audio_b64": "b2dn", "mime_type": "audio/ogg"}


# ── Bot: routing (read as source — no aiogram in the test environment) ──


def test_voice_route_is_registered_before_the_catch_all_media_handler():
    source = ROUTER.read_text()
    register_all = source[source.index("def register_all"):]

    voice_at = register_all.index('dp.message.register(_route_voice, F.voice, F.chat.type == "private")')
    assert voice_at < register_all.index("handle_non_document")


def test_only_admin_outside_a_flow_is_transcribed():
    source = ROUTER.read_text()
    route_voice = source[source.index("async def _route_voice"):source.index("# ── Admin Documents")]

    guard = "if not is_admin(message.from_user.id) or await state.get_state() is not None:"
    assert route_voice.index(guard) < route_voice.index("handle_non_document") < route_voice.index("voice.to_text")


# ── Backend: Gemini audio input ──────────────────────────────────────


def test_gateway_sends_audio_to_gemini_and_returns_stripped_text():
    client = MagicMock()
    client.models.generate_content.return_value = MagicMock(text="  привет, это тест \n")

    with patch.object(transcription_gateway.genai, "Client", return_value=client):
        text = TranscriptionGateway().transcribe(b"ogg-bytes", "audio/ogg")

    assert text == "привет, это тест"
    audio_part = client.models.generate_content.call_args.kwargs["contents"][0]
    assert audio_part.inline_data.data == b"ogg-bytes"
    assert audio_part.inline_data.mime_type == "audio/ogg"


def test_gateway_returns_empty_string_when_nothing_was_said():
    client = MagicMock()
    client.models.generate_content.return_value = MagicMock(text=None)

    with patch.object(transcription_gateway.genai, "Client", return_value=client):
        assert TranscriptionGateway().transcribe(b"ogg-bytes", "audio/ogg") == ""
