"""agent_db reads the bot's database as the read-only role agent_ro, or does not exist (REP-92)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from backend import wiring
from backend.infrastructure.repositories.postgres import base, readonly_role
from backend.infrastructure.repositories.postgres.readonly_role import readonly_dsn, sync_readonly_password

MIGRATIONS = Path(base.__file__).parent / "migrations"
MIGRATION = MIGRATIONS / "023_agent_db_read_only.sql"
OWNER_URL = "postgresql://agent:owner%40pass@db:5432/republic_agent"


# ── DSN ──────────────────────────────────────────────────────────────


def test_readonly_dsn_swaps_user_and_password_only():
    dsn = parse_dsn(readonly_dsn(OWNER_URL, "ro pass'word"))

    assert dsn == {"user": "agent_ro", "password": "ro pass'word", "host": "db", "port": "5432",
                   "dbname": "republic_agent"}


def test_readonly_dsn_keeps_connection_options():
    dsn = parse_dsn(readonly_dsn("host=db dbname=republic_agent user=agent password=x sslmode=require", "ro"))

    assert dsn["sslmode"] == "require"
    assert (dsn["user"], dsn["password"]) == ("agent_ro", "ro")


def test_no_password_no_dsn():
    assert readonly_dsn(OWNER_URL, "") == ""


# ── Fail closed ──────────────────────────────────────────────────────


def _sql_tools() -> dict:
    """The SQL tools the wiring builds when there are no external databases."""
    if hasattr(wiring, "_sql_tool_gateways"):  # the name after REP-120
        return wiring._sql_tool_gateways({})
    return wiring._create_query_db_map(MagicMock(), {}, MagicMock())


def test_agent_db_is_not_built_without_password():
    with patch.object(wiring, "readonly_dsn", return_value=""):
        assert not wiring._agent_db_gateway().available
        assert "agent_db" not in _sql_tools()


def test_agent_db_connects_as_readonly_role():
    with patch.object(wiring, "readonly_dsn", lambda: readonly_dsn(OWNER_URL, "ro-pass")):
        gateway = wiring._agent_db_gateway()
        tools = _sql_tools()

    assert "agent_db" in tools
    assert parse_dsn(gateway._dsn)["user"] == "agent_ro"
    assert "owner@pass" not in gateway._dsn


def test_wiring_does_not_use_the_owner_connection():
    assert not hasattr(wiring, "DATABASE_URL")


# ── Password ─────────────────────────────────────────────────────────


def _conn():
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    return conn, cur


def test_password_goes_as_a_hashed_parameter():
    conn, cur = _conn()
    with patch.object(readonly_role, "encrypt_password", return_value="SCRAM-SHA-256$hash") as encrypt:
        assert sync_readonly_password(conn, "s3cret") is True

    encrypt.assert_called_once_with("s3cret", "agent_ro", conn)
    cur.execute.assert_called_once_with("ALTER ROLE agent_ro PASSWORD %s", ("SCRAM-SHA-256$hash",))


def test_no_password_leaves_the_role_alone(caplog):
    conn, _cur = _conn()
    with caplog.at_level(logging.WARNING):
        assert sync_readonly_password(conn, "") is False

    conn.cursor.assert_not_called()
    assert "agent_db is disabled" in caplog.text


def test_failure_is_logged_without_the_password(caplog):
    conn, cur = _conn()
    cur.execute.side_effect = psycopg2.OperationalError("ALTER ROLE agent_ro PASSWORD 's3cret' failed")
    with patch.object(readonly_role, "encrypt_password", return_value="s3cret"), caplog.at_level(logging.DEBUG):
        assert sync_readonly_password(conn, "s3cret") is False

    assert "s3cret" not in caplog.text
    assert "agent_ro" in caplog.text


def test_init_schema_sets_the_password_after_migrations():
    calls = []
    repo = base.BasePostgresRepo()
    with patch.object(repo, "_run_migrations", lambda: calls.append("migrations")), \
         patch.object(repo, "_seed_bindings", lambda: calls.append("seed")), \
         patch.object(repo, "_get_conn", return_value="conn"), \
         patch.object(base, "sync_readonly_password", lambda conn: calls.append(("password", conn))):
        repo.init_schema()

    assert calls == ["migrations", "seed", ("password", "conn")]


# ── Migration ────────────────────────────────────────────────────────


def test_migration_sets_no_password_and_leaves_agent_db_to_admin():
    sql = "\n".join(line for line in MIGRATION.read_text().splitlines() if not line.lstrip().startswith("--"))

    assert "PASSWORD" not in sql.upper()
    assert "NOSUPERUSER" in sql
    assert "DELETE FROM tool_permissions WHERE tool_name = 'agent_db' AND environment <> '*'" in sql
    assert "('agent_db', '*', ARRAY['admin'])" in sql


# Against a real Postgres: AGENT_RO_TEST_DSN is the superuser DSN of a throwaway cluster that asks
# for a password over TCP. The tests create the role agent_ro there and drop the tables they use.
PG_DSN = os.getenv("AGENT_RO_TEST_DSN", "")
OWNER = parse_dsn(PG_DSN).get("user", "agent") if PG_DSN else "agent"
needs_pg = pytest.mark.skipif(not PG_DSN, reason="AGENT_RO_TEST_DSN is not set")
RO_PASSWORD = "ro-test-pass"


@pytest.fixture
def owner():
    conn = psycopg2.connect(PG_DSN)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS tool_permissions, messages, later_table")
        cur.execute((MIGRATIONS / "006_tool_permissions.sql").read_text())
        cur.execute("INSERT INTO tool_permissions VALUES ('agent_db', 'dm', ARRAY['editor'])")
        cur.execute("CREATE TABLE messages (id int, text text)")
        cur.execute("INSERT INTO messages VALUES (1, 'hello')")
        cur.execute(MIGRATION.read_text())
        cur.execute(MIGRATION.read_text())  # safe to run again
    assert sync_readonly_password(conn, RO_PASSWORD) is True
    yield conn
    conn.close()


@pytest.fixture
def reader(owner):
    conn = psycopg2.connect(readonly_dsn(PG_DSN, RO_PASSWORD))
    conn.autocommit = True
    yield conn
    conn.close()


def _run(conn, sql: str) -> list:
    with conn.cursor() as cur:
        cur.execute(sql)
        return cur.fetchall() if cur.description else []


@needs_pg
def test_pg_agent_db_is_admin_only_everywhere(owner):
    rows = _run(owner, "SELECT environment, allowed_roles FROM tool_permissions WHERE tool_name = 'agent_db'")
    others = _run(owner, "SELECT count(*) FROM tool_permissions WHERE tool_name = 'republic_db'")

    assert rows == [("*", ["admin"])]
    assert others == [(3,)]


@needs_pg
def test_pg_role_is_plain(owner):
    row = _run(owner, "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolcanlogin "
                      "FROM pg_roles WHERE rolname = 'agent_ro'")
    member_of = _run(owner, "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
                            "WHERE r.rolname = 'agent_ro'")

    assert row == [(False, False, False, False, False, True)]
    assert member_of == [(0,)]


@needs_pg
def test_pg_reader_selects(owner, reader):
    _run(owner, "CREATE TABLE later_table (id int)")  # default privileges cover tables created later

    assert _run(reader, "SELECT text FROM messages") == [("hello",)]
    assert _run(reader, "SELECT count(*) FROM later_table") == [(0,)]
    assert _run(reader, "SELECT current_user::text, current_setting('statement_timeout')") == [("agent_ro", "15s")]
    assert _run(reader, "SHOW default_transaction_read_only") == [("on",)]


@needs_pg
@pytest.mark.parametrize("sql", [
    "INSERT INTO messages VALUES (2, 'x')",
    "UPDATE tool_permissions SET allowed_roles = ARRAY['*']",
    "DELETE FROM messages",
    "TRUNCATE messages",
    "DROP TABLE messages",
    "CREATE TABLE public.mine (id int)",
    f"SET ROLE {OWNER}",
    f"SELECT set_config('role', '{OWNER}', false)",
    f"SET SESSION AUTHORIZATION {OWNER}",
    "ALTER ROLE agent_ro SUPERUSER",
    "SELECT pg_read_file('/etc/passwd')",
    "COPY messages TO PROGRAM 'id'",
    "SELECT rolpassword FROM pg_authid",
    "SELECT pg_sleep(20)",
])
def test_pg_reader_cannot(reader, sql):
    with pytest.raises(psycopg2.Error):
        _run(reader, sql)
    reader.rollback()
    assert _run(reader, "SELECT current_user::text") == [("agent_ro",)]


@needs_pg
def test_pg_writes_fail_on_rights_once_read_only_is_switched_off(reader):
    """The session may turn its own read-only default off; the missing rights still hold."""
    _run(reader, "SELECT set_config('default_transaction_read_only', 'off', false)")

    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        _run(reader, "INSERT INTO messages VALUES (2, 'x')")
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        _run(reader, "UPDATE tool_permissions SET allowed_roles = ARRAY['*']")
    assert _run(reader, "SELECT count(*) FROM messages") == [(1,)]


@needs_pg
@pytest.mark.parametrize("password", ["", "wrong"])
def test_pg_reader_needs_the_password(owner, password):
    with pytest.raises(psycopg2.OperationalError):
        psycopg2.connect(make_dsn(PG_DSN, user="agent_ro", password=password))
