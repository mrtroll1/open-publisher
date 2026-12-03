"""The read-only Postgres role behind the agent_db tool (REP-92).

The role is created by migration 023 without a password. Its password comes from
AGENT_RO_DB_PASSWORD and is set on API start; without it agent_db does not exist —
the tool never falls back to the owner connection, which is a superuser.
"""

from __future__ import annotations

import logging

import psycopg2
from psycopg2.extensions import encrypt_password, make_dsn

from backend.config import AGENT_RO_DB_PASSWORD, DATABASE_URL

logger = logging.getLogger(__name__)

READONLY_ROLE = "agent_ro"


def readonly_dsn(database_url: str = DATABASE_URL, password: str = AGENT_RO_DB_PASSWORD) -> str:
    """DATABASE_URL with the read-only role in place of its user; "" when there is no password."""
    if not password or not database_url:
        return ""
    return make_dsn(database_url, user=READONLY_ROLE, password=password)


def sync_readonly_password(conn, password: str = AGENT_RO_DB_PASSWORD) -> bool:
    """Give the read-only role the configured password. Returns whether it can log in.

    The password is hashed on the client and passed as a parameter, so it reaches neither
    the SQL text nor the server log. With no password configured the role loses the one it
    had: a removed variable closes the login too. A failure is logged without the password
    and leaves agent_db unable to log in, not the API unable to start.
    """
    try:
        with conn.cursor() as cur:
            if password:
                hashed = encrypt_password(password, READONLY_ROLE, conn)
                cur.execute(f"ALTER ROLE {READONLY_ROLE} PASSWORD %s", (hashed,))
            else:
                cur.execute(f"ALTER ROLE {READONLY_ROLE} PASSWORD NULL")
    except psycopg2.Error as e:
        logger.error("Could not set the password of %s (%s): agent_db will not connect",
                     READONLY_ROLE, type(e).__name__)
        return False
    if not password:
        logger.warning("AGENT_RO_DB_PASSWORD is not set: agent_db is disabled")
    return bool(password)
