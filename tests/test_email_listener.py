"""Bot side of the inbox: is every item shown to the admin, and confirmed only when it was?"""

import asyncio
import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
_CLIENT = Path(__file__).parent.parent / "src" / "client"
sys.path.insert(0, str(_CLIENT))


@pytest.fixture
def listener():
    """The listener module with Telegram and the backend replaced by mocks."""
    telegram = {"telegram_bot.bot_helpers": MagicMock(bot=MagicMock(send_message=AsyncMock())),
                "telegram_bot.handlers.support_handlers": MagicMock(
                    _send_support_draft=AsyncMock(), _send_editorial=AsyncMock())}
    with patch.dict(sys.modules, telegram):
        spec = importlib.util.spec_from_file_location(
            "email_listener_under_test", _CLIENT / "telegram_bot" / "handlers" / "email_listener.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    with patch.object(module.backend_client, "ack_inbox", AsyncMock()):
        yield module


def _draft(uid):
    return {"category": "tech_support", "uid": uid, "draft": {"uid": uid}}


def test_each_shown_item_is_confirmed(listener):
    items = [_draft("a"), {"category": "editorial", "uid": "b", "editorial": {"uid": "b"}},
             {"category": "failed", "uid": "c", "notice": "Не удалось обработать письмо"}]

    asyncio.run(listener.deliver(1, items))

    listener._send_support_draft.assert_awaited_once_with(1, {"uid": "a"})
    listener._send_editorial.assert_awaited_once_with(1, {"uid": "b"})
    listener.bot.send_message.assert_awaited_once_with(1, "Не удалось обработать письмо")
    assert [c.args[0] for c in listener.backend_client.ack_inbox.await_args_list] == ["a", "b", "c"]


def test_item_that_failed_to_send_is_not_confirmed_and_does_not_stop_the_rest(listener):
    listener._send_support_draft.side_effect = [RuntimeError("Telegram is down"), None]

    asyncio.run(listener.deliver(1, [_draft("a"), _draft("b")]))

    assert listener._send_support_draft.await_count == 2
    listener.backend_client.ack_inbox.assert_awaited_once_with("b")


def test_item_of_an_unknown_kind_is_not_confirmed(listener):
    asyncio.run(listener.deliver(1, [{"category": "something_new", "uid": "x"}]))

    listener.backend_client.ack_inbox.assert_not_awaited()
