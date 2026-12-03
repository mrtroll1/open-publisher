"""SQL tools: the model's own query goes to the database, errors and schema come back as data."""

import datetime
import decimal
from pathlib import Path

import pytest

from backend.brain.context import build_turn_context
from backend.brain.prompt_loader import load_template
from backend.brain.react import ReactLoop
from backend.brain.tool import ToolContext
from backend.brain.tools import make_query_db_tools
from backend.brain.tools.query_db import MAX_CELL, MAX_CHARS, MAX_FAILURES, MAX_ROWS
from backend.infrastructure.gateways.query_gateway import (
    LocalQueryGateway,
    QueryGateway,
    describe_schema,
    select_limited,
)

MIGRATION = (
    Path(__file__).parent.parent
    / "src/backend/infrastructure/repositories/postgres/migrations/019_describe_schema_and_redefine_pitfalls.sql"
).read_text()

DBS = ("republic_db", "redefine_db", "agent_db")
ADMIN = ToolContext(env={"name": "dm"}, user={"role": "admin"})

COLUMN_ROWS = [
    {"table_name": "posts", "column_name": "id", "type": "integer", "nullable": False},
    {"table_name": "posts", "column_name": "title", "type": "character varying", "nullable": True},
    {"table_name": "tags", "column_name": "id", "type": "integer", "nullable": False},
]


class FakeGateway:
    """Stands in for a read-only connection: remembers queries, returns canned rows or raises."""

    def __init__(self, rows=(), error=None):
        self.rows, self.error, self.calls = list(rows), error, []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if self.error:
            raise self.error
        return self.rows


def _tools(fake_db, gateways=None):
    for name in DBS:
        fake_db.grant(name, "*", ["admin"])
    gateways = gateways or {name: FakeGateway() for name in DBS}
    return {t.name: t for t in make_query_db_tools(gateways, fake_db)}, gateways


def _sql(tool, sql):
    return tool.execute({"sql": sql, "purpose": "тест"}, ADMIN)


# ── The query itself ─────────────────────────────────────────────────


@pytest.mark.parametrize("name", DBS)
def test_sql_tool_takes_the_query_and_a_purpose(fake_db, name):
    tool = _tools(fake_db)[0][name]

    assert set(tool.parameters["properties"]) == {"sql", "purpose"}
    assert tool.parameters["required"] == ["sql", "purpose"]
    assert tool.conversational and not tool.nl_routable
    assert "describe_schema" in tool.description and "truncated" in tool.description


def test_rows_come_back_as_json_values(fake_db):
    gateway = FakeGateway([{"day": datetime.date(2026, 11, 1), "sum": decimal.Decimal("1200.50"), "n": 3}])
    tools, _ = _tools(fake_db, {"redefine_db": gateway})

    result = _sql(tools["redefine_db"], "select 1")

    assert result == {"rows": [{"day": "2026-11-01", "sum": "1200.50", "n": 3}], "row_count": 1,
                      "truncated": False, "cells_truncated": False}


def test_query_reaches_the_database_unchanged_inside_a_row_cap(fake_db):
    sql = "SELECT type, count(*) FROM subscription GROUP BY type ORDER BY 2 DESC LIMIT 5;"
    gateway = FakeGateway()
    tools, _ = _tools(fake_db, {"redefine_db": gateway})

    _sql(tools["redefine_db"], sql)

    sent, params = gateway.calls[0]
    assert sent == f"SELECT * FROM (\n{sql[:-1]}\n) AS limited LIMIT {MAX_ROWS + 1}"
    assert params == ()  # a literal % in the model's LIKE is never taken for a placeholder


def test_long_result_is_cut_and_flagged(fake_db):
    gateway = FakeGateway([{"id": i} for i in range(MAX_ROWS + 1)])
    tools, _ = _tools(fake_db, {"republic_db": gateway})

    result = _sql(tools["republic_db"], "select id from posts")

    assert result["row_count"] == MAX_ROWS == len(result["rows"])
    assert result["truncated"] is True


