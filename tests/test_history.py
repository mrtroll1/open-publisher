"""Conversation history — what the assistant remembers of the chat, as Claude messages."""

from datetime import datetime, timedelta

import pytest
from conftest import FakeDb, FakeRetriever, make_tool

from backend.brain import history
from backend.brain.authorizer import AuthContext
from backend.brain.history import alternate, load_history
from backend.brain.react import conversation_handler
from backend.brain.tool import ToolContext

CHAT = 100
T0 = datetime(2026, 12, 1, 9, 0)


def _say(db, text, type="user", chat_id=CHAT, **metadata):
    row = {"id": f"m{len(db.messages)}", "text": text, "type": type, "chat_id": chat_id,
           "created_at": T0 + timedelta(minutes=len(db.messages)), "metadata": metadata}
    db.messages.append(row)
    return row


def _turn(db, question, answer, chat_id=CHAT, **metadata):
    _say(db, question, chat_id=chat_id, **metadata)
    _say(db, answer, "assistant", chat_id=chat_id, **metadata)


def _auth(tools=None):
    ctx = ToolContext(env={"name": "test", "system_context": ""}, user={"id": "u1", "role": "admin"})
    return AuthContext(ctx=ctx, tools=tools or [], env_name="test", role="admin")


def _ask(fake_llm, db, text, **kwargs):
    handle = conversation_handler(llm=fake_llm, db=db, retriever=FakeRetriever())
    result = handle(text, _auth([make_tool("search", conversational=True)]), **kwargs)
    *earlier, last = fake_llm.sent_messages[-1]
    _turn_context, said = last["content"]  # the turn's context block goes in front of what the user said
    return result, [*earlier, {"role": "user", "content": said["text"]}]


# ── Без реплая: последние реплики чата ───────────────────────────────


def test_follow_up_without_reply_sees_the_previous_turn(fake_llm):
    db = FakeDb()
    _turn(db, "сколько статей вышло в январе?", "В январе вышло 120 статей.")

    _, messages = _ask(fake_llm, db, "а за февраль?", chat_id=CHAT)

    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert "сколько статей вышло в январе?" in messages[0]["content"]
    assert messages[1]["content"] == "В январе вышло 120 статей."
    assert messages[2]["content"] == "а за февраль?"


def test_history_is_not_pasted_into_the_system_prompt(fake_llm, monkeypatch):
    db = FakeDb()
    _turn(db, "сколько статей вышло в январе?", "В январе вышло 120 статей.")
    prompts = []
    original = fake_llm.call_with_tools
    monkeypatch.setattr(fake_llm, "call_with_tools",
                        lambda system, *args, **kw: prompts.append(system) or original(system, *args, **kw))

    _ask(fake_llm, db, "а за февраль?", chat_id=CHAT)

    assert "120 статей" not in prompts[0]


def test_first_message_of_a_chat_goes_alone(fake_llm):
    _, messages = _ask(fake_llm, FakeDb(), "привет", chat_id=CHAT)

    assert messages == [{"role": "user", "content": "привет"}]


def test_history_is_this_chats_only(fake_llm):
    db = FakeDb()
    _turn(db, "реквизиты подрядчика", "ИНН 7700000000", chat_id=555)
    _turn(db, "что в повестке?", "Три темы.", chat_id=CHAT)

    _, messages = _ask(fake_llm, db, "подробнее", chat_id=CHAT)

    assert "ИНН" not in str(messages)
    assert "Три темы." in str(messages)


def test_no_chat_no_history(fake_llm):
    """Autonomous tasks have no chat: nothing of anyone's dialogue reaches them."""
    db = FakeDb()
    _turn(db, "что в повестке?", "Три темы.")

    _, messages = _ask(fake_llm, db, "выполни задачу")

    assert messages == [{"role": "user", "content": "выполни задачу"}]


def test_only_the_last_messages_are_kept(monkeypatch):
    monkeypatch.setattr(history, "HISTORY_MAX_MESSAGES", 4)
    db = FakeDb()
    for i in range(5):
        _turn(db, f"вопрос {i}", f"ответ {i}")

    messages, _ = load_history(db, CHAT)

    assert [m["content"] for m in messages if m["role"] == "assistant"] == ["ответ 3", "ответ 4"]


def test_character_budget_drops_the_oldest(monkeypatch):
    monkeypatch.setattr(history, "HISTORY_MAX_CHARS", 250)
    db = FakeDb()
    _turn(db, "старый вопрос", "с" * 200)
    _turn(db, "новый вопрос", "н" * 200)

    messages, _ = load_history(db, CHAT)

    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert "новый вопрос" in messages[0]["content"]


def test_long_message_is_cut_not_dropped():
    db = FakeDb()
    _turn(db, "покажи отчёт", "ц" * 9000)

    messages, _ = load_history(db, CHAT)

    assert messages[1]["content"].endswith("… [обрезано]")
    assert len(messages[1]["content"]) < 3100


def test_history_never_starts_with_the_assistant(monkeypatch):
    monkeypatch.setattr(history, "HISTORY_MAX_MESSAGES", 3)
    db = FakeDb()
    _turn(db, "вопрос 0", "ответ 0")
    _turn(db, "вопрос 1", "ответ 1")

    messages, _ = load_history(db, CHAT)

    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert "вопрос 1" in messages[0]["content"]


