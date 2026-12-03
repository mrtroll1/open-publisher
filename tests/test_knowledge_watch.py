"""Weekly knowledge watch: schema drift, aged knowledge with prices or dates, failing SQL (REP-125)."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend import interact
from backend.commands.knowledge_watch import (
    NOTIFICATION,
    SAVE_CALLBACK,
    SQL_TOOLS,
    KnowledgeWatch,
    diff_schemas,
    mentions_price_or_date,
    snapshot_of,
)
from backend.infrastructure.gateways.embedding_gateway import MemoryUnavailableError
from backend.infrastructure.memory.retriever import KnowledgeRetriever
from backend.interact.admin import AdminHandlers

BOT = Path(__file__).parent.parent / "src" / "client" / "telegram_bot"


class FakeGateway:
    """A read-only gateway that answers describe_schema's query with the given {table: {column: type}}."""

    def __init__(self, tables=None, error=None):
        self.tables = tables or {}
        self.error = error
        self.closed = False

    def execute(self, _sql, _params=()):
        if self.error:
            raise self.error
        return [
            {"table_name": t, "column_name": c, "type": kind, "nullable": True}
            for t, cols in self.tables.items() for c, kind in cols.items()
        ]

    def close(self):
        self.closed = True


class FakeWatchDb:
    def __init__(self):
        self.runs: list[datetime] = []
        self.snapshots: list[dict] = []
        self.notifications: list[dict] = []
        self.aged: list[dict] = []
        self.aged_calls: list[tuple] = []
        self.tool_errors: list[dict] = []
        self.knowledge: dict[str, list[dict]] = {}

    def last_knowledge_watch(self):
        return max(self.runs, default=None)

    def mark_knowledge_watch(self):
        self.runs.append(datetime.now(UTC))

    def latest_schema_snapshot(self, db):
        found = [s for s in self.snapshots if s["db"] == db]
        return found[-1]["tables"] if found else None

    def save_schema_snapshot(self, db, tables, draft=None):
        self.snapshots.append({"id": f"snap-{len(self.snapshots)}", "db": db, "tables": tables, "draft": draft,
                               "knowledge_id": None})
        return self.snapshots[-1]["id"]

    def get_schema_snapshot(self, snapshot_id):
        return next((s for s in self.snapshots if s["id"] == snapshot_id), None)

    def mark_schema_described(self, snapshot_id, knowledge_id):
        self.get_schema_snapshot(snapshot_id)["knowledge_id"] = knowledge_id

    def create_notification(self, type, payload):
        self.notifications.append({"type": type, "payload": payload})

    def list_aged_knowledge(self, months, since):
        self.aged_calls.append((months, since))
        return self.aged

    def list_tool_errors(self, tools, days):
        assert tools == SQL_TOOLS and days == 7
        return self.tool_errors

    def get_knowledge_by_domain(self, domain):
        return self.knowledge.get(domain, [])


OLD = {"subscription": {"id": "uuid", "status": "text", "legacy": "text"}, "old_prices": {"id": "uuid"}}
NEW = {
    "subscription": {"id": "uuid", "status": "text", "cancelled_at": "timestamp with time zone"},
    "tribute_payment": {"id": "uuid", "amount": "numeric"},
}


@pytest.fixture
def db():
    return FakeWatchDb()


def _watch(db, gateways, llm=None, **kwargs):
    llm = llm or MagicMock(call=MagicMock(return_value={"description": "tribute_payment — платежи Tribute"}))
    return KnowledgeWatch(db, llm, lambda: gateways, **kwargs)


def _seen(db, domain, tables):
    db.save_schema_snapshot(domain, tables)


def _text(db):
    assert len(db.notifications) == 1
    return db.notifications[0]["payload"]["text"]


# ── Schema drift ─────────────────────────────────────────────────────


def test_snapshot_is_what_describe_schema_returns_without_nullability():
    schema = {"t": [{"column": "id", "type": "uuid", "nullable": False}]}

    assert snapshot_of(schema) == {"t": {"id": "uuid"}}