def test_exactly_the_cap_is_not_truncated():
    rows, truncated = select_limited(FakeGateway([{"id": i} for i in range(3)]), "select id from posts", 3)

    assert len(rows) == 3 and truncated is False


def test_long_values_are_cut_and_say_how_long_they_were(fake_db):
    rows = [{"id": 1, "content_source": "я" * 3000, "roles": {"list": ["x" * 600]}}, {"id": 2, "content_source": "коротко", "roles": {}}]
    tools, _ = _tools(fake_db, {"republic_db": FakeGateway(rows)})

    result = _sql(tools["republic_db"], "select id, content_source, roles from posts")

    first, second = result["rows"]
    assert first["content_source"] == "я" * MAX_CELL + "… [обрезано, всего 3000 символов]"
    assert first["roles"].startswith('{"list": ["xxx') and "обрезано" in first["roles"]
    assert second == rows[1]
    assert result["cells_truncated"] is True and result["truncated"] is False


def test_one_row_keeps_a_whole_article(fake_db):
    tools, _ = _tools(fake_db, {"republic_db": FakeGateway([{"content_source": "я" * 15_000}])})

    result = _sql(tools["republic_db"], "select content_source from posts where id = 113878")

    assert result["rows"] == [{"content_source": "я" * 15_000}]
    assert result["cells_truncated"] is False


def test_one_row_is_still_bounded(fake_db):
    tools, _ = _tools(fake_db, {"republic_db": FakeGateway([{"a": "я" * 50_000, "b": "ю" * 50_000}])})

    result = _sql(tools["republic_db"], "select a, b from posts where id = 1")

    assert len(result["rows"][0]["a"]) < MAX_CHARS // 2 + 100
    assert result["cells_truncated"] is True


def test_answer_too_long_loses_rows_from_the_end_and_says_so(fake_db):
    gateway = FakeGateway([{"id": i, "title": "я" * 400} for i in range(MAX_ROWS)])
    tools, _ = _tools(fake_db, {"republic_db": gateway})

    result = _sql(tools["republic_db"], "select id, title from posts limit 100")

    assert 0 < result["row_count"] < MAX_ROWS
    assert [row["id"] for row in result["rows"]] == list(range(result["row_count"]))
    assert len(str(result["rows"])) <= MAX_CHARS + 1000
    assert result["truncated"] is True and result["cells_truncated"] is False


def test_postgres_error_is_returned_as_error(fake_db):
    error = Exception('function jsonb_array_elements(json) does not exist\nLINE 2: ...')
    tools, _ = _tools(fake_db, {"redefine_db": FakeGateway(error=error)})

    result = _sql(tools["redefine_db"], "select 1 from read_stats, jsonb_array_elements(article_authors)")

    assert result == {"error": str(error)}


@pytest.mark.parametrize("sql", [
    "DELETE FROM posts",
    "UPDATE posts SET title = ''",
    "drop table posts",
    "EXPLAIN ANALYZE DELETE FROM posts",
])
def test_only_select_reaches_the_database(fake_db, sql):
    gateway = FakeGateway()
    tools, _ = _tools(fake_db, {"republic_db": gateway})

    result = _sql(tools["republic_db"], sql)

    assert result == {"error": "Only SELECT queries are allowed"}
    assert gateway.calls == []


SECOND_STATEMENTS = [
    "SELECT 1) x; UPDATE users SET role = 'admin'; SELECT * FROM (SELECT 1",  # closes the subquery bracket
    "SELECT 1; DELETE FROM posts",
    "SELECT 1; DELETE FROM posts;",
    "WITH t AS (SELECT 1) SELECT * FROM t; DROP TABLE posts",
    "SELECT 1 ;\n;  SELECT pg_terminate_backend(1)",
    "SELECT ';'",  # a literal is refused too: the check does not parse SQL
]


@pytest.mark.parametrize("sql", SECOND_STATEMENTS)
def test_second_statement_never_reaches_the_database(fake_db, sql):
    gateway = FakeGateway()
    tools, _ = _tools(fake_db, {"agent_db": gateway})

    result = _sql(tools["agent_db"], sql)

    assert "Only one statement" in result["error"]
    assert gateway.calls == []


