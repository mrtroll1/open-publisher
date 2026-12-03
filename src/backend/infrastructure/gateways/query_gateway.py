"""SQL gateways for external and local DBs: SELECTs, plus transactional writes for support fixes."""

from __future__ import annotations

import logging
import re

import psycopg2
from sshtunnel import SSHTunnelForwarder

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_SECONDS = 10  # an unreachable database fails the call instead of hanging its thread
_SELECT_RE = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)
_WRITE_RE = re.compile(r"^\s*(INSERT|UPDATE|DELETE)\b", re.IGNORECASE)


def check_select(sql: str) -> None:
    """A read is exactly one SELECT/WITH statement.

    Any ';' but a trailing one is refused, also inside a string literal: a second statement
    would run with the first, and wrapped in a subquery it could close the bracket and escape.
    """
    if not _SELECT_RE.match(sql):
        raise ValueError("Only SELECT queries are allowed")
    if ";" in sql.rstrip().rstrip(";"):
        raise ValueError("Only one statement is allowed: no ';' inside the query, not even in a string (use chr(59))")


def select_limited(gateway, sql: str, max_rows: int) -> tuple[list[dict], bool]:
    """Run a SELECT and return (at most max_rows rows, whether there were more).

    The query runs as a subquery, so its own LIMIT, ORDER BY and aggregates are untouched,
    while the database never sends more than max_rows + 1 rows.
    """
    check_select(sql)
    inner = sql.strip().rstrip(";").rstrip()
    rows = gateway.execute(f"SELECT * FROM (\n{inner}\n) AS limited LIMIT {max_rows + 1}")
    return rows[:max_rows], len(rows) > max_rows


_COLUMNS_SQL = """
SELECT table_name, column_name,
       CASE WHEN data_type IN ('ARRAY', 'USER-DEFINED') THEN udt_name ELSE data_type END AS type,
       is_nullable = 'YES' AS nullable
FROM information_schema.columns
WHERE table_schema = ANY (current_schemas(false)){table_filter}
ORDER BY table_name, ordinal_position
"""


def describe_schema(gateway, table: str | None = None) -> dict[str, list[dict]]:
    """Tables and views of the database as {table: [{"column", "type", "nullable"}]}.

    With `table` — that table only ({} if there is none). Read from information_schema.
    """
    if table:
        rows = gateway.execute(_COLUMNS_SQL.format(table_filter=" AND table_name = %s"), (table,))
    else:
        rows = gateway.execute(_COLUMNS_SQL.format(table_filter=""))
    schema: dict[str, list[dict]] = {}
    for row in rows:
        schema.setdefault(row["table_name"], []).append(
            {"column": row["column_name"], "type": row["type"], "nullable": row["nullable"]},
        )
    return schema


def check_write(sql: str) -> None:
    """A write is exactly one INSERT/UPDATE/DELETE statement."""
    if not _WRITE_RE.match(sql) or ";" in sql.strip().rstrip(";"):
        raise ValueError("Нужен ровно один запрос INSERT, UPDATE или DELETE")


LOCAL_STATEMENT_TIMEOUT_MS = 15_000


