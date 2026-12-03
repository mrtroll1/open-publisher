"""Weekly knowledge watch — what the bot knows against what is true now.

Once a week: the schemas of the external databases are compared with the last snapshot, and the admin
gets one message with the changes (and a ready knowledge entry to save by a button), the aged knowledge
entries that mention prices or dates, and the errors the SQL tools returned. Nothing found — no message.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from backend.brain.prompt_loader import MOSCOW, load_template
from backend.config import STALE_KNOWLEDGE_MONTHS
from backend.infrastructure.gateways.query_gateway import describe_schema

logger = logging.getLogger(__name__)

NOTIFICATION = "knowledge_watch"
SAVE_CALLBACK = "schema:save:"
WATCH_EVERY_DAYS = 7
# The chat's SQL tools and the support agent's: both log their errors to run_logs the same way.
SQL_TOOLS = ["republic_db", "redefine_db", "agent_db", "describe_schema", "sql_read", "propose_write"]

_NAMED = 8              # tables or columns named in the summary line, the rest are counted
_LISTED = 10            # aged entries named in one message, the rest wait for the next one
_TOP_ERRORS = 5
_MAX_LOST = 0.3         # more tables than this gone at once is a failed read, not a migration
_LLM_TIMEOUT = 60
_TELEGRAM_LIMIT = 4000

_HEADER = "Сторож знаний: итоги недели"
_SAVE_HINT = "Кнопка сохраняет черновик как есть. Своё описание — обычным «запомни …»."
_DRAFT_CUT = "…\n(по кнопке сохранится целиком)"
_RESET_HINT = ("Если таблицы удалены намеренно, сбросьте снимок в базе агента: "
               "DELETE FROM schema_snapshots WHERE db = '{domain}'; — следующая проверка сохранит схему заново.")

_MONTHS = "январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр"
_PRICE_OR_DATE = re.compile(
    r"\d\s*(?:₽|€|\$|руб|евро|долл)"                      # 390 ₽, 5400 руб
    r"|[₽€$]\s*\d"                                         # €5
    r"|\bцен(?:а|ы|е|у|ой|ам|ами|ах)?\b|\bстоимост|\bтариф"
    r"|\b\d{1,2}\.\d{1,2}\.\d{2,4}\b|\b20\d{2}-\d{2}\b"    # 01.04.2026, 2026-04
    rf"|\b\d{{1,2}}\s+(?:{_MONTHS})|\b20\d{{2}}\s*(?:г\.|год)",
    re.IGNORECASE,
)


class SchemaUnreadableError(Exception):
    """The answer does not look like the database's schema: saving it would wipe the snapshot."""


def mentions_price_or_date(text: str) -> bool:
    return bool(_PRICE_OR_DATE.search(text))


def snapshot_of(schema: dict[str, list[dict]]) -> dict[str, dict[str, str]]:
    """describe_schema's answer as {table: {column: type}} — what is stored and compared."""
    return {table: {c["column"]: c["type"] for c in columns} for table, columns in schema.items()}


def diff_schemas(old: dict, new: dict) -> dict:
    """What appeared in and disappeared from a schema. Empty dict — no changes."""
    kept = [t for t in new if t in old]
    diff = {
        "new_tables": {t: new[t] for t in new if t not in old},
        "new_columns": {t: {c: new[t][c] for c in new[t] if c not in old[t]} for t in kept},
        "removed_tables": [t for t in old if t not in new],
        "removed_columns": {t: [c for c in old[t] if c not in new[t]] for t in kept},
    }
    diff["new_columns"] = {t: cols for t, cols in diff["new_columns"].items() if cols}
    diff["removed_columns"] = {t: cols for t, cols in diff["removed_columns"].items() if cols}
    return diff if any(diff.values()) else {}


def _removed(diff: dict) -> list[str]:
    columns = [f"колонка {t}.{c}" for t, cols in diff["removed_columns"].items() for c in cols]
    return [f"таблица {t}" for t in diff["removed_tables"]] + columns


