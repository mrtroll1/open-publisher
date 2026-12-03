"""Support agent — finds the reader, proposes DB fixes, writes only after confirmation."""

from unittest.mock import MagicMock

import pytest
from conftest import FakeDb

from backend.commands.draft_support import TechSupportHandler
from backend.commands.support_agent import SupportAgent
from backend.infrastructure.gateways.query_gateway import QueryGateway
from backend.infrastructure.memory.reader_lookup import ReaderLookup
from backend.models import IncomingEmail, SupportAction, SupportDraft

LINK_SQL = "UPDATE users SET redefine_user_id = 'u-1' WHERE id = 7 AND redefine_user_id IS NULL"


class FakeGateway:
    """Query gateway stand-in: canned rows by SQL substring, records writes."""

    def __init__(self, rows: dict[str, list[dict]] | None = None, counts: list[int] | None = None):
        self._rows = rows or {}
        self._counts = counts
        self.reads: list[tuple[str, object]] = []
        self.writes: list[dict] = []

    def execute(self, sql, params=()):
        self.reads.append((sql, params))
        return next((rows for key, rows in self._rows.items() if key in sql), [])

    def execute_writes(self, statements, *, commit, expected=None):
        self.writes.append({"statements": statements, "commit": commit, "expected": expected})
        return self._counts or [1] * len(statements)


class FakeKnowledge:
    def retrieve_full_domain(self, domain):
        return f"knowledge of {domain}"


def _agent(llm, *, read=None, write=None, db=None):
    read = read if read is not None else {"republic": FakeGateway(), "redefine": FakeGateway()}
    return SupportAgent(llm, db or FakeDb(), FakeKnowledge(), read_gws=read, write_gws=write)


def _submit(reply="Починил.", findings="нашёл", can_answer=True):  # noqa: FBT002
    return {"name": "submit", "args": {"reply": reply, "findings": findings, "can_answer": can_answer}}


# ── The loop ────────────────────────────────────────────────────────


def test_agent_reads_then_submits(fake_llm):
    redefine = FakeGateway({"FROM subscription LIMIT": [{"id": "s-1", "status": "ACTIVE"}]})
    fake_llm.enqueue_tool_response(None, [
        {"name": "sql_read", "args": {"db": "redefine", "sql": "SELECT * FROM subscription LIMIT 1"}}])
    fake_llm.enqueue_tool_response(None, [_submit(reply="Подписка активна.", findings="всё в порядке")])
    db = FakeDb()

    case = _agent(fake_llm, read={"redefine": redefine}, db=db).run("письмо")

    assert (case.reply, case.findings, case.can_answer) == ("Подписка активна.", "всё в порядке", True)
    assert case.actions == []
    logged = [(e["type"], e["content"].get("tool")) for e in db.run_logs if e["run_id"] == case.run_id]
    assert ("tool_call", "sql_read") in logged and ("tool_call", "submit") in logged


def test_submit_ends_the_loop_without_another_llm_call(fake_llm):
    fake_llm.enqueue_tool_response(None, [_submit()])
    fake_llm.enqueue_tool_response("must not be requested", None)

    _agent(fake_llm).run("письмо")

    assert len(fake_llm._tool_responses) == 1


def test_run_without_submit_leaves_no_reply_to_send(fake_llm):
    fake_llm.enqueue_tool_response("Не разобрался.", None)

    case = _agent(fake_llm).run("письмо")

    assert case.reply == ""
    assert case.findings == "Не разобрался."
    assert not case.can_answer


def test_sql_error_is_feedback_not_a_crash(fake_llm):
    redefine = MagicMock()
    redefine.execute.side_effect = [[], Exception("column nope does not exist")]  # prices, then the bad query
    fake_llm.enqueue_tool_response(None, [{"name": "sql_read", "args": {"db": "redefine", "sql": "SELECT nope"}}])
    fake_llm.enqueue_tool_response(None, [_submit()])

    case = _agent(fake_llm, read={"redefine": redefine}).run("письмо")

    assert case.submitted


# ── Context ─────────────────────────────────────────────────────────


def test_prompt_carries_live_prices_schema_and_knowledge(fake_llm):
    redefine = FakeGateway({"subscription_price": [
        {"type": "MONTH", "currency": "RUB", "value": 2500}, {"type": "YEAR", "currency": "EUR", "value": 150}]})
    prompt = _agent(fake_llm, read={"redefine": redefine})._system_prompt()

    assert "- месяц: 2625 ₽ (2500 ₽ + 5% НДС)" in prompt and "- год: 150 €" in prompt
    assert "tribute_subscription" in prompt and "redefine_subscription_expires_at" in prompt
    assert "apple_iap_subscription" in prompt
    assert "knowledge of tech_support" in prompt
    assert "{{" not in prompt


