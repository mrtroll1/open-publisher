"""SQL tools: the model's own query goes to the database, errors and schema come back as data."""

import datetime
import decimal
from pathlib import Path

import pytest

from backend.brain.context import build_system_prompt
from backend.brain.react import ReactLoop
from backend.brain.tool import ToolContext
from backend.brain.tools import make_query_db_tools
from backend.brain.tools.query_db import MAX_ROWS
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

    assert result == {"rows": [{"day": "2026-11-01", "sum": "1200.50", "n": 3}], "row_count": 1, "truncated": False}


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


@pytest.mark.parametrize("gateway", [
    LocalQueryGateway("postgresql://unused"),
    QueryGateway("host", "user", "key", db_host="h", db_port=5432, db_name="d", db_user="u", db_pass="p"),
], ids=["local", "ssh"])
def test_gateways_still_refuse_anything_but_select(gateway):
    with pytest.raises(ValueError, match="Only SELECT"):
        gateway.execute("DELETE FROM posts")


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

    first_line = build_system_prompt({}, "", "", "").split("\n")[0]

    assert first_line.endswith("(Europe/Moscow)")
    assert now.strftime("%Y-%m-%d %H:") in first_line or now.minute == 0