def test_user_turn_is_marked_with_time_and_run():
    db = FakeDb()
    _turn(db, "сколько подписчиков?", "5000", run_id="run-1")

    messages, _ = load_history(db, CHAT)

    assert messages[0]["content"] == "[2026-12-01 10:00, run_id=run-1]\nсколько подписчиков?"
    assert messages[1]["content"] == "5000"


def test_group_turn_names_its_author():
    db = FakeDb()
    _turn(db, "что по бюджету?", "Готов.", channel="group", author={"id": 7, "name": "Анна Иванова"}, run_id="r1")
    _turn(db, "а по счетам?", "Отправлены.", channel="group")  # saved before authors were stored

    messages, _ = load_history(db, CHAT)

    assert messages[0]["content"] == "[2026-12-01 10:00, Анна Иванова, run_id=r1]\nчто по бюджету?"
    assert messages[2]["content"] == "[2026-12-01 10:02]\nа по счетам?"


def test_dm_turn_does_not_repeat_the_author():
    db = FakeDb()
    _turn(db, "что по бюджету?", "Готов.", channel="dm", author={"id": 7, "name": "Анна Иванова"})

    messages, _ = load_history(db, CHAT)

    assert messages[0]["content"] == "[2026-12-01 10:00]\nчто по бюджету?"


def test_empty_messages_are_skipped():
    db = FakeDb()
    _turn(db, "вопрос", "  ")
    _say(db, "ещё вопрос")

    messages, _ = load_history(db, CHAT)

    assert [m["role"] for m in messages] == ["user"]
    assert "вопрос" in messages[0]["content"] and "ещё вопрос" in messages[0]["content"]


# ── Чередование ролей ────────────────────────────────────────────────


def test_same_role_neighbours_are_glued():
    messages = alternate([
        {"role": "user", "content": "а"}, {"role": "user", "content": "б"},
        {"role": "assistant", "content": "в"}, {"role": "assistant", "content": "г"},
        {"role": "user", "content": "д"},
    ])

    assert messages == [
        {"role": "user", "content": "а\n\nб"}, {"role": "assistant", "content": "в\n\nг"},
        {"role": "user", "content": "д"},
    ]


def test_unanswered_question_merges_with_the_new_one(fake_llm):
    """The bot failed to answer last time: two user messages in a row become one."""
    db = FakeDb()
    _say(db, "сколько статей в январе?")

    _, messages = _ask(fake_llm, db, "ау?", chat_id=CHAT)

    assert [m["role"] for m in messages] == ["user"]
    assert messages[0]["content"].endswith("сколько статей в январе?\n\nау?")


# ── Реплай: цепочка приоритетна ──────────────────────────────────────


class _ChainDb(FakeDb):
    """The replied message is known and has a chain of its own."""

    def __init__(self, chain):
        super().__init__()
        self.chain = chain

    def get_by_telegram_message_id(self, chat_id, message_id):
        return self.chain[-1]

    def get_reply_chain(self, msg_id, depth=20):
        return self.chain[-depth:]


def _row(text, type, minute, **metadata):
    return {"id": f"c{minute}", "text": text, "type": type, "chat_id": CHAT,
            "created_at": T0 + timedelta(minutes=minute), "metadata": metadata}


def test_reply_uses_the_chain_not_the_recent_chat(fake_llm):
    db = _ChainDb([_row("статьи про выборы", "user", 0), _row("Нашёл 3 статьи.", "assistant", 1)])
    _turn(db, "что в повестке?", "Три темы.")

    result, messages = _ask(fake_llm, db, "который вы нашли выше — пришли ссылку",
                            chat_id=CHAT, reply_to_message_id=7, reply_to_text="Нашёл 3 статьи.")

    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[1]["content"] == "Нашёл 3 статьи."
    assert "Три темы." not in str(messages)
    assert result["parent_id"] == "c1"


def test_reply_to_unsaved_bot_message_quotes_it_after_recent_turns(fake_llm):
    db = FakeDb()
    _turn(db, "что в повестке?", "Три темы.")

    result, messages = _ask(fake_llm, db, "а почему так?",
                            chat_id=CHAT, reply_to_message_id=7, reply_to_text="Бюджет за ноябрь готов")

    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[2]["content"] == "[Отвечаю на сообщение бота:]\nБюджет за ноябрь готов\n\nа почему так?"
    assert result["parent_id"] is None


# ── Запуск записывает, была ли история ───────────────────────────────


@pytest.mark.parametrize(("turns", "expected"), [(0, 0), (2, 4)])
def test_run_log_says_how_much_history_was_used(fake_llm, turns, expected):
    db = FakeDb()
    for i in range(turns):
        _turn(db, f"вопрос {i}", f"ответ {i}")

    _ask(fake_llm, db, "ещё", chat_id=CHAT)

    logged = next(r["content"] for r in db.run_logs if r["type"] == "input")
    assert logged["history"] == {"messages": expected, "from_reply": False}
    assert logged["has_history"] is bool(expected)