class LocalQueryGateway:
    """Execute read-only SQL against a local postgres (no SSH tunnel)."""

    def __init__(self, dsn: str, name: str = "local"):
        self._dsn = dsn
        self._name = name
        self._conn = None

    @property
    def available(self) -> bool:
        return bool(self._dsn)

    def _ensure_conn(self):
        if self._conn and not self._conn.closed:
            return
        self._conn = psycopg2.connect(self._dsn)
        self._conn.autocommit = True

    def execute(self, sql: str, params: tuple = ()) -> list[dict]:
        """Each query runs in its own read-only transaction that is rolled back.

        Whatever the query sets for the session (set_config) goes with the rollback,
        so the next call starts read-only and with the timeout again.
        """
        check_select(sql)
        self._ensure_conn()
        try:
            with self._conn.cursor() as cur:
                cur.execute("BEGIN READ ONLY")
                cur.execute(f"SET LOCAL statement_timeout = {LOCAL_STATEMENT_TIMEOUT_MS}")
                cur.execute(sql, params or None)
                cols = [desc[0] for desc in cur.description]
                rows = [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
                cur.execute("ROLLBACK")
                return rows
        except Exception:
            if self._conn:
                self._conn.close()  # drops the open transaction
            self._conn = None
            raise

    def close(self):
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None


class QueryGateway:
    """Execute read-only SQL against an external postgres via SSH tunnel."""

    def __init__(  # noqa: PLR0913
        self,
        ssh_host: str,
        ssh_user: str,
        ssh_key_path: str,
        *,
        db_host: str,
        db_port: int,
        db_name: str,
        db_user: str,
        db_pass: str,
        name: str = "",
    ):
        self._ssh_host = ssh_host
        self._ssh_user = ssh_user
        self._ssh_key_path = ssh_key_path
        self._db_host = db_host
        self._db_port = db_port
        self._db_name = db_name
        self._db_user = db_user
        self._db_pass = db_pass
        self._name = name or db_name
        self._tunnel: SSHTunnelForwarder | None = None
        self._conn = None

    @property
    def available(self) -> bool:
        return bool(self._ssh_host and self._db_name)

    def _close_stale_tunnel(self):
        if self._tunnel:
            try:
                self._tunnel.close()
            except Exception:
                pass

    def _ensure_tunnel(self):
        if self._tunnel and self._tunnel.is_active:
            return
        self._close_stale_tunnel()
        self._tunnel = SSHTunnelForwarder(
            self._ssh_host, ssh_username=self._ssh_user,
            ssh_pkey=self._ssh_key_path,
            remote_bind_address=(self._db_host, self._db_port),
        )
        self._tunnel.start()
        logger.info("SSH tunnel to %s opened (local port %d)", self._name, self._tunnel.local_bind_port)

    def _ensure_conn(self):
        self._ensure_tunnel()
        if self._conn and not self._conn.closed:
            return
        self._conn = psycopg2.connect(
            host="127.0.0.1",
            port=self._tunnel.local_bind_port,
            dbname=self._db_name,
            user=self._db_user,
            password=self._db_pass,
            connect_timeout=_CONNECT_TIMEOUT_SECONDS,
        )
        self._conn.autocommit = True

    def execute(self, sql: str, params: tuple = ()) -> list[dict]:
        """Run a SELECT query and return rows as dicts. Rejects non-SELECT."""
        check_select(sql)
        self._ensure_conn()
        try:
            with self._conn.cursor() as cur:
                cur.execute(sql, params or None)
                cols = [desc[0] for desc in cur.description]
                return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]
        except Exception:
            # Connection may be stale — reset and re-raise
            self._conn = None
            raise

    def execute_writes(self, statements: list[str], *, commit: bool,
                       expected: list[int] | None = None) -> list[int]:
        """Run statements in one transaction and return affected row counts.

        commit=False is a dry run (always rolled back). With `expected`, the transaction
        is committed only if the counts match — the data did not change since the dry run.
        """
        for sql in statements:
            check_write(sql)
        self._ensure_conn()
        try:
            with self._conn.cursor() as cur:
                cur.execute("BEGIN")
                counts = []
                for sql in statements:
                    cur.execute(sql)
                    counts.append(cur.rowcount)
                if expected is not None and counts != expected:
                    raise ValueError(f"Затронуто строк {counts}, ожидалось {expected} — ничего не изменено")
                cur.execute("COMMIT" if commit else "ROLLBACK")
                return counts
        except Exception:
            self._conn.close()  # drops the open transaction
            self._conn = None
            raise

    def close(self):
        if self._conn and not self._conn.closed:
            self._conn.close()
            self._conn = None
        if self._tunnel:
            try:
                self._tunnel.close()
            except Exception:
                pass
            self._tunnel = None
