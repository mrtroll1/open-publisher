-- 023: agent_db is for the admin only and reads the bot's database as a read-only role (REP-92).
--
-- 1. Permissions. 006 opened agent_db to everyone in editorial_group and ceo_group. The bot's own
--    database holds everyone's private chats (messages), run_logs, users with their roles and
--    tool_permissions — so the tool is left to the admin in every environment: the '*' row says
--    'admin', and every environment row goes, including any added by hand since.
--    describe_schema (REP-120, migration 019) needs no row of its own here: its rows only decide
--    who sees the tool, and the tool checks the right to the database asked about against the
--    agent_db rows — after this migration that is the admin alone. Every environment where 019
--    shows describe_schema also has republic_db or redefine_db open, so none of its rows exists
--    because of agent_db; the result is the same whether 019 runs before this migration or after.
--
-- 2. Role. The tool connected as the owner of the database, a Postgres superuser, and only a
--    "starts with SELECT" check stood between a model-written query and any change. agent_ro can
--    log in and read, nothing else. What holds it is the absence of rights, not the settings:
--    default_transaction_read_only and statement_timeout can be changed by the session itself
--    (set_config), but INSERT/UPDATE/DELETE/DDL then fail on permissions, and SET ROLE to the
--    owner fails because agent_ro is a member of nothing.
--    The role has no password here: the API sets it on start from AGENT_RO_DB_PASSWORD
--    (readonly_role.py). Without that variable the tool is not registered at all.
--
-- 3. Tables. SELECT on every table of the schema, present and future. None is left out: the
--    database stores no credentials or tokens (checked on production, 03.12.2026), and the
--    sensitive ones — messages, run_logs, users — are exactly what the admin asks this tool
--    about. A future table with secrets must REVOKE SELECT from agent_ro in its own migration:
--    the default privileges below would otherwise open it.
--
-- 4. Large objects. A SELECT can call lo_from_bytea and the like, and creating a large object
--    needs no right on any table: the role could fill the disk. EXECUTE on the functions that
--    create one is taken from PUBLIC (in this database); the owner is a superuser and the bot
--    does not use large objects. lo_import is closed by Postgres already, repeated for clarity.
--
-- Safe to run again, and with the role already there.

DELETE FROM tool_permissions WHERE tool_name = 'agent_db' AND environment <> '*';

INSERT INTO tool_permissions (tool_name, environment, allowed_roles) VALUES
    ('agent_db', '*', ARRAY['admin'])
ON CONFLICT (tool_name, environment) DO UPDATE SET allowed_roles = EXCLUDED.allowed_roles;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_ro') THEN
        CREATE ROLE agent_ro;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO agent_ro', current_database());
END
$$;

-- Also resets the attributes of a role that was there before.
ALTER ROLE agent_ro LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT
    CONNECTION LIMIT 5;
ALTER ROLE agent_ro SET default_transaction_read_only = on;
ALTER ROLE agent_ro SET statement_timeout = '15s';

GRANT USAGE ON SCHEMA public TO agent_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent_ro;
-- Tables the migrations create later, as the role that runs them (the owner).
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO agent_ro;

REVOKE EXECUTE ON FUNCTION
    pg_catalog.lo_create(oid),
    pg_catalog.lo_creat(integer),
    pg_catalog.lo_from_bytea(oid, bytea),
    pg_catalog.lo_import(text),
    pg_catalog.lo_import(text, oid)
FROM PUBLIC;