def _some(names: list[str]) -> str:
    more = len(names) - _NAMED
    return ", ".join(names[:_NAMED]) + (f" и ещё {more}" if more > 0 else "")


def _summary(name: str, diff: dict) -> str:
    """«В redefine новые таблицы: …; новые колонки: …; удалены: …. Описать?» — long lists are counted."""
    parts = []
    if diff["new_tables"]:
        parts.append("новые таблицы: " + _some(list(diff["new_tables"])))
    if diff["new_columns"]:
        parts.append("новые колонки: " + _some([f"{t}.{c}" for t, cols in diff["new_columns"].items() for c in cols]))
    if _removed(diff):
        parts.append("удалены: " + _some(_removed(diff)))
    return f"В {name} " + "; ".join(parts) + ". Описать?"


def _facts(name: str, diff: dict) -> str:
    """The changes as a knowledge entry: names and types, nothing guessed."""
    lines = [f"Изменения схемы базы {name} (замечены {datetime.now(MOSCOW).strftime('%d.%m.%Y')})."]
    for title, tables in (("Новые таблицы", diff["new_tables"]), ("Новые колонки", diff["new_columns"])):
        if tables:
            lines.append(f"{title}:")
            lines.extend(f"- {t}: " + ", ".join(f"{c} {kind}" for c, kind in cols.items()) for t, cols in tables.items())
    if _removed(diff):
        lines.append("Удалены: " + ", ".join(_removed(diff)) + ".")
    return "\n".join(lines)


def _error_line(error: str) -> str:
    stripped = error.strip()
    return stripped.splitlines()[0][:150] if stripped else ""


def _cut(text: str, limit: int, tail: str = "…") -> str:
    return text if len(text) <= limit else text[:max(limit - len(tail), 0)].rstrip() + tail


