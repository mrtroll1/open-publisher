from __future__ import annotations

from backend.brain.tool import Tool, ToolContext
from backend.infrastructure.gateways.embedding_gateway import SEARCH_UNAVAILABLE


def make_search_tool(retriever) -> Tool:
    def fn(args: dict, ctx: ToolContext) -> dict:
        query = args.get("query", "")
        domain = args.get("domain")
        role = ctx.user.get("role", "user") if ctx.user else "user"
        user_id = ctx.user.get("id") if ctx.user else None
        env_name = ctx.env.get("name")
        entries = retriever.search_or_none(
            query, role=role, user_id=user_id, environment=env_name, domain=domain,
        )
        if entries is None:
            # Empty results alone would make the model answer that nothing is known.
            return {"results": "", "warning": SEARCH_UNAVAILABLE}
        return {"results": retriever.format(entries)}

    return Tool(
        name="search",
        description="Поиск по базе знаний: внутренние данные, конкуренты, редакционная аналитика и другое",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Поисковый запрос"},
                "domain": {"type": "string", "description": "Домен для поиска (опционально). Дайджесты Telegram-каналов Republic и конкурентов ищутся только с domain=competitors"},
            },
            "required": ["query"],
        },
        fn=fn,
        permissions={},
        slash_command="ksearch",
        examples=["найди информацию про ...", "что мы знаем о ..."],
        nl_routable=True,
        conversational=True,
        nl_param="query",
    )
