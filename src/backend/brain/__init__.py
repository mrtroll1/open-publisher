from __future__ import annotations

import re
from typing import Any

from backend.brain.authorizer import Authorizer
from backend.brain.router import Router
from backend.brain.tool import TOOLS
from backend.infrastructure.gateways.claude_gateway import LlmError

# republic.ru как ссылка (со схемой, www или путём) — старый домен, он не открывается.
# Простое упоминание «republic.ru» остаётся: это может быть рассказ о старом адресе.
_OLD_LINK_RE = re.compile(
    r"(?<![\w.@/-])(?P<scheme>https?://)?(?P<www>www\.)?republic\.ru(?![\w-]|\.\w)(?P<path>/)?",
    re.IGNORECASE,
)
# Подпись ссылки, которая после замены ведёт на republicmag.io, а называется по-старому.
_OLD_LABEL_RES = (
    re.compile(r"(?<=\[)(?:www\.)?republic\.ru(?=\]\((?:https?://)?republicmag\.io[/)])", re.IGNORECASE),
    re.compile(r"(?<=>)(?:www\.)?republic\.ru(?=</a>)", re.IGNORECASE),
)
_NEW_HREF_RE = re.compile(r"<a\s[^>]*href=[\"'](?:https?://)?republicmag\.io[/\"'][^>]*>$", re.IGNORECASE)


def _fix_old_link(match: re.Match) -> str:
    if not (match["scheme"] or match["www"] or match["path"]):
        return match[0]
    return f"{match['scheme'] or ''}republicmag.io{match['path'] or ''}"


def current_links(result: Any) -> Any:
    """Ответ Brain со ссылками на republicmag.io вместо republic.ru."""
    if isinstance(result, str):
        text = _OLD_LINK_RE.sub(_fix_old_link, result)
        text = _OLD_LABEL_RES[0].sub("republicmag.io", text)
        return _OLD_LABEL_RES[1].sub(
            lambda m: "republicmag.io" if _NEW_HREF_RE.search(text[:m.start()]) else m[0], text)
    if isinstance(result, dict):
        return {k: current_links(v) if k in ("reply", "text") and isinstance(v, str) else v
                for k, v in result.items()}
    return result


def _explained(error: LlmError) -> dict:
    """No balance, rate limit, outage, refusal: the person gets a plain explanation, not a stack trace.

    `error` tells the bot this is not the assistant's answer: it is shown, but kept out of the chat history.
    """
    return {"reply": error.user_message, "error": True}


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
            return _explained(e)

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
            return current_links(self._conversation_fn(input, auth, **kwargs))
        if progress:
            progress.emit("tool", f"Вызываю {route.tool.name}")
            auth.ctx.progress = progress
        result = route.tool.execute(route.args, auth.ctx)
        if route.tool.nl_format:
            return current_links({"text": route.tool.nl_format(result)})
        return current_links(result)

    def process_command(self, command: str, args: str, environment_id: str, user_id: str) -> Any:
        auth = self.authorizer.authorize(environment_id, user_id)
        tool = TOOLS[command]
        try:
            return current_links(tool.execute({tool.nl_param: args}, auth.ctx))
        except LlmError as e:
            return _explained(e)
