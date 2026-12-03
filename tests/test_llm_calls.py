"""Claude calls: what is cached, what is counted, how stops and failures reach the user and the admin."""

import json
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from conftest import FakeDb, FakeLLM, FakeRetriever, make_tool

from backend.brain import Brain, context
from backend.brain.authorizer import AuthContext
from backend.brain.react import ReactLoop, conversation_handler
from backend.brain.router import Router
from backend.brain.tool import TOOLS, ToolContext
from backend.commands.llm_spend import LlmSpendMonitor
from backend.infrastructure import llm_journal
from backend.infrastructure.gateways.claude_gateway import (
    ClaudeGateway,
    LlmRefusal,
    LlmTruncated,
    LlmUnavailable,
)

MOSCOW = timezone(timedelta(hours=3))


def _response(text="ответ", stop_reason="end_turn", tool_uses=(), **usage):
    content = [SimpleNamespace(type="text", text=text)] if text else []
    content += [SimpleNamespace(type="tool_use", id=f"t{i}", name=name, input=args)
                for i, (name, args) in enumerate(tool_uses)]
    tokens = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0, **usage}
    return SimpleNamespace(content=content, stop_reason=stop_reason, model="claude-test",
                           usage=SimpleNamespace(**tokens))


def _api_error(status, message="boom"):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.APIStatusError(message, response=httpx2.Response(status, request=request), body=None)


class FakeClient:
    """Stands in for anthropic.Anthropic: records every request, answers from a queue."""

    def __init__(self, *answers):
        self.requests: list[dict] = []
        self._answers = list(answers)
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request):
        self.requests.append(request)
        answer = self._answers.pop(0) if self._answers else _response()
        if isinstance(answer, Exception):
            raise answer
        return answer


def _gateway(*answers):
    gateway = ClaudeGateway()
    gateway._client = FakeClient(*answers)
    return gateway


@pytest.fixture
def journal(monkeypatch):
    db = FakeDb()
    monkeypatch.setattr(llm_journal, "_db", db)
    return db


def _auth(tools):
    ctx = ToolContext(env={"name": "test", "system_context": "Чат редакции."}, user={"id": "u1", "role": "admin"})
    return AuthContext(ctx=ctx, tools=tools, env_name="test", role="admin")


def _ask_at(monkeypatch, gateway, moment, text):
    """One conversation turn, as if it happened at `moment`."""
    monkeypatch.setattr(context, "now_line", lambda: f"Текущая дата и время: {moment:%Y-%m-%d %H:%M}")
    handle = conversation_handler(llm=gateway, db=FakeDb(), retriever=FakeRetriever())
    handle(text, _auth([make_tool("search", conversational=True), make_tool("goals", conversational=True)]),
           commands="/health — проверка")
    return gateway._client.requests[-1]


# ── Prompt caching: the prefix does not change from turn to turn ─────


def test_tools_and_cached_system_block_are_byte_identical_for_turns_at_different_times(monkeypatch):
    gateway = _gateway()
    first = _ask_at(monkeypatch, gateway, datetime(2026, 12, 3, 9, 15), "сколько статей вышло вчера?")
    second = _ask_at(monkeypatch, gateway, datetime(2026, 12, 4, 18, 40), "а подписчиков сколько?")

    def prefix(request):
        """Everything up to and including the system breakpoint, as the API sees it."""
        return json.dumps([request["tools"], request["system"][0]], ensure_ascii=False).encode()

    assert prefix(first) == prefix(second)
    assert first["system"][1] != second["system"][1]