def test_diff_names_new_and_removed_tables_and_columns():
    assert diff_schemas(OLD, NEW) == {
        "new_tables": {"tribute_payment": {"id": "uuid", "amount": "numeric"}},
        "new_columns": {"subscription": {"cancelled_at": "timestamp with time zone"}},
        "removed_tables": ["old_prices"],
        "removed_columns": {"subscription": ["legacy"]},
    }
    assert diff_schemas(OLD, OLD) == {}


def test_first_run_only_saves_the_snapshots(db):
    gateways = {"republic_db": FakeGateway({"posts": {"id": "integer"}}), "redefine_db": FakeGateway(NEW)}

    found = _watch(db, gateways).run_if_due()

    assert not db.notifications
    assert found["notified"] is False
    assert db.latest_schema_snapshot("republic_db") == {"posts": {"id": "integer"}}
    assert db.latest_schema_snapshot("redefine_db") == NEW
    assert all(g.closed for g in gateways.values())


def test_changes_are_reported_with_a_draft_and_a_save_button(db):
    _seen(db, "redefine_db", OLD)
    db.knowledge["redefine_db"] = [{"content": "subscription — текущая подписка"}]
    llm = MagicMock(call=MagicMock(return_value={"description": "tribute_payment — платежи Tribute"}))

    found = _watch(db, {"redefine_db": FakeGateway(NEW)}, llm).run_if_due()

    text = _text(db)
    assert db.notifications[0]["type"] == NOTIFICATION
    assert ("В redefine новые таблицы: tribute_payment; новые колонки: subscription.cancelled_at; "
            "удалены: таблица old_prices, колонка subscription.legacy. Описать?") in text
    snapshot = db.snapshots[-1]
    assert snapshot["tables"] == NEW
    assert "- tribute_payment: id uuid, amount numeric" in snapshot["draft"]
    assert "- subscription: cancelled_at timestamp with time zone" in snapshot["draft"]
    assert "Удалены: таблица old_prices, колонка subscription.legacy." in snapshot["draft"]
    assert "tribute_payment — платежи Tribute" in snapshot["draft"]
    assert snapshot["draft"] in text  # the admin confirms what he has seen
    assert db.notifications[0]["payload"]["buttons"] == [
        {"text": "Сохранить описание redefine", "callback_data": f"{SAVE_CALLBACK}{snapshot['id']}"},
    ]
    assert "subscription — текущая подписка" in llm.call.call_args.args[0]  # the model sees what is known
    assert found["schema_changes"] == 1


def test_reported_change_is_not_reported_again(db):
    _seen(db, "redefine_db", OLD)
    _watch(db, {"redefine_db": FakeGateway(NEW)}).run(None)

    _watch(db, {"redefine_db": FakeGateway(NEW)}).run(None)

    assert len(db.notifications) == 1


def test_draft_lists_the_changes_when_the_model_fails(db):
    _seen(db, "redefine_db", OLD)
    llm = MagicMock(call=MagicMock(side_effect=RuntimeError("overloaded")))

    _watch(db, {"redefine_db": FakeGateway(NEW)}, llm).run(None)

    draft = db.snapshots[-1]["draft"]
    assert "- tribute_payment: id uuid, amount numeric" in draft
    assert "Назначение" not in draft


def test_removals_need_no_model(db):
    _seen(db, "redefine_db", OLD)
    llm = MagicMock()

    _watch(db, {"redefine_db": FakeGateway({"subscription": OLD["subscription"]})}, llm).run(None)

    llm.call.assert_not_called()
    assert "В redefine удалены: таблица old_prices. Описать?" in _text(db)


def test_unreadable_schema_is_reported_and_keeps_the_old_snapshot(db):
    _seen(db, "republic_db", OLD)
    gateway = FakeGateway(error=ConnectionError("ssh tunnel is down\ntraceback…"))

    _watch(db, {"republic_db": gateway}).run(None)

    assert "Не удалось прочитать схему republic: ssh tunnel is down" in _text(db)
    assert "traceback" not in _text(db)
    assert db.latest_schema_snapshot("republic_db") == OLD
    assert not db.notifications[0]["payload"]["buttons"]
    assert gateway.closed


