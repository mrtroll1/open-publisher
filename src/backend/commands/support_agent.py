"""Support agent — ReAct over reader data in Republic and Redefine.

Reads freely; writes are only proposed (dry run) and run after the admin confirms.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from backend.brain.prompt_loader import load_template
from backend.brain.react import ReactLoop
from backend.brain.tool import Tool, ToolContext
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway
from backend.infrastructure.gateways.query_gateway import check_write
from backend.infrastructure.memory.reader_lookup import ReaderLookup
from backend.infrastructure.memory.retriever import KnowledgeRetriever
from backend.infrastructure.repositories.postgres import DbGateway
from backend.models import SupportAction

logger = logging.getLogger(__name__)

MAX_STEPS = 15
MAX_TOOL_FAILURES = 4  # SQL errors are feedback, not a reason to give up early
ROW_LIMIT = 50

_DB_PARAM = {"type": "string", "enum": ["republic", "redefine"], "description": "База данных"}
_PRICES_SQL = "SELECT type, currency, value FROM subscription_price WHERE status = 'ACTIVE' ORDER BY currency, value"


@dataclass
class SupportCase:
    """What one agent run produced."""
    reply: str = ""
    findings: str = ""
    can_answer: bool = False
    actions: list[SupportAction] = field(default_factory=list)
    submitted: bool = False
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))


def _tool(name: str, description: str, properties: dict, fn) -> Tool:
    return Tool(
        name=name, description=description, fn=lambda args, _ctx: fn(**args),
        parameters={"type": "object", "properties": properties, "required": list(properties)},
    )


class SupportAgent:
    """read_gws / write_gws: {"republic": gateway, "redefine": gateway}; either DB may be missing."""

    def __init__(self, llm: ClaudeGateway, db: DbGateway, retriever: KnowledgeRetriever,
                 read_gws: dict, write_gws: dict | None = None):
        self._llm = llm
        self._db = db
        self._retriever = retriever
        self._read = read_gws
        self._write = write_gws or {}
        self.lookup = ReaderLookup(republic=read_gws.get("republic"), redefine=read_gws.get("redefine"))

    def run(self, request: str) -> SupportCase:
        case = SupportCase()
        step = iter(range(1000))
        loop = ReactLoop(
            self._llm, self._system_prompt(), self._tools(case), ToolContext(env={}, user={}),
            log=lambda type, content: self._db.log_run_step(case.run_id, next(step), type, content),
            stop=lambda: case.submitted, max_steps=MAX_STEPS, max_failures=MAX_TOOL_FAILURES,
        )
        text, _ = loop.run(request)
        if not case.submitted:
            case.findings = text or "Агент не довёл разбор до конца."
        return case

    def execute(self, actions: list[SupportAction]) -> None:
        """Run confirmed actions: one transaction per DB. The outcome lands in each action's result."""
        for db in dict.fromkeys(a.db for a in actions):
            batch = [a for a in actions if a.db == db]
            try:
                counts = self._write[db].execute_writes(
                    [a.sql for a in batch], commit=True, expected=[a.rows for a in batch],
                )
                results = [f"выполнено, строк: {n}" for n in counts]
            except Exception as e:
                logger.warning("Support write to %s failed: %s", db, e)
                results = [f"ошибка, ничего не изменено: {e}"] * len(batch)
            for action, result in zip(batch, results, strict=True):
                action.result = result

    # --- prompt ---

    def _system_prompt(self) -> str:
        write_note = (
            "Запрос будет проверен вхолостую, ты увидишь число затронутых строк."
            if self._write else
            "Сейчас запись недоступна: опиши нужное изменение в находках, Лука сделает его сам."
        )
        return load_template("email/support-agent.md", {
            "WRITE_NOTE": write_note,
            "PRICES": self._prices(),
            "KNOWLEDGE": self._retriever.retrieve_full_domain("tech_support"),
        })

    def _prices(self) -> str:
        redefine = self._read.get("redefine")
        if not redefine:
            return "(нет подключения к базе Redefine — цены не называй)"
        return "\n".join(f"- {p['type']} {p['currency']}: {p['value']}" for p in redefine.execute(_PRICES_SQL))

    # --- tools ---

    def _tools(self, case: SupportCase) -> list[Tool]:
        tools = [
            _tool("find_reader",
                  "Найти читателя в Redefine и Republic: аккаунты, подписки (web, Tribute, Apple), платежи, "
                  "способы оплаты, связка аккаунтов и зеркало подписки. Неизвестный параметр — пустая строка.",
                  {"email": {"type": "string"},
                   "telegram": {"type": "string", "description": "Telegram id или @username"}},
                  self.lookup.find),
            _tool("sql_read", f"Один SELECT к базе. Возвращает до {ROW_LIMIT} строк.",
                  {"db": _DB_PARAM, "sql": {"type": "string"}}, self._sql_read),
            _tool("submit", "Сдать результат разбора. Вызывается один раз, в конце.",
                  {"findings": {"type": "string", "description": "Что нашёл и что предлагаешь — для Луки"},
                   "reply": {"type": "string", "description": "Письмо читателю; пусто, если отвечать не нужно"},
                   "can_answer": {"type": "boolean"}},
                  lambda **result: self._submit(case, **result)),
        ]
        if self._write:
            tools.append(_tool(
                "propose_write",
                "Предложить одно изменение в базе (INSERT, UPDATE или DELETE). Ничего не меняет: запрос "
                "проверяется вхолостую и ждёт подтверждения Луки.",
                {"db": _DB_PARAM, "sql": {"type": "string"},
                 "reason": {"type": "string", "description": "Зачем это изменение — для Луки"}},
                lambda **action: self._propose_write(case, **action)))
        return tools

    def _sql_read(self, db: str, sql: str) -> dict:
        rows = self._read[db].execute(sql)
        return {"rows": rows[:ROW_LIMIT], "truncated": len(rows) > ROW_LIMIT}

    def _propose_write(self, case: SupportCase, db: str, sql: str, reason: str) -> dict:
        check_write(sql)
        earlier = [a.sql for a in case.actions if a.db == db]
        rows = self._write[db].execute_writes([*earlier, sql], commit=False)[-1]
        if rows == 0:
            return {"error": "Запрос не затронул ни одной строки — проверь WHERE"}
        case.actions.append(SupportAction(db=db, sql=sql, reason=reason, rows=rows))
        return {"rows_affected": rows, "status": "ждёт подтверждения Луки"}

    @staticmethod
    def _submit(case: SupportCase, findings: str, reply: str, can_answer: bool) -> dict:  # noqa: FBT001
        case.findings, case.reply, case.can_answer, case.submitted = findings, reply, can_answer, True
        return {"status": "принято"}