def test_without_write_connections_agent_cannot_propose_writes(fake_llm):
    agent = _agent(fake_llm, write={})

    assert "propose_write" not in [t.name for t in agent._tools(MagicMock())]
    assert "запись недоступна" in agent._system_prompt()


# ── Writes: proposed, then confirmed ────────────────────────────────


def test_propose_write_is_a_dry_run_and_becomes_a_pending_action(fake_llm):
    republic = FakeGateway()
    fake_llm.enqueue_tool_response(None, [
        {"name": "propose_write", "args": {"db": "republic", "sql": LINK_SQL, "reason": "нет связки"}}])
    fake_llm.enqueue_tool_response(None, [_submit()])

    case = _agent(fake_llm, write={"republic": republic}).run("письмо")

    assert republic.writes == [{"statements": [LINK_SQL], "commit": False, "expected": None}]
    assert case.actions == [SupportAction(db="republic", sql=LINK_SQL, reason="нет связки", rows=1)]
    assert case.actions[0].result == ""


def test_second_proposal_is_dry_run_on_top_of_the_first(fake_llm):
    redefine = FakeGateway()
    second = "UPDATE tribute_payment SET user_id = 'u-1' WHERE telegram_user_id = 5 AND user_id IS NULL"
    first = "UPDATE tribute_subscription SET user_id = 'u-1' WHERE id = 't-1' AND user_id IS NULL"
    fake_llm.enqueue_tool_response(None, [
        {"name": "propose_write", "args": {"db": "redefine", "sql": first, "reason": "a"}},
        {"name": "propose_write", "args": {"db": "redefine", "sql": second, "reason": "b"}}])
    fake_llm.enqueue_tool_response(None, [_submit()])

    _agent(fake_llm, write={"redefine": redefine}).run("письмо")

    assert redefine.writes[1]["statements"] == [first, second]


@pytest.mark.parametrize("sql", [
    "SELECT 1", "DROP TABLE users", "UPDATE users SET ban = true WHERE id = 1; DELETE FROM users WHERE id = 2",
])
def test_only_a_single_write_statement_can_be_proposed(fake_llm, sql):
    republic = FakeGateway()
    fake_llm.enqueue_tool_response(None, [
        {"name": "propose_write", "args": {"db": "republic", "sql": sql, "reason": "x"}}])
    fake_llm.enqueue_tool_response(None, [_submit()])

    case = _agent(fake_llm, write={"republic": republic}).run("письмо")

    assert case.actions == [] and republic.writes == []


def test_write_touching_no_rows_is_not_proposed(fake_llm):
    republic = FakeGateway(counts=[0])
    fake_llm.enqueue_tool_response(None, [
        {"name": "propose_write", "args": {"db": "republic", "sql": LINK_SQL, "reason": "x"}}])
    fake_llm.enqueue_tool_response(None, [_submit()])

    case = _agent(fake_llm, write={"republic": republic}).run("письмо")

    assert case.actions == []


def test_execute_commits_each_db_in_one_transaction_expecting_dry_run_counts(fake_llm):
    republic, redefine = FakeGateway(), FakeGateway(counts=[1, 2])
    actions = [
        SupportAction(db="redefine", sql="UPDATE a SET x = 1 WHERE id = 1", reason="r", rows=1),
        SupportAction(db="republic", sql=LINK_SQL, reason="r", rows=1),
        SupportAction(db="redefine", sql="UPDATE b SET x = 1 WHERE a_id = 1", reason="r", rows=2),
    ]

    _agent(fake_llm, write={"republic": republic, "redefine": redefine}).execute(actions)

    assert redefine.writes == [{"statements": [actions[0].sql, actions[2].sql], "commit": True, "expected": [1, 2]}]
    assert republic.writes == [{"statements": [LINK_SQL], "commit": True, "expected": [1]}]
    assert [a.result for a in actions] == ["выполнено, строк: 1", "выполнено, строк: 1", "выполнено, строк: 2"]


def test_failed_execution_is_reported_on_the_action(fake_llm):
    republic = MagicMock()
    republic.execute_writes.side_effect = ValueError("Затронуто строк [0], ожидалось [1] — ничего не изменено")
    action = SupportAction(db="republic", sql=LINK_SQL, reason="r", rows=1)

    _agent(fake_llm, write={"republic": republic}).execute([action])

    assert action.result.startswith("ошибка, ничего не изменено")


