from __future__ import annotations

import re
from typing import Any

from backend.brain.authorizer import Authorizer
from backend.brain.router import Router
from backend.brain.tool import TOOLS

# republic.ru как ссылка (со схемой, www или путём) — старый домен, он не открывается.
# Простое упоминание «republic.ru» остаётся: это может быть рассказ о старом адресе.
_OLD_LINK_RE = re.compile(
    r"(?<![\w.@/-])(?P<scheme>https?://)?(?P<www>www\.)?republic\.ru(?![\w-]|\.\w)(?P<path>/)?",
    re.IGNORECASE,
)


def _fix_old_link(match: re.Match) -> str:
    if not (match["scheme"] or match["www"] or match["path"]):
        return match[0]
    return f"{match['scheme'] or ''}republicmag.io{match['path'] or ''}"


def current_links(result: Any) -> Any:
    """Ответ Brain со ссылками на republicmag.io вместо republic.ru."""
    if isinstance(result, str):
        return _OLD_LINK_RE.sub(_fix_old_link, result)
    if isinstance(result, dict):
        return {k: current_links(v) if k in ("reply", "text") and isinstance(v, str) else v
                for k, v in result.items()}
    return result


class Brain:
    def __init__(self, authorizer: Authorizer, router: Router,
                 conversation_fn=None):
        self.authorizer = authorizer
        self.router = router
        self._conversation_fn = conversation_fn

    def process(self, input: str, environment_id: str, user_id: str, **kwargs) -> Any:
        progress = kwargs.get("progress")
        if progress:
            progress.emit("authorize", "Авторизация")
        auth = self.authorizer.authorize(environment_id, user_id)
        if progress:
            progress.emit("route", "Классифицирую запрос")
        reply_context = kwargs.get("reply_to_text", "")
        tool = self.router.route(input, auth.tools, reply_context=reply_context)
        if tool is None:
            # Conversation mode — ReAct loop with conversational tools
            return current_links(self._conversation_fn(input, auth, **kwargs))
        if progress:
            progress.emit("tool", f"Вызываю {tool.name}")
            auth.ctx.progress = progress
        return current_links(tool.execute({tool.nl_param: input}, auth.ctx))

    def process_command(self, command: str, args: str, environment_id: str, user_id: str) -> Any:
        auth = self.authorizer.authorize(environment_id, user_id)
        tool = TOOLS[command]
        return tool.execute({tool.nl_param: args}, auth.ctx)
