"""Weekly knowledge watch: schema drift, aged knowledge with prices or dates, failing SQL (REP-125)."""

import ast
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import anthropic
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
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway
from backend.infrastructure.gateways.embedding_gateway import MemoryUnavailableError
from backend.infrastructure.gateways.query_gateway import QueryGateway
from backend.infrastructure.memory.retriever import KnowledgeRetriever
from backend.interact.admin import AdminHandlers

SRC = Path(__file__).parent.parent / "src"
BOT = SRC / "client" / "telegram_bot"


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
        self.reported: list[str] = []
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
                               "claimed": False, "knowledge_id": None})
        return self.snapshots[-1]["id"]

    def get_schema_snapshot(self, snapshot_id):
        return next((s for s in self.snapshots if s["id"] == snapshot_id), None)

    def claim_schema_draft(self, snapshot_id):
        snapshot = self.get_schema_snapshot(snapshot_id)
        if snapshot["claimed"]:
            return False
        snapshot["claimed"] = True
        return True

    def release_schema_draft(self, snapshot_id):
        self.get_schema_snapshot(snapshot_id)["claimed"] = False

    def mark_schema_described(self, snapshot_id, knowledge_id):
        self.get_schema_snapshot(snapshot_id)["knowledge_id"] = knowledge_id

    def create_notification(self, type, payload):
        self.notifications.append({"type": type, "payload": payload})

    def list_aged_knowledge(self, months):
        """As the repository: what was reported is not returned again."""
        return [e for e in self.aged if e["id"] not in self.reported]

    def mark_knowledge_reported(self, entry_ids):
        self.reported += entry_ids

    def list_tool_errors(self, tools, days):
        assert tools == SQL_TOOLS and days == 7
        return self.tool_errors

    def get_knowledge_by_domain(self, domain):
        return self.knowledge.get(domain, [])