# ── Transactions in the gateway ─────────────────────────────────────


class FakeCursor:
    def __init__(self, log, rowcounts):
        self._log, self._rowcounts, self.rowcount = log, iter(rowcounts), -1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._log.append(sql)
        if sql not in ("BEGIN", "COMMIT", "ROLLBACK"):
            self.rowcount = next(self._rowcounts)


def _gateway(rowcounts):
    gw = QueryGateway("host", "user", "key", db_host="h", db_port=5432, db_name="d", db_user="u", db_pass="p")
    log: list[str] = []
    gw._conn = MagicMock(closed=False)
    gw._conn.cursor.side_effect = lambda: FakeCursor(log, rowcounts)
    gw._ensure_conn = lambda: None
    return gw, log


def test_gateway_dry_run_rolls_back():
    gw, log = _gateway([1])

    assert gw.execute_writes([LINK_SQL], commit=False) == [1]
    assert log == ["BEGIN", LINK_SQL, "ROLLBACK"]


def test_gateway_commits_when_counts_match_the_dry_run():
    gw, log = _gateway([1])

    assert gw.execute_writes([LINK_SQL], commit=True, expected=[1]) == [1]
    assert log[-1] == "COMMIT"


def test_gateway_does_not_commit_when_data_changed_since_dry_run():
    gw, log = _gateway([0])
    conn = gw._conn

    with pytest.raises(ValueError, match="ничего не изменено"):
        gw.execute_writes([LINK_SQL], commit=True, expected=[1])

    assert "COMMIT" not in log
    conn.close.assert_called_once()


def test_gateway_refuses_non_writes_before_touching_the_db():
    gw, log = _gateway([])

    with pytest.raises(ValueError):
        gw.execute_writes(["SELECT 1"], commit=True)

    assert log == []


# ── Reader lookup ───────────────────────────────────────────────────


def test_lookup_joins_redefine_tribute_apple_and_republic_mirror():
    redefine = FakeGateway({
        'FROM "user"': [{"id": "u-1", "email": "r@x.io", "telegram_id": "555"}],
        "FROM subscription": [{"id": "s-1", "status": "CANCELLED"}],
        "FROM tribute_subscription WHERE user_id": [{"id": "t-1", "status": "ACTIVE"}],
        "FROM apple_iap_subscription": [{"id": "a-1", "status": "ACTIVE"}],
        "user_id IS NULL": [{"id": "t-2", "telegram_username": "reader"}],
    })
    republic = FakeGateway({"FROM users": [{"id": 7, "redefine_user_id": None}]})

    found = ReaderLookup(republic=republic, redefine=redefine).find("R@x.io", "@Reader")

    user = found["redefine_users"][0]
    assert user["subscriptions"] == [{"id": "s-1", "status": "CANCELLED"}]
    assert user["tribute_subscriptions"] == [{"id": "t-1", "status": "ACTIVE"}]
    assert user["apple_subscriptions"] == [{"id": "a-1", "status": "ACTIVE"}]
    assert found["tribute_unlinked"] == [{"id": "t-2", "telegram_username": "reader"}]
    assert found["republic_users"] == [{"id": 7, "redefine_user_id": None}]
    assert redefine.reads[0][1] == {"email": "R@x.io", "telegram": "Reader"}
    assert republic.reads[0][1] == {"email": "R@x.io", "redefine_ids": ["u-1"]}


def test_lookup_without_connections_finds_nothing():
    assert ReaderLookup().find("r@x.io") == {"redefine_users": [], "tribute_unlinked": [], "republic_users": []}


# ── Handler: email → draft, instruction → redraft ───────────────────


def _email(**overrides):
    defaults = dict(uid="e1", from_addr="support@redefine.media", reply_to="reader@x.io",
                    to_addr="support@redefine.media", subject="Обращение в поддержку",
                    body="Оплатил через Tribute, доступа нет", date="2026-11-20")
    defaults.update(overrides)
    return IncomingEmail(**defaults)


def _handler(fake_llm, monkeypatch, *, write=None):
    monkeypatch.setattr("backend.commands.draft_support.RepoGateway", MagicMock())
    db = MagicMock()
    db.save_message.return_value = "msg-1"
    db.find_inbound_email.return_value = None
    db.get_thread_history.return_value = []
    agent = _agent(fake_llm, write=write, db=db)
    agent.lookup = MagicMock()
    agent.lookup.find.return_value = {"redefine_users": [{"id": "u-1"}]}
    return TechSupportHandler(llm=fake_llm, agent=agent, db=db), agent