def test_system_and_tools_carry_cache_breakpoints(monkeypatch):
    request = _ask_at(monkeypatch, _gateway(), datetime(2026, 12, 3, 9, 15), "привет")

    stable, turn = request["system"]
    assert stable["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in turn  # what changes per turn sits after the breakpoint
    assert request["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in request["tools"][0]
    assert request["cache_control"] == {"type": "ephemeral"}  # the dialogue, between the steps of a turn


def test_time_and_knowledge_stay_in_system_but_out_of_the_cached_block(monkeypatch):
    """The user's message carries only the user's words: nothing in it can pose as the system's context."""
    request = _ask_at(monkeypatch, _gateway(), datetime(2026, 12, 3, 9, 15), "привет")

    system, turn_context = (block["text"] for block in request["system"])
    assert "2026-12-03 09:15" in turn_context
    assert "2026-12-03" not in system
    assert request["messages"] == [{"role": "user", "content": "привет"}]
    assert "Перед прошлыми сообщениями собеседника стоит метка" in system  # the history marker rule stays
    assert "Чат редакции." in system


def test_context_stays_put_between_the_steps_of_one_turn(monkeypatch):
    """The second step resends the first request's messages unchanged, so they are read from the cache."""
    gateway = _gateway(_response(text="", stop_reason="tool_use", tool_uses=[("search", {"input": "x"})]))
    _ask_at(monkeypatch, gateway, datetime(2026, 12, 3, 9, 15), "найди")
    first, second = gateway._client.requests

    assert second["messages"][:len(first["messages"])] == first["messages"]
    assert second["system"] == first["system"]


# ── Usage goes to run_logs ───────────────────────────────────────────


def test_every_call_leaves_its_tokens_and_model_in_run_logs(journal):
    gateway = _gateway(_response(text='{"ok": true}', input_tokens=120, output_tokens=30,
                                 cache_read_input_tokens=900, cache_creation_input_tokens=40))

    gateway.call("prompt")

    [row] = journal.run_logs
    assert row["type"] == "llm_usage"
    assert row["content"] == {
        "call": "json", "model": "claude-test", "stop_reason": "end_turn",
        "input_tokens": 120, "output_tokens": 30,
        "cache_read_input_tokens": 900, "cache_creation_input_tokens": 40,
    }


def test_calls_of_a_conversation_are_logged_under_its_run(journal, monkeypatch):
    gateway = _gateway(_response(text="", stop_reason="tool_use", tool_uses=[("search", {"input": "x"})]))
    db = FakeDb()
    handle = conversation_handler(llm=gateway, db=db, retriever=FakeRetriever())

    result = handle("найди", _auth([make_tool("search", conversational=True)]))

    usage = [r for r in db.run_logs if r["type"] == "llm_usage"]
    assert len(usage) == 2
    assert {r["run_id"] for r in usage} == {result["run_id"]}
    assert journal.run_logs == []  # nothing stray outside the run


def test_missing_cache_counters_count_as_zero(journal):
    response = _response(text="{}")
    response.usage = SimpleNamespace(input_tokens=7, output_tokens=1, cache_read_input_tokens=None)

    _gateway(response).call("prompt")

    assert journal.run_logs[0]["content"]["cache_read_input_tokens"] == 0
    assert journal.run_logs[0]["content"]["cache_creation_input_tokens"] == 0


# ── stop_reason ──────────────────────────────────────────────────────


def test_refusal_is_an_error_with_a_message_for_the_user():
    with pytest.raises(LlmRefusal) as error:
        _gateway(_response(text="", stop_reason="refusal")).call("prompt")

    assert "отказалась" in error.value.user_message


def test_truncated_json_is_an_error_not_a_half_parsed_answer():
    with pytest.raises(LlmTruncated):
        _gateway(_response(text='{"reply": "нача', stop_reason="max_tokens")).call("prompt")


def test_truncated_chat_answer_is_marked_and_its_half_made_tool_call_is_not_run():
    gateway = _gateway(_response(text="Начало ответа", stop_reason="max_tokens",
                                 tool_uses=[("search", {"inp": "обрыв"})]))

    text, tool_calls, _ = gateway.call_with_tools("system", [{"role": "user", "content": "вопрос"}], [])

    assert text.startswith("Начало ответа")
    assert "обрезан" in text
    assert tool_calls == []


# ── 402 / 429 / 5xx ──────────────────────────────────────────────────


@pytest.mark.parametrize(("status", "kind"), [(402, "billing"), (429, "rate_limit"), (529, "unavailable")])
def test_service_failure_tells_the_user_and_the_admin(journal, status, kind):
    with pytest.raises(LlmUnavailable) as error:
        _gateway(_api_error(status)).call("prompt")

    assert error.value.kind == kind
    assert "ИИ-сервис" in error.value.user_message
    [notification] = journal.notifications
    assert notification["type"] == f"llm_{kind}"
    assert "boom" in notification["payload"]["text"]


def test_exhausted_balance_reported_as_a_bad_request_is_still_billing(journal):
    with pytest.raises(LlmUnavailable) as error:
        _gateway(_api_error(400, "Your credit balance is too low")).call("prompt")

    assert error.value.kind == "billing"


def test_repeated_failure_does_not_spam_the_admin(journal):
    gateway = _gateway(_api_error(429), _api_error(429), _api_error(402))
    for _ in range(3):
        with pytest.raises(LlmUnavailable):
            gateway.call("prompt")

    assert [n["type"] for n in journal.notifications] == ["llm_rate_limit", "llm_billing"]


def test_failure_older_than_the_interval_is_reported_again(journal):
    journal.create_notification("llm_rate_limit", {"text": "давно"})
    journal.notifications[0]["created_at"] = datetime.now(UTC) - timedelta(hours=5)

    with pytest.raises(LlmUnavailable):
        _gateway(_api_error(429)).call("prompt")

    assert len(journal.notifications) == 2


def test_a_bad_request_is_not_dressed_up_as_an_outage(journal):
    with pytest.raises(anthropic.APIStatusError):
        _gateway(_api_error(400, "messages: roles must alternate")).call("prompt")

    assert journal.notifications == []


class _Authorizer:
    def authorize(self, _env, _user):
        return _auth([])


def test_brain_answers_with_the_explanation_marked_as_an_error():
    """`error` is what keeps the explanation out of the chat history: the bot shows it and does not save it."""
    class DownRouter:
        def route(self, *_args, **_kwargs):
            raise LlmUnavailable("billing", "402")

    result = Brain(_Authorizer(), DownRouter()).process("привет", "env", "user")

    assert "закончился баланс" in result["reply"]
    assert result["error"] is True


def test_a_real_answer_is_not_marked_as_an_error(fake_llm, fake_db):
    fake_llm.enqueue({"command": "conversation"})
    brain = Brain(_Authorizer(), Router(fake_llm),
                  conversation_fn=conversation_handler(fake_llm, fake_db, FakeRetriever()))

    assert "error" not in brain.process("привет", "env", "user")


def test_slash_command_gets_the_same_explanation(monkeypatch):
    def down(_args, _ctx):
        raise LlmUnavailable("rate_limit", "429")

    monkeypatch.setitem(TOOLS, "support", make_tool("support", fn=down))

    result = Brain(_Authorizer(), router=None).process_command("support", "вопрос", "env", "user")

    assert "перегружен" in result["reply"]
    assert result["error"] is True


# ── The journal never gets in the way ────────────────────────────────


class _BrokenDb:
    def log_run_step(self, *_args):
        raise RuntimeError("db is down")

    def notify_once(self, *_args):
        raise RuntimeError("db is down")


def test_answer_survives_a_journal_that_cannot_be_written(monkeypatch):
    monkeypatch.setattr(llm_journal, "_db", _BrokenDb())

    assert _gateway(_response(text='{"a": 1}')).call("prompt") == {"a": 1}


def test_answer_survives_a_failing_run_log(monkeypatch):
    def broken_log(_type, _content):
        raise RuntimeError("db is down")

    with llm_journal.attributed_to(broken_log):
        assert _gateway(_response(text='{"a": 1}')).call("prompt") == {"a": 1}


def test_outage_message_survives_a_failed_admin_alert(monkeypatch):
    monkeypatch.setattr(llm_journal, "_db", _BrokenDb())

    with pytest.raises(LlmUnavailable) as error:
        _gateway(_api_error(429)).call("prompt")

    assert "перегружен" in error.value.user_message


# ── Last ReAct step: no tools instead of a pseudo-system note ────────


def test_last_step_forbids_tools_through_tool_choice():
    again = _response(text="", stop_reason="tool_use", tool_uses=[("search", {"input": "x"})])
    gateway = _gateway(again, again, _response(text="итог"))
    loop = ReactLoop(gateway, "system", [make_tool("search", conversational=True)],
                     ToolContext(env={}, user={}), max_steps=3, max_failures=99)

    text, exhausted = loop.run("вопрос")

    first, second, last = gateway._client.requests
    assert (text, exhausted) == ("итог", False)
    assert "tool_choice" not in first
    assert "tool_choice" not in second
    assert last["tool_choice"] == {"type": "none"}
    assert "[SYSTEM" not in json.dumps(last["messages"], ensure_ascii=False, default=str)


# ── Structured outputs and effort ────────────────────────────────────


def test_schema_and_effort_go_to_output_config():
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    gateway = _gateway(_response(text='{"a": 1}'))

    assert gateway.call("prompt", schema=schema, effort="low") == {"a": 1}
    assert gateway._client.requests[0]["output_config"] == {
        "effort": "low", "format": {"type": "json_schema", "schema": schema},
    }


def test_plain_call_sends_no_output_config():
    gateway = _gateway(_response(text='{"a": 1}'))

    gateway.call("prompt")

    assert "output_config" not in gateway._client.requests[0]


def _bad_request(message):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.BadRequestError(message, response=httpx2.Response(400, request=request), body=None)


def test_rejected_schema_falls_back_to_plain_json():
    gateway = _gateway(_bad_request("output_config.format: unsupported"), _response(text='```json\n{"a": 1}\n```'))

    assert gateway.call("prompt", schema={"type": "object"}) == {"a": 1}
    assert "output_config" not in gateway._client.requests[1]


def test_a_bad_request_about_something_else_is_not_retried_without_the_schema():
    gateway = _gateway(_bad_request("prompt is too long: 1200000 tokens"))

    with pytest.raises(anthropic.BadRequestError):
        gateway.call("prompt", schema={"type": "object"})

    assert len(gateway._client.requests) == 1


def test_router_constrains_the_answer_to_offered_commands_and_declared_arguments():
    health = make_tool("health")
    health.parameters = {"type": "object", "properties": {}}
    contractors = make_tool("contractors")
    contractors.parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["lookup", "set_rate"]},
        "name": {"type": "string", "description": "Имя"},
        "eur": {"type": "integer"},
    }, "required": ["action"]}
    hidden = make_tool("invoice", nl_routable=False)
    llm = FakeLLM()
    llm.enqueue({"command": "conversation"})

    Router(llm).route("привет", [health, contractors, make_tool("search"), hidden])

    [options] = llm.call_options
    schema = options["schema"]
    assert options["effort"] == "low"
    assert schema["properties"]["command"]["enum"] == ["health", "contractors", "search", "conversation"]
    assert schema["properties"]["args"] == {
        "type": "object", "additionalProperties": False,
        "properties": {"action": {"type": "string"}, "name": {"type": "string"}, "eur": {"type": "integer"}},
    }
    assert schema["required"] == ["command"]


