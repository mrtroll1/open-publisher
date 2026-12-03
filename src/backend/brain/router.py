from __future__ import annotations

from dataclasses import dataclass

from backend.brain.base_genai import BaseGenAI
from backend.brain.prompt_loader import load_template
from backend.brain.tool import Tool
from backend.config import CLAUDE_EFFORT_ROUTER
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway


@dataclass(frozen=True)
class Route:
    """Routing decision: the tool and the arguments it is called with."""
    tool: Tool
    args: dict


def _properties(tool: Tool) -> dict:
    return tool.parameters.get("properties", {})


def _takes_text(tool: Tool) -> bool:
    """The tool takes the user's message as is, in its nl_param."""
    return tool.nl_param in _properties(tool)


def _command_desc(tool: Tool) -> str:
    """Tool line for the classifier; arguments are listed only when it has to fill them in."""
    line = f"- **{tool.name}** -- {tool.description}"
    if _takes_text(tool) or not _properties(tool):
        return line
    required = tool.parameters.get("required", [])
    params = []
    for name, schema in _properties(tool).items():
        kind = " | ".join(schema.get("enum", [])) or schema.get("type", "string")
        mark = ", обязательный" if name in required else ""
        params.append(f"  - `{name}` ({kind}{mark}) -- {schema.get('description', '')}")
    return "\n".join([line, "  Аргументы:", *params])


def _tool_args(tool: Tool, text: str, classified: object) -> dict | None:
    """Arguments for the tool, or None when the router may not run it directly.

    A tool with actions runs from the router only for its nl_actions (read-only ones);
    anything else, or no action at all, is left to the conversation.
    """
    if _takes_text(tool):
        return {tool.nl_param: text}
    if not _properties(tool):
        return {}
    if not isinstance(classified, dict):
        return None
    args = {k: v for k, v in classified.items() if k in _properties(tool) and v not in (None, "")}
    action = args.get("action")
    if not isinstance(action, str) or action not in tool.nl_actions:
        return None
    return args


def _schema(tools: list[Tool]) -> dict:
    """Shape of the classifier's answer: one of the offered commands, arguments only of the declared kinds."""
    args = {
        name: {"type": spec.get("type", "string")}
        for tool in tools if not _takes_text(tool)
        for name, spec in _properties(tool).items()
    }
    properties: dict = {"command": {"type": "string", "enum": [*(t.name for t in tools), "conversation"]}}
    if args:
        properties["args"] = {"type": "object", "properties": args, "additionalProperties": False}
    return {"type": "object", "properties": properties, "required": ["command"], "additionalProperties": False}


class Router(BaseGenAI):
    def __init__(self, llm: ClaudeGateway):
        super().__init__(llm)

    def route(self, input: str, tools: list[Tool], *, reply_context: str = "") -> Route | None:
        """Classify NL input to a tool with its arguments, or None for conversation mode."""
        routable = [t for t in tools if t.nl_routable]
        if not routable:
            return None
        context = {"tools": routable, "reply_context": reply_context}
        result = self.run(input, context)
        tool = next((t for t in routable if t.name == result.get("command", "")), None)
        if tool is None:
            return None
        args = _tool_args(tool, input, result.get("args"))
        if args is None:
            return None
        return Route(tool, args)

    def run(self, input: str, context: dict, *, _depth: int = 0) -> dict:
        prompt = load_template(self._pick_template(input, context), self._build_context(input, context))
        return self._llm.call(prompt, self._model, schema=_schema(context["tools"]), effort=CLAUDE_EFFORT_ROUTER)

    def _pick_template(self, _input: str, _context: dict) -> str:
        return "chat/classify-command.md"

    def _build_context(self, input: str, context: dict) -> dict:
        commands_desc = "\n".join(_command_desc(t) for t in context["tools"])
        reply = context.get("reply_context", "")
        ctx = f"Это ответ на сообщение: «{reply[:200]}»" if reply else ""
        return {"COMMANDS": commands_desc, "TEXT": input, "CONTEXT": ctx}

    def _parse_response(self, raw: dict) -> dict:
        return raw