def test_save_button_fits_telegram_callback_data():
    assert len(f"{SAVE_CALLBACK}7b85da98-932a-42c3-ada5-fa94a2c34a44".encode()) <= 64


def test_long_message_fits_telegram_and_the_full_draft_is_kept(db):
    _seen(db, "redefine_db", {})
    wide = {f"table_{i}": {f"column_{j}": "text" for j in range(30)} for i in range(20)}

    _watch(db, {"redefine_db": FakeGateway(wide)}).run(None)

    assert len(_text(db)) <= 4096
    assert "table_19" in db.snapshots[-1]["draft"]


# ── Weekly schedule ──────────────────────────────────────────────────


def test_runs_once_a_week(db):
    watch = _watch(db, {})
    db.runs.append(datetime.now(UTC) - timedelta(days=6, hours=23))

    assert watch.run_if_due() is None
    assert len(db.runs) == 1

    db.runs[0] = datetime.now(UTC) - timedelta(days=7, minutes=1)

    assert watch.run_if_due() is not None
    assert len(db.runs) == 2


def test_failed_run_is_not_retried_on_the_next_tick(db):
    db.list_tool_errors = MagicMock(side_effect=RuntimeError("db is down"))
    watch = _watch(db, {})

    with pytest.raises(RuntimeError):
        watch.run_if_due()

    assert len(db.runs) == 1


# ── Aged knowledge ───────────────────────────────────────────────────


@pytest.mark.parametrize("text", [
    "Месячная подписка стоит 390 ₽",
    "годовая — 5400 руб.",
    "Подписка €5 в месяц",
    "Цена для студентов ниже",
    "стоимость годовой подписки",
    "Тарифы меняются раз в год",
    "Переезд на новый Stripe 01.04.2026",
    "go-live 2026-04",
    "Редакция с 3 апреля работает иначе",
    "В 2025 году запустили Weekly",
])
def test_prices_and_dates_are_noticed(text):
    assert mentions_price_or_date(text)


@pytest.mark.parametrize("text", [
    "Отвечай читателям вежливо и коротко",
    "Ценный автор, работает через ИП",
    "В центре внимания — политика",
    "У статьи 3 автора и 12 тегов",
])
def test_plain_text_is_not_noticed(text):
    assert not mentions_price_or_date(text)


def test_aged_entries_with_prices_or_dates_are_listed(db):
    db.aged = [
        {"id": "id-1", "domain": "payments", "title": "Цены подписки", "content": "Месяц — 390 ₽"},
        {"id": "id-2", "domain": "editorial", "title": "Тон", "content": "Пиши коротко"},
        {"id": "id-3", "domain": "general", "title": "", "content": "С 1 марта работаем через Mailgun"},
    ]

    found = _watch(db, {}, stale_months=6).run(None)

    text = _text(db)
    assert "Записи старше 6 мес. с ценами или датами" in text
    assert "• [payments] Цены подписки — id-1" in text
    assert "• [general] С 1 марта работаем через Mailgun — id-3" in text
    assert "id-2" not in text
    assert found["aged"] is True


def test_aged_entries_are_asked_for_since_the_previous_run(db):
    previous = datetime.now(UTC) - timedelta(days=8)
    db.runs.append(previous)

    _watch(db, {}, stale_months=3).run_if_due()

    assert db.aged_calls == [(3, previous)]


def test_long_list_of_aged_entries_is_counted_not_listed(db):
    db.aged = [{"id": f"id-{i}", "domain": "d", "title": f"Цена {i}", "content": "100 ₽"} for i in range(20)]

    _watch(db, {}).run(None)

    assert "id-14" in _text(db) and "id-15" not in _text(db)
    assert "…и ещё 5" in _text(db)


# ── SQL errors ───────────────────────────────────────────────────────