def test_draft_looks_up_identified_reader_and_carries_agent_result(fake_llm, monkeypatch):
    handler, agent = _handler(fake_llm, monkeypatch, write={"republic": FakeGateway()})
    fake_llm.enqueue({"automated": False, "emails": ["other@x.io", "reader@x.io"], "telegram": "@reader"})
    fake_llm.enqueue_tool_response(None, [
        {"name": "propose_write", "args": {"db": "republic", "sql": LINK_SQL, "reason": "нет связки"}}])
    fake_llm.enqueue_tool_response(None, [_submit(reply="Починил.", findings="не было связки")])

    draft = handler.draft_reply(_email())

    assert [c.args for c in agent.lookup.find.call_args_list] == [("other@x.io", "@reader"), ("reader@x.io", "@reader")]
    assert "Reply-To: reader@x.io" in draft.request and '"id": "u-1"' in draft.request
    assert (draft.draft_reply, draft.findings, draft.can_answer) == ("Починил.", "не было связки", True)
    assert [a.sql for a in draft.pending_actions()] == [LINK_SQL]


def test_retried_letter_is_not_stored_in_the_thread_twice(fake_llm, monkeypatch):
    handler, _ = _handler(fake_llm, monkeypatch)
    handler._db.find_inbound_email.return_value = "msg-first-attempt"
    fake_llm.enqueue({"automated": False, "emails": [], "telegram": ""})
    fake_llm.enqueue_tool_response(None, [_submit()])

    draft = handler.draft_reply(_email())

    handler._db.find_inbound_email.assert_called_once_with("e1")
    assert draft._inbound_msg_id == "msg-first-attempt"
    assert not [c for c in handler._db.save_message.call_args_list if c.kwargs.get("type") == "user"]


def test_identify_falls_back_to_reply_to_address(fake_llm, monkeypatch):
    handler, agent = _handler(fake_llm, monkeypatch)
    fake_llm.enqueue({"automated": False, "emails": [], "telegram": ""})
    fake_llm.enqueue_tool_response(None, [_submit()])

    handler.draft_reply(_email())

    agent.lookup.find.assert_called_once_with("reader@x.io", "")


def test_automated_letter_gets_no_draft_and_no_agent_run(fake_llm, monkeypatch):
    handler, agent = _handler(fake_llm, monkeypatch)
    fake_llm.enqueue({"automated": True, "emails": [], "telegram": ""})
    fake_llm.enqueue_tool_response(None, [_submit()])

    assert handler.draft_reply(_email()) is None
    agent.lookup.find.assert_not_called()
    assert len(fake_llm._tool_responses) == 1


def test_revise_gives_agent_previous_draft_and_all_instructions(fake_llm, monkeypatch):
    handler, agent = _handler(fake_llm, monkeypatch, write={"republic": FakeGateway()})
    done = SupportAction(db="republic", sql=LINK_SQL, reason="r", rows=1, result="выполнено, строк: 1")
    stale = SupportAction(db="republic", sql="UPDATE users SET ban = false WHERE id = 7", reason="r", rows=1)
    draft = SupportDraft(email=_email(), can_answer=True, draft_reply="Старый ответ", findings="старые находки",
                         request="## Письмо\nтекст", instructions=["короче"], actions=[done, stale])
    agent.run = MagicMock(wraps=agent.run)
    fake_llm.enqueue_tool_response(None, [_submit(reply="Новый ответ", findings="новые находки")])

    handler.revise(draft, "добавь извинение")

    request = agent.run.call_args.args[0]
    assert request.startswith("## Письмо\nтекст")
    assert "Старый ответ" in request and "старые находки" in request
    assert "1. короче" in request and "2. добавь извинение" in request
    assert LINK_SQL in request and "выполнено, строк: 1" in request
    assert draft.draft_reply == "Новый ответ"
    assert draft.actions == [done]  # executed stays, unconfirmed proposal is dropped
    assert draft.instructions == ["короче", "добавь извинение"]


def test_execute_actions_runs_only_pending_ones(fake_llm, monkeypatch):
    republic = FakeGateway()
    handler, _ = _handler(fake_llm, monkeypatch, write={"republic": republic})
    done = SupportAction(db="republic", sql=LINK_SQL, reason="r", rows=1, result="выполнено, строк: 1")
    pending = SupportAction(db="republic", sql="UPDATE users SET ban = false WHERE id = 7", reason="r", rows=1)
    draft = SupportDraft(email=_email(), can_answer=True, draft_reply="ok", actions=[done, pending])

    handler.execute_actions(draft)

    assert republic.writes[0]["statements"] == [pending.sql]
    assert draft.pending_actions() == []
