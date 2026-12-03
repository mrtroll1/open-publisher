from __future__ import annotations

from typing import Any

from backend.brain.authorizer import Authorizer
from backend.brain.router import Router
from backend.brain.tool import TOOLS
from backend.infrastructure.gateways.claude_gateway import LlmError


class Brain:
    def __init__(self, authorizer: Authorizer, router: Router,
                 conversation_fn=None):
        self.authorizer = authorizer
        self.router = router
        self._conversation_fn = conversation_fn

    def process(self, input: str, environment_id: str, user_id: str, **kwargs) -> Any:
        try:
            return self._process(input, environment_id, user_id, **kwargs)
        except LlmError as e:
            # No balance, rate limit, outage, refusal: the person gets a plain explanation, not a stack trace.
            return {"reply": e.user_message}

    def _process(self, input: str, environment_id: str, user_id: str, **kwargs) -> Any:
        progress = kwargs.get("progress")
        if progress:
            progress.emit("authorize", "Авторизация")
        auth = self.authorizer.authorize(environment_id, user_id)
        if progress:
            progress.emit("route", "Классифицирую запрос")
        reply_context = kwargs.get("reply_to_text", "")
        route = self.router.route(input, auth.tools, reply_context=reply_context)
        if route is None:
            # Conversation mode — ReAct loop with conversational tools
            return self._conversation_fn(input, auth, **kwargs)
        if progress:
            progress.emit("tool", f"Вызываю {route.tool.name}")
            auth.ctx.progress = progress
        result = route.tool.execute(route.args, auth.ctx)
        if route.tool.nl_format:
            return {"text": route.tool.nl_format(result)}
        return result

    def process_command(self, command: str, args: str, environment_id: str, user_id: str) -> Any:
        auth = self.authorizer.authorize(environment_id, user_id)
        tool = TOOLS[command]
        return tool.execute({tool.nl_param: args}, auth.ctx)