# ── Spend: weekly summary and threshold alert ────────────────────────


def _usage(model, calls=10, **tokens):
    return {"model": model, "calls": calls, "input_tokens": 0, "output_tokens": 0,
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, **tokens}


MONDAY_NOON = datetime(2026, 12, 7, 12, 0, tzinfo=MOSCOW)
TUESDAY_NOON = datetime(2026, 12, 8, 12, 0, tzinfo=MOSCOW)


def test_cost_counts_cached_input_cheaper_and_cache_writes_dearer():
    row = _usage("claude-opus-5-5", input_tokens=1_000_000, output_tokens=1_000_000,
                 cache_read_input_tokens=1_000_000, cache_creation_input_tokens=1_000_000)

    assert llm_journal.cost_usd(row) == pytest.approx(4 + 20 + 0.2 + 5)
    assert llm_journal.cost_usd(_usage("some-other-model", input_tokens=5)) is None


@pytest.mark.parametrize(("model", "per_million"), [
    ("claude-opus-5-5", 0.20), ("claude-sonnet-5-5", 0.10), ("claude-fable-5-2", 0.20),
    ("claude-fable-5-1", 0.25), ("claude-haiku-5-5", 0.01), ("claude-opus-4-8", 0.50),
])
def test_cache_reads_are_priced_by_model(model, per_million):
    assert llm_journal.cost_usd(_usage(model, cache_read_input_tokens=1_000_000)) == pytest.approx(per_million)