def _real_gateways():
    return [
        LocalQueryGateway("postgresql://unused"),
        QueryGateway("host", "user", "key", db_host="h", db_port=5432, db_name="d", db_user="u", db_pass="p"),
    ]


@pytest.mark.parametrize("gateway", _real_gateways(), ids=["local", "ssh"])
@pytest.mark.parametrize("sql", SECOND_STATEMENTS)
def test_gateways_refuse_a_second_statement_before_connecting(gateway, sql):
    with pytest.raises(ValueError, match="Only one statement"):
        gateway.execute(sql)  # would fail on connect otherwise: there is no such database


@pytest.mark.parametrize("gateway", _real_gateways(), ids=["local", "ssh"])
def test_gateways_still_refuse_anything_but_select(gateway):
    with pytest.raises(ValueError, match="Only SELECT"):
        gateway.execute("DELETE FROM posts")


@pytest.mark.parametrize("sql", ["select 1;", "select 1 ;\n", "select 1;;"])
def test_trailing_semicolon_is_fine(sql):
    gateway = FakeGateway()

    select_limited(gateway, sql, 5)

    assert gateway.calls[0][0] == "SELECT * FROM (\nselect 1\n) AS limited LIMIT 6"


def test_row_without_columns_and_missing_sql_do_not_crash(fake_db):
    tools, _ = _tools(fake_db, {"republic_db": FakeGateway([{}])})

    assert _sql(tools["republic_db"], "select from posts limit 1")["rows"] == [{}]
    assert "sql" in tools["republic_db"].execute({"purpose": "тест"}, ADMIN)["error"]


def test_model_sees_the_error_and_retries_with_a_fixed_query(fake_db, fake_llm):
    class OneBadColumn(FakeGateway):
        def execute(self, sql, params=()):
            if "titel" in sql:
                raise Exception('column "titel" does not exist')
            return [{"title": "Заголовок"}]

    tools, _ = _tools(fake_db, {"republic_db": OneBadColumn()})
    seen = []
    continue_loop = fake_llm.continue_with_tool_results
    fake_llm.continue_with_tool_results = lambda history, results, *a, **kw: (
        seen.append(results) or continue_loop(history, results, *a, **kw))
    for sql in ("select titel from posts", "select title from posts"):
        fake_llm.enqueue_tool_response(None, [{"name": "republic_db", "args": {"sql": sql, "purpose": "заголовок"}}])
    fake_llm.enqueue_tool_response("Заголовок", None)

    text, exhausted = ReactLoop(fake_llm, "", [tools["republic_db"]], ADMIN).run("какой заголовок?")

    assert (text, exhausted) == ("Заголовок", False)
    assert seen[0][0]["result"] == {"error": 'column "titel" does not exist'}
    assert seen[1][0]["result"]["rows"] == [{"title": "Заголовок"}]


def _failing_loop(fake_db, fake_llm, tool_name, errors):
    tools, _ = _tools(fake_db, {name: FakeGateway(error=Exception("column does not exist")) for name in DBS})
    args = {"sql": "select x", "purpose": "тест"} if tool_name != "describe_schema" else {"db": "republic_db"}
    for _ in range(errors):
        fake_llm.enqueue_tool_response(None, [{"name": tool_name, "args": args}])
    fake_llm.enqueue_tool_response("ответ", None)
    return ReactLoop(fake_llm, "", list(tools.values()), ADMIN).run("вопрос")


def test_sql_tool_may_fail_three_times_and_still_answer(fake_db, fake_llm):
    assert _failing_loop(fake_db, fake_llm, "redefine_db", MAX_FAILURES - 1) == ("ответ", False)


def test_loop_gives_up_on_the_fourth_sql_error(fake_db, fake_llm):
    text, exhausted = _failing_loop(fake_db, fake_llm, "redefine_db", MAX_FAILURES)

    assert exhausted is True and text is None


