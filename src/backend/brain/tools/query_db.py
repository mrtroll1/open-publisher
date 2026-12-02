from __future__ import annotations

from backend.brain.tool import Tool, ToolContext

_DB_DESCRIPTIONS = {
    "republic_db": "SQL-запрос к основной базе Republic (users, posts, user_comments, authors, magazines)",
    "redefine_db": (
        "SQL-запрос к базе Redefine (users, subscription, payment_transaction, tribute_subscription, tribute_payment, "
        "read_stats - статистика по ридам, но самих статей в этой бд нет). "
        "Число подписчиков, новые, ушедшие, отток и поступления — инструментом subscribers, не этим"
    ),
    "agent_db": "SQL-запрос к внутренней базе агента (messages, units_of_knowledge, users, environments, run_logs, tool_permissions)",
}


_DB_EXAMPLES = {
    "republic_db": ["сколько статей вышло в ноябре?", "топ-10 статей по комментариям за неделю"],
    "redefine_db": ["сколько платежей прошло вчера?", "кто из подписчиков читал больше всех в ноябре?"],
    "agent_db": ["что ты делал в прошлом запуске?", "сколько записей в базе знаний?"],
}


def _format_query_result(result: dict) -> str:
    rows = result.get("rows", [])
    if not rows:
        return result.get("error") or "Нет результатов"
    return "\n".join(" | ".join(f"{k}: {v}" for k, v in row.items()) for row in rows)


def _make_query_fn(qdb):
    def fn(args: dict, _ctx: ToolContext) -> dict:
        result = qdb.run(args["question"], {})
        return {"result": _format_query_result(result), "sql": result.get("sql", "")}
    return fn


def make_query_db_tools(query_db_map: dict) -> list[Tool]:
    return [
        Tool(
            name=db_name,
            description=_DB_DESCRIPTIONS.get(db_name, f"SQL-запрос к базе данных {db_name}"),
            parameters={
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Вопрос на естественном языке для формирования SQL-запроса"},
                },
                "required": ["question"],
            },
            fn=_make_query_fn(query_db),
            permissions={},
            examples=_DB_EXAMPLES.get(db_name, [f"вопрос к данным {db_name}"]),
            nl_routable=False,
            conversational=True,
        )
        for db_name, query_db in query_db_map.items()
    ]