def test_weekly_summary_goes_out_on_monday_once(fake_db):
    fake_db.llm_usage = [
        _usage("claude-opus-5-5", calls=40, input_tokens=2_000_000, output_tokens=100_000),
        _usage("claude-haiku-5-5", calls=300, input_tokens=500_000, output_tokens=20_000),
    ]
    monitor = LlmSpendMonitor(fake_db)

    monitor.run(MONDAY_NOON)
    monitor.run(MONDAY_NOON + timedelta(minutes=5))

    [summary] = [n for n in fake_db.notifications if n["type"] == "llm_usage_weekly"]
    text = summary["payload"]["text"]
    assert "≈ $10.06" in text
    assert "claude-opus-5-5: 40 вызовов" in text
    assert "claude-haiku-5-5: 300 вызовов" in text


def test_no_summary_on_other_days_or_before_the_morning(fake_db):
    monitor = LlmSpendMonitor(fake_db)

    monitor.run(TUESDAY_NOON)
    monitor.run(MONDAY_NOON.replace(hour=8))

    assert fake_db.notifications == []


def test_spend_over_the_threshold_alerts_once_a_day(fake_db):
    fake_db.llm_usage = [_usage("claude-opus-5-5", output_tokens=3_000_000)]  # $60 against the default $50
    monitor = LlmSpendMonitor(fake_db)

    assert monitor.run(TUESDAY_NOON)["alert"] is True
    assert monitor.run(TUESDAY_NOON)["alert"] is False

    [alert] = fake_db.notifications
    assert alert["type"] == "llm_spend_alert"
    assert "$60.00" in alert["payload"]["text"]


def test_spend_under_the_threshold_is_quiet(fake_db):
    fake_db.llm_usage = [_usage("claude-opus-5-5", output_tokens=1_000_000)]

    assert LlmSpendMonitor(fake_db).run(TUESDAY_NOON)["alert"] is False
    assert fake_db.notifications == []
