"""What the admin sees for a support draft: the reply can be sent only after DB fixes are confirmed."""

import os
import sys

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "client"))

from telegram_bot.support_view import draft_buttons, format_draft_text


def _draft(**overrides):
    draft = {"uid": "e1", "from_addr": "support@redefine.media", "reply_to": "reader@x.io",
             "subject": "Обращение в поддержку", "body": "нет доступа", "draft_reply": "Починил.",
             "can_answer": True, "findings": "не было связки", "actions": []}
    draft.update(overrides)
    return draft


def _action(result=""):
    return {"db": "republic", "sql": "UPDATE users SET redefine_user_id = 'u-1' WHERE id = 7",
            "reason": "нет связки", "rows": 1, "result": result}


def _callbacks(draft):
    return [data for _, data in draft_buttons(draft)]


def test_pending_actions_must_be_confirmed_before_sending():
    assert _callbacks(_draft(actions=[_action()])) == ["support:exec:e1", "support:skip:e1"]


def test_after_execution_the_reply_can_be_sent():
    assert _callbacks(_draft(actions=[_action("выполнено, строк: 1")])) == ["support:send:e1", "support:skip:e1"]


def test_draft_without_actions_can_be_sent_right_away():
    assert _callbacks(_draft()) == ["support:send:e1", "support:skip:e1"]


def test_nothing_to_send_when_no_reply_is_needed():
    assert _callbacks(_draft(draft_reply="")) == ["support:skip:e1"]


def test_message_shows_findings_db_sql_reason_and_reply():
    text = format_draft_text(_draft(actions=[_action()]))

    assert "Reply-To: reader@x.io" in text
    assert "не было связки" in text
    assert "[republic] нет связки" in text
    assert "UPDATE users SET redefine_user_id = 'u-1' WHERE id = 7" in text
    assert "затронет строк: 1" in text
    assert "ждут подтверждения" in text
    assert text.index("нет связки") < text.index("Починил.")


def test_message_shows_execution_outcome():
    text = format_draft_text(_draft(actions=[_action("ошибка, ничего не изменено: boom")]))

    assert "ошибка, ничего не изменено: boom" in text
    assert "ждут подтверждения" not in text


def test_long_message_fits_telegram_limit():
    assert len(format_draft_text(_draft(findings="x" * 10000))) <= 4096