_KEPT = {"user": {"id": "uuid"}, "payment_transaction": {"id": "uuid"}, "promo_code": {"id": "uuid"}}
OLD = {**_KEPT, "subscription": {"id": "uuid", "status": "text", "legacy": "text"}, "old_prices": {"id": "uuid"}}
NEW = {
    **_KEPT,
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
    assert "(предположение по названиям, проверить): tribute_payment — платежи Tribute" in snapshot["draft"]
    assert snapshot["draft"] in text  # the admin confirms what he has seen
    assert db.notifications[0]["payload"]["buttons"] == [
        {"text": "Сохранить описание redefine", "callback_data": f"{SAVE_CALLBACK}{snapshot['id']}"},
    ]
    assert "subscription — текущая подписка" in llm.call.call_args.args[0]  # the model sees what is known
    assert llm.call.call_args.kwargs["timeout"] == 60  # a silent model must not hang the watch
    assert found["schema_changes"] == 1


def test_reported_change_is_not_reported_again(db):
    _seen(db, "redefine_db", OLD)
    _watch(db, {"redefine_db": FakeGateway(NEW)}).run()

    _watch(db, {"redefine_db": FakeGateway(NEW)}).run()

    assert len(db.notifications) == 1


def test_draft_lists_the_changes_when_the_model_fails(db):
    _seen(db, "redefine_db", OLD)
    llm = MagicMock(call=MagicMock(side_effect=RuntimeError("overloaded")))

    _watch(db, {"redefine_db": FakeGateway(NEW)}, llm).run()

    draft = db.snapshots[-1]["draft"]
    assert "- tribute_payment: id uuid, amount numeric" in draft
    assert "Назначение" not in draft


def test_removals_need_no_model(db):
    _seen(db, "redefine_db", OLD)
    llm = MagicMock()
    without_prices = {t: cols for t, cols in OLD.items() if t != "old_prices"}

    _watch(db, {"redefine_db": FakeGateway(without_prices)}, llm).run()

    llm.call.assert_not_called()
    assert "В redefine удалены: таблица old_prices. Описать?" in _text(db)


def test_unreadable_schema_is_reported_and_keeps_the_old_snapshot(db):
    _seen(db, "republic_db", OLD)
    gateway = FakeGateway(error=ConnectionError("ssh tunnel is down\ntraceback…"))

    _watch(db, {"republic_db": gateway}).run()

    assert "Не удалось прочитать схему republic: ssh tunnel is down" in _text(db)
    assert "DELETE FROM" not in _text(db)  # a failed connection is not a reason to reset the snapshot
    assert "traceback" not in _text(db)
    assert db.latest_schema_snapshot("republic_db") == OLD
    assert not db.notifications[0]["payload"]["buttons"]
    assert gateway.closed


@pytest.mark.parametrize(("answer", "reason"), [
    ({}, "схема пуста"),                                  # grants revoked, search_path broken
    ({"user": {"id": "uuid"}}, "пропало 4 из 5 таблиц"),  # a wrong database
    ({t: cols for t, cols in OLD.items() if t not in ("user", "promo_code")}, "пропало 2 из 5 таблиц"),
], ids=["empty", "other database", "over 30% gone"])
def test_lost_access_is_not_taken_for_dropped_tables(db, answer, reason):
    _seen(db, "redefine_db", OLD)
    llm = MagicMock()

    _watch(db, {"redefine_db": FakeGateway(answer)}, llm).run()

    assert f"Не удалось прочитать схему redefine: {reason}" in _text(db)
    # Tables dropped on purpose look the same: the admin is told how to start from a fresh snapshot.
    assert "DELETE FROM schema_snapshots WHERE db = 'redefine_db';" in _text(db)
    assert db.latest_schema_snapshot("redefine_db") == OLD  # next week compares with the real schema
    assert len(db.snapshots) == 1
    assert not db.notifications[0]["payload"]["buttons"]  # nothing to save as «удалены»
    llm.call.assert_not_called()


def test_empty_schema_on_the_first_run_is_not_saved(db):
    _watch(db, {"redefine_db": FakeGateway({})}).run()

    assert not db.snapshots
    assert "Не удалось прочитать схему redefine: схема пуста" in _text(db)
    assert "DELETE FROM" not in _text(db)  # no snapshot to reset


def test_save_button_fits_telegram_callback_data():
    assert len(f"{SAVE_CALLBACK}7b85da98-932a-42c3-ada5-fa94a2c34a44".encode()) <= 64


def test_long_lists_in_the_summary_are_counted(db):
    _seen(db, "redefine_db", {"t": {"id": "uuid"}})
    grown = {"t": {"id": "uuid", **{f"column_{i}": "text" for i in range(12)}}}

    _watch(db, {"redefine_db": FakeGateway(grown)}).run()

    summary = _text(db).splitlines()[2]
    assert summary == ("В redefine новые колонки: " + ", ".join(f"t.column_{i}" for i in range(8))
                       + " и ещё 4. Описать?")


def test_big_schema_change_never_cuts_aged_entries_and_errors(db):
    """Aged entries are shown once: a long schema section must not push them out of the message."""
    _seen(db, "redefine_db", {"t": {"id": "uuid"}})
    _seen(db, "republic_db", {"t": {"id": "uuid"}})
    wide = {"t": {"id": "uuid"}, **{f"table_{i}": {f"column_{j}": "text" for j in range(30)} for i in range(20)}}
    db.aged = [{"id": f"00000000-0000-0000-0000-0000000000{i:02d}", "domain": "payments",
                "title": "Цена " + "очень длинный заголовок " * 5, "content": "100 ₽"} for i in range(10)]
    db.tool_errors = [{"run_id": f"run-{i}", "tool": "sql_read", "error": f"ошибка {i} " + "x" * 300}
                      for i in range(5)]

    found = _watch(db, {"redefine_db": FakeGateway(wide), "republic_db": FakeGateway(wide)}).run()

    text = _text(db)
    assert len(text) <= 4096
    assert "В redefine новые таблицы: table_0" in text and "В republic новые таблицы: table_0" in text
    assert text.count("(по кнопке сохранится целиком)") == 2
    assert "table_19" in db.snapshots[-1]["draft"]
    assert all(e["id"] in text for e in db.aged)
    assert db.reported == [e["id"] for e in db.aged]
    assert all(f"• sql_read ×1: ошибка {i} " in text for i in range(5))
    assert text.endswith("x")  # the last error line is whole
    assert found["aged"] == 10


# ── Weekly schedule ──────────────────────────────────────────────────


def test_runs_once_a_week(db):
    watch = _watch(db, {})
    db.runs.append(datetime.now(UTC) - timedelta(days=6, hours=23))

    assert watch.run_if_due() is None
    assert len(db.runs) == 1

    db.runs[0] = datetime.now(UTC) - timedelta(days=7, minutes=1)

    assert watch.run_if_due() is not None
    assert len(db.runs) == 2


def test_failed_run_is_not_retried_on_the_next_check(db):
    db.list_tool_errors = MagicMock(side_effect=RuntimeError("db is down"))
    watch = _watch(db, {})

    with pytest.raises(RuntimeError):
        watch.run_if_due()

    assert len(db.runs) == 1


def test_watch_has_its_own_background_task_apart_from_goal_monitor():
    """Reading schemas over SSH and asking the model may take minutes: GoalMonitor must not wait for it."""
    tree = ast.parse((SRC / "backend" / "run.py").read_text())
    loops = {n.name: ast.unparse(n) for n in tree.body if isinstance(n, ast.AsyncFunctionDef)}

    assert "KnowledgeWatch" not in loops["_goal_monitor_loop"]
    assert "watch.run_if_due" in loops["_knowledge_watch_loop"]
    assert "create_task(_knowledge_watch_loop())" in loops["lifespan"]


def test_unreachable_database_and_silent_model_time_out():
    connect = MagicMock()
    gateway = QueryGateway("ssh-host", "user", "key", db_host="db", db_port=5432, db_name="redefine",
                           db_user="ro", db_pass="secret")
    gateway._tunnel = MagicMock(is_active=True, local_bind_port=5433)
    with patch("backend.infrastructure.gateways.query_gateway.psycopg2.connect", connect):
        gateway._ensure_conn()
    assert connect.call_args.kwargs["connect_timeout"] == 10

    llm = ClaudeGateway.__new__(ClaudeGateway)
    llm._model, llm._client = "fast", MagicMock()
    create = llm._client.messages.create
    answer = MagicMock(content=[MagicMock(type="text", text='{"a": 1}')], stop_reason="end_turn")
    create.return_value = answer
    with patch("backend.infrastructure.gateways.claude_gateway.llm_journal"):
        assert llm.call("prompt", timeout=60) == {"a": 1}
        assert create.call_args.kwargs["timeout"] == 60
        llm.call("prompt")
        assert "timeout" not in create.call_args.kwargs
        # The retry without the rejected schema keeps the timeout.
        rejected = anthropic.BadRequestError("output_config.format: schema is not supported",
                                             response=MagicMock(status_code=400), body=None)
        create.side_effect = [rejected, answer]
        llm.call("prompt", schema={"type": "object"}, timeout=60)
        assert [c.kwargs["timeout"] for c in create.call_args_list[-2:]] == [60, 60]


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


def test_aged_entries_with_prices_or_dates_are_listed_and_marked_as_shown(db):
    db.aged = [
        {"id": "id-1", "domain": "payments", "title": "Цены подписки", "content": "Месяц — 390 ₽"},
        {"id": "id-2", "domain": "editorial", "title": "Тон", "content": "Пиши коротко"},
        {"id": "id-3", "domain": "general", "title": "", "content": "С 1 марта работаем через Mailgun"},
    ]

    found = _watch(db, {}, stale_months=6).run()

    text = _text(db)
    assert "Записи старше 6 мес. с ценами или датами" in text
    assert "• id-1 [payments] Цены подписки" in text
    assert "• id-3 [general] С 1 марта работаем через Mailgun" in text
    assert "id-2" not in text
    assert db.reported == ["id-1", "id-3"]
    assert found["aged"] == 2


def test_entries_over_the_limit_come_in_the_next_message(db):
    db.aged = [{"id": f"id-{i:02d}", "domain": "d", "title": f"Цена {i}", "content": "100 ₽"} for i in range(13)]

    _watch(db, {}).run()

    first = db.notifications[0]["payload"]["text"]
    assert "id-09" in first and "id-10" not in first
    assert "…и ещё 3 — в следующий раз" in first
    assert db.reported == [f"id-{i:02d}" for i in range(10)]

    _watch(db, {}).run()

    second = db.notifications[1]["payload"]["text"]
    assert all(f"id-{i}" in second for i in (10, 11, 12)) and "id-09" not in second

    _watch(db, {}).run()

    assert len(db.notifications) == 2  # everything was shown: silence


# ── SQL errors ───────────────────────────────────────────────────────


def test_support_agents_sql_tools_are_watched_too():
    """On prod the SQL of a week mostly runs through the support agent's sql_read."""
    assert {"republic_db", "redefine_db", "agent_db", "describe_schema", "sql_read", "propose_write"} == set(SQL_TOOLS)
    support = (SRC / "backend" / "commands" / "support_agent.py").read_text()
    assert '_tool("sql_read"' in support and '"propose_write"' in support


def test_sql_errors_are_counted_by_run_with_the_most_frequent_first(db):
    missing = 'column "cancelled" does not exist\nLINE 2: WHERE cancelled'
    db.tool_errors = [
        {"run_id": "run-1", "tool": "sql_read", "error": missing},
        {"run_id": "run-1", "tool": "sql_read", "error": missing},
        {"run_id": "run-2", "tool": "sql_read", "error": missing},
        {"run_id": "run-2", "tool": "republic_db", "error": 'relation "articles" does not exist'},
    ]

    found = _watch(db, {}).run()

    lines = _text(db).splitlines()
    assert "SQL-инструменты за неделю: запусков с ошибкой — 2, ошибок — 4. Чему доучить:" in lines
    assert lines[-2:] == [
        '• sql_read ×3: column "cancelled" does not exist',
        '• republic_db ×1: relation "articles" does not exist',
    ]
    assert found["sql_errors"] is True


def test_nothing_found_means_no_message(db):
    _seen(db, "redefine_db", NEW)

    found = _watch(db, {"redefine_db": FakeGateway(NEW)}).run_if_due()

    assert not db.notifications
    assert found == {"schema_changes": 0, "aged": 0, "sql_errors": False, "notified": False}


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


def test_button_saves_the_draft_as_searchable_knowledge_of_the_database(db, api):
    """tier specific: the model's guess is found when asked about, not put into every prompt."""
    snapshot_id = db.save_schema_snapshot("redefine_db", NEW, "Изменения схемы базы redefine …")

    reply = _press(snapshot_id)

    api.retriever.store.assert_called_once_with(
        "Изменения схемы базы redefine …", "redefine_db", "schema_watch", tier="specific", replace_duplicate=False,
    )
    assert db.get_schema_snapshot(snapshot_id)["knowledge_id"] == "entry-1"
    assert "redefine_db" in reply and "/kedit entry-1" in reply


def test_second_press_does_not_save_twice(db, api):
    snapshot_id = db.save_schema_snapshot("redefine_db", NEW, "черновик")
    _press(snapshot_id)

    reply = _press(snapshot_id)

    assert api.retriever.store.call_count == 1
    assert reply == "Уже сохранено."


def test_press_during_a_save_in_progress_does_not_save_twice(db, api):
    """A double tap: the second press arrives while the first one waits for the embedding."""
    snapshot_id = db.save_schema_snapshot("redefine_db", NEW, "черновик")
    replies = []

    def slow_store(*_args, **_kwargs):
        replies.append(_press(snapshot_id))
        return "entry-1"

    api.retriever.store.side_effect = slow_store

    _press(snapshot_id)

    assert api.retriever.store.call_count == 1
    assert replies == ["Уже сохранено."]


def test_button_of_an_unknown_or_unchanged_snapshot_saves_nothing(db, api):
    unchanged = db.save_schema_snapshot("redefine_db", NEW)

    assert _press("no-such-id") == "Описание не найдено."
    assert _press(unchanged) == "Описание не найдено."
    api.retriever.store.assert_not_called()


@pytest.mark.parametrize("failure", [MemoryUnavailableError(), RuntimeError("db is down")], ids=["memory", "other"])
def test_button_can_be_pressed_again_after_a_failed_save(db, api, failure):
    snapshot_id = db.save_schema_snapshot("redefine_db", NEW, "черновик")
    api.retriever.store.side_effect = failure

    if isinstance(failure, MemoryUnavailableError):
        assert _press(snapshot_id) == str(failure)
    else:
        with pytest.raises(RuntimeError):
            _press(snapshot_id)

    api.retriever.store.side_effect = None
    assert "/kedit entry-1" in _press(snapshot_id)


def test_claim_of_a_draft_is_one_conditional_update():
    """Atomic in the database: of two concurrent presses only one changes the row."""
    repo = (SRC / "backend" / "infrastructure" / "repositories" / "postgres" / "watch_repo.py").read_text()
    claim = repo[repo.index("def claim_schema_draft"):repo.index("def release_schema_draft")]

    assert "UPDATE schema_snapshots SET described_at = NOW()" in claim
    assert "AND described_at IS NULL" in claim
    assert "cur.rowcount == 1" in claim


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


def test_only_an_admin_can_press_the_button():
    tree = ast.parse((BOT / "handlers" / "goal_notifications.py").read_text())
    callback = ast.unparse(next(n for n in tree.body if getattr(n, "name", "") == "schema_callback"))

    guard = "if not is_admin(callback.from_user.id):"
    assert guard in callback
    assert callback.index(guard) < callback.index("backend_client.interact")