def test_other_tools_keep_the_loop_limit_of_two(fake_db, fake_llm):
    text, exhausted = _failing_loop(fake_db, fake_llm, "describe_schema", 2)

    assert exhausted is True and text is None


# ── Schema introspection ─────────────────────────────────────────────


def test_describe_schema_groups_columns_by_table():
    gateway = FakeGateway(COLUMN_ROWS)

    schema = describe_schema(gateway)

    assert schema == {
        "posts": [
            {"column": "id", "type": "integer", "nullable": False},
            {"column": "title", "type": "character varying", "nullable": True},
        ],
        "tags": [{"column": "id", "type": "integer", "nullable": False}],
    }
    sql, params = gateway.calls[0]
    assert "information_schema.columns" in sql and "table_name = %s" not in sql
    assert params == ()


def test_describe_schema_of_one_table_passes_the_name_as_a_parameter():
    gateway = FakeGateway(COLUMN_ROWS[:2])

    schema = describe_schema(gateway, "posts")

    sql, params = gateway.calls[0]
    assert list(schema) == ["posts"]
    assert "table_name = %s" in sql and params == ("posts",)


def test_tool_lists_tables_and_describes_a_table(fake_db):
    tools, _ = _tools(fake_db, {"republic_db": FakeGateway(COLUMN_ROWS)})
    tool = tools["describe_schema"]

    assert tool.parameters["properties"]["db"]["enum"] == ["republic_db"]
    assert tool.execute({"db": "republic_db"}, ADMIN) == {"db": "republic_db", "tables": ["posts", "tags"]}

    tools, _ = _tools(fake_db, {"republic_db": FakeGateway(COLUMN_ROWS[:2])})
    described = tools["describe_schema"].execute({"db": "republic_db", "table": "posts"}, ADMIN)
    assert described["columns"][1] == {"column": "title", "type": "character varying", "nullable": True}


def test_tool_says_when_there_is_no_such_table(fake_db):
    tools, _ = _tools(fake_db, {"republic_db": FakeGateway([])})

    result = tools["describe_schema"].execute({"db": "republic_db", "table": "post_tags"}, ADMIN)

    assert "нет таблицы post_tags" in result["error"]


def test_schema_is_shown_only_for_databases_the_caller_may_query(fake_db):
    tools, gateways = _tools(fake_db)
    fake_db.grant("republic_db", "*", ["*"])
    editor = ToolContext(env={"name": "dm"}, user={"role": "editor"})

    assert "tables" in tools["describe_schema"].execute({"db": "republic_db"}, editor)
    assert tools["describe_schema"].execute({"db": "redefine_db"}, editor) == {"error": "База redefine_db недоступна"}
    assert gateways["redefine_db"].calls == []
    assert tools["describe_schema"].execute({"db": "nope_db"}, ADMIN) == {"error": "База nope_db недоступна"}


# ── Knowledge, permissions, time ─────────────────────────────────────


def test_redefine_pitfalls_are_in_the_tool_and_in_knowledge(fake_db):
    description = _tools(fake_db)[0]["redefine_db"].description
    for text in (description, MIGRATION):
        for pitfall in ('"user"', "article_id", "json_array_elements", "republic_db", "Europe/Moscow"):
            assert pitfall in text, pitfall
    assert "'meta', 'redefine_db'" in MIGRATION


def test_migration_shows_describe_schema_to_those_who_see_a_sql_tool():
    assert "SELECT 'describe_schema', environment, array_agg(DISTINCT role)" in MIGRATION
    assert "WHERE tool_name IN ('republic_db', 'redefine_db', 'agent_db')" in MIGRATION


def test_system_prompt_time_is_moscow():
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3)))

    first_line = build_turn_context("", "").split("\n")[0]  # the clock lives in the per-turn system block

    assert first_line.endswith("(Europe/Moscow)")
    assert now.strftime("%Y-%m-%d %H:") in first_line or now.minute == 0
    assert load_template("chat/classify-command.md").split("\n")[0].endswith("(Europe/Moscow)")