def test_sql_errors_are_counted_by_run_with_the_most_frequent_first(db):
    missing = 'column "cancelled" does not exist\nLINE 2: WHERE cancelled'
    db.tool_errors = [
        {"run_id": "run-1", "tool": "redefine_db", "error": missing},
        {"run_id": "run-1", "tool": "redefine_db", "error": missing},
        {"run_id": "run-2", "tool": "redefine_db", "error": missing},
        {"run_id": "run-2", "tool": "republic_db", "error": 'relation "articles" does not exist'},
    ]

    found = _watch(db, {}).run(None)

    lines = _text(db).splitlines()
    assert "SQL-инструменты за неделю: запусков с ошибкой — 2, ошибок — 4. Чему доучить:" in lines
    assert lines[-2:] == [
        '• redefine_db ×3: column "cancelled" does not exist',
        '• republic_db ×1: relation "articles" does not exist',
    ]
    assert found["sql_errors"] is True


def test_nothing_found_means_no_message(db):
    _seen(db, "redefine_db", NEW)

    found = _watch(db, {"redefine_db": FakeGateway(NEW)}).run_if_due()

    assert not db.notifications
    assert found == {"schema_changes": 0, "aged": False, "sql_errors": False, "notified": False}


# ── The button ───────────────────────────────────────────────────────


@pytest.fixture
def api(db):
    """backend.api as the handler imports it: the database and the knowledge retriever."""
    module = SimpleNamespace(db=db, retriever=MagicMock())
    module.retriever.store.return_value = "entry-1"
    with patch.dict(sys.modules, {"backend.api": module}):
        yield module


def _press(snapshot_id):
    return AdminHandlers().schema_describe({"snapshot_id": snapshot_id}, {})["messages"][0]["text"]


def test_button_saves_the_draft_as_meta_knowledge_of_the_database(db, api):
    snapshot_id = db.save_schema_snapshot("redefine_db", NEW, "Изменения схемы базы redefine …")

    reply = _press(snapshot_id)

    api.retriever.store.assert_called_once_with(
        "Изменения схемы базы redefine …", "redefine_db", "schema_watch", tier="meta", replace_duplicate=False,
    )
    assert db.get_schema_snapshot(snapshot_id)["knowledge_id"] == "entry-1"
    assert "redefine_db" in reply and "/kedit entry-1" in reply


def test_second_press_does_not_save_twice(db, api):
    snapshot_id = db.save_schema_snapshot("redefine_db", NEW, "черновик")
    _press(snapshot_id)

    reply = _press(snapshot_id)

    assert api.retriever.store.call_count == 1
    assert reply == "Уже сохранено: entry-1"


def test_button_of_an_unknown_or_unchanged_snapshot_saves_nothing(db, api):
    unchanged = db.save_schema_snapshot("redefine_db", NEW)

    assert _press("no-such-id") == "Описание не найдено."
    assert _press(unchanged) == "Описание не найдено."
    api.retriever.store.assert_not_called()


def test_button_can_be_pressed_again_after_memory_was_unavailable(db, api):
    snapshot_id = db.save_schema_snapshot("redefine_db", NEW, "черновик")
    api.retriever.store.side_effect = MemoryUnavailableError

    reply = _press(snapshot_id)

    assert reply == str(MemoryUnavailableError())
    assert db.get_schema_snapshot(snapshot_id)["knowledge_id"] is None


def test_store_keeps_similar_entries_when_asked_not_to_replace():
    knowledge_db, embed = MagicMock(), MagicMock()
    knowledge_db.find_duplicate.return_value = "older-entry"

    KnowledgeRetriever(knowledge_db, embed).store("текст", "redefine_db", "schema_watch", replace_duplicate=False)

    knowledge_db.find_duplicate.assert_not_called()
    knowledge_db.deactivate_knowledge.assert_not_called()
    knowledge_db.save_knowledge_entry.assert_called_once()


# ── Bot wiring (read as source: aiogram is not installed for tests) ──


def test_bot_sends_the_message_and_routes_the_button_to_the_backend():
    notifications = (BOT / "handlers" / "goal_notifications.py").read_text()
    main = (BOT / "main.py").read_text()

    assert f'n.get("type") == "{NOTIFICATION}"' in notifications
    assert f'removeprefix("{SAVE_CALLBACK}")' in notifications
    assert f'dp.callback_query.register(schema_callback, lambda c: c.data and c.data.startswith("{SAVE_CALLBACK}"))' in main
    action = notifications.split('backend_client.interact("')[-1].split('"')[0]
    assert action == "schema_describe" and action in interact._HANDLERS
