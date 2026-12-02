from __future__ import annotations

from backend.brain.tool import Tool, ToolContext
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway


def make_web_search_tool(llm: ClaudeGateway) -> Tool:
    def fn(args: dict, _ctx: ToolContext) -> dict:
        query = args.get("query", "")
        result = llm.search_web(query)
        return {"results": result}

    return Tool(
        name="web_search",
        description="Поиск в интернете через Google. Используй для актуальной информации, трендов, курсов, каналов, новостей и всего, чего нет в базе знаний.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Поисковый запрос"},
            },
            "required": ["query"],
        },
        fn=fn,
        permissions={},
        examples=["что пишут о блокировке YouTube?", "какой сейчас курс евро?"],
        nl_routable=False,
        conversational=True,
    )