class KnowledgeWatch:
    """`create_gateways` returns {"<name>_db": read-only gateway}; they are opened for the run and closed after."""

    def __init__(self, db, llm, create_gateways: Callable[[], dict], stale_months: int = STALE_KNOWLEDGE_MONTHS):
        self._db = db
        self._llm = llm
        self._create_gateways = create_gateways
        self._stale_months = stale_months

    def run_if_due(self) -> dict | None:
        """Run once a week. Returns what was found, None when it is not time yet."""
        previous = self._db.last_knowledge_watch()
        if previous and datetime.now(UTC) - previous < timedelta(days=WATCH_EVERY_DAYS):
            return None
        # Marked before the work: a failing run is retried next week, not on every check.
        self._db.mark_knowledge_watch()
        return self.run()

    def run(self) -> dict:
        schema, buttons = self._schema_sections()
        aged, listed = self._aged_section()
        errors = self._errors_section()
        # Aged entries and errors are short by construction and are never cut: what does not fit
        # is the schema part, whose full text is in the draft the button saves.
        fixed = [s for s in ([_SAVE_HINT] if buttons else []) + [aged, errors] if s]
        if not (schema or fixed):
            return {"schema_changes": 0, "aged": 0, "sql_errors": False, "notified": False}
        room = _TELEGRAM_LIMIT - len(_HEADER) - sum(len(s) + 2 for s in fixed)
        each = room // len(schema) - 2 if schema else 0
        text = "\n\n".join([_HEADER, *(_cut(s, each, _DRAFT_CUT) for s in schema), *fixed])
        self._db.create_notification(NOTIFICATION, {"text": text, "buttons": buttons})
        shown = [entry_id for entry_id in listed if entry_id in text]
        if shown:
            self._db.mark_knowledge_reported(shown)
        return {"schema_changes": len(buttons), "aged": len(shown), "sql_errors": bool(errors), "notified": True}

    # ── Schemas ──

    def _schema_sections(self) -> tuple[list[str], list[dict]]:
        sections, buttons = [], []
        for domain, gateway in self._create_gateways().items():
            name = domain.removesuffix("_db")
            before = self._db.latest_schema_snapshot(domain)
            try:
                current = self._read(gateway, before)
            except Exception as e:
                logger.warning("Knowledge watch: could not read the schema of %s", name, exc_info=True)
                line = f"Не удалось прочитать схему {name}: {_error_line(str(e))}"
                if isinstance(e, SchemaUnreadableError) and before:
                    line += "\n" + _RESET_HINT.format(domain=domain)
                sections.append(line)
                continue
            finally:
                gateway.close()
            diff = diff_schemas(before, current) if before is not None else {}
            if not diff:
                if before != current:  # the first snapshot, or only a type changed: saved without a message
                    self._db.save_schema_snapshot(domain, current)
                continue
            draft = self._draft(domain, name, diff)
            snapshot_id = self._db.save_schema_snapshot(domain, current, draft)
            sections.append(f"{_summary(name, diff)}\nЧерновик записи в знания ({domain}):\n{draft}")
            buttons.append({"text": f"Сохранить описание {name}", "callback_data": f"{SAVE_CALLBACK}{snapshot_id}"})
        return sections, buttons

    @staticmethod
    def _read(gateway, before: dict | None) -> dict:
        """The schema now. An empty answer or a third of the tables gone means lost access
        (grants, search_path, a wrong database): the old snapshot must survive it."""
        current = snapshot_of(describe_schema(gateway))
        if not current:
            raise SchemaUnreadableError("схема пуста — похоже на сбой доступа, снимок не обновлён")
        lost = [t for t in before or {} if t not in current]
        if len(lost) > len(before or {}) * _MAX_LOST:
            raise SchemaUnreadableError(
                f"пропало {len(lost)} из {len(before)} таблиц — похоже на сбой доступа, снимок не обновлён")
        return current

    def _draft(self, domain: str, name: str, diff: dict) -> str:
        facts = _facts(name, diff)
        if not (diff["new_tables"] or diff["new_columns"]):
            return facts
        known = "\n\n".join(e["content"] for e in self._db.get_knowledge_by_domain(domain))
        prompt = load_template("knowledge/describe-schema-change.md", {
            "DB": name, "CHANGES": facts, "KNOWN": known or "(ничего)",
        })
        try:
            description = self._llm.call(prompt, timeout=_LLM_TIMEOUT).get("description", "").strip()
        except Exception:
            logger.exception("Knowledge watch: no description for %s, the draft lists the changes only", name)
            return facts
        return f"{facts}\nНазначение (предположение по названиям, проверить): {description}" if description else facts

    # ── Aged knowledge ──

    def _aged_section(self) -> tuple[str, list[str]]:
        """The section and the ids named in it. Entries over the limit are not named and come next week."""
        aged = [
            e for e in self._db.list_aged_knowledge(self._stale_months)
            if mentions_price_or_date(e["content"])
        ]
        if not aged:
            return "", []
        listed = aged[:_LISTED]
        lines = [f"Записи старше {self._stale_months} мес. с ценами или датами — проверить, не устарели ли:"]
        lines += [_cut(f"• {e['id']} [{e['domain']}] {e['title'] or e['content'][:60]}", 140) for e in listed]
        if len(aged) > len(listed):
            lines.append(f"…и ещё {len(aged) - len(listed)} — в следующий раз")
        lines.append("Исправить: /kedit <id>, убрать: /forget <id>.")
        return "\n".join(lines), [e["id"] for e in listed]

    # ── SQL errors ──

    def _errors_section(self) -> str:
        errors = self._db.list_tool_errors(SQL_TOOLS, WATCH_EVERY_DAYS)
        if not errors:
            return ""
        runs = len({e["run_id"] for e in errors})
        top = Counter((e["tool"], _error_line(e["error"])) for e in errors).most_common(_TOP_ERRORS)
        lines = [f"SQL-инструменты за неделю: запусков с ошибкой — {runs}, ошибок — {len(errors)}. Чему доучить:"]
        lines += [f"• {tool} ×{count}: {error}" for (tool, error), count in top]
        return "\n".join(lines)
