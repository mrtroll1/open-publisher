"""Claude API gateway — thin JSON-returning LLM wrapper."""

from __future__ import annotations

import json
import logging
import re

import anthropic

from backend.config import ANTHROPIC_API_KEY, CLAUDE_EFFORT_REACT, CLAUDE_MODEL_FAST, CLAUDE_MODEL_SMART
from backend.infrastructure import llm_journal

logger = logging.getLogger(__name__)

_MAX_TOKENS = 16000
_WEB_SEARCH_TOOL = {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}
_CACHE = {"type": "ephemeral"}
_SCHEMA_REJECTED = re.compile(r"schema|output_config|format", re.IGNORECASE)  # a 400 about the answer's schema
_TRUNCATED = "[Ответ обрезан: модель упёрлась в лимит длины.]"


class LlmError(Exception):
    """A failed call whose `user_message` can be shown to the person who asked."""
    user_message = "Не удалось получить ответ модели."

    def __init__(self, detail: str = ""):
        super().__init__(detail or self.user_message)


class LlmRefusal(LlmError):
    user_message = "Модель отказалась отвечать на этот запрос. Попробуйте сформулировать его иначе."


class LlmTruncated(LlmError):
    user_message = "Ответ модели не поместился в лимит длины. Попробуйте сузить запрос."


_UNAVAILABLE = {
    "billing": "ИИ-сервис сейчас недоступен: закончился баланс. Администратор уже получил сообщение.",
    "rate_limit": "ИИ-сервис сейчас перегружен запросами. Попробуйте через пару минут.",
    "unavailable": "ИИ-сервис сейчас недоступен. Попробуйте позже.",
}


class LlmUnavailable(LlmError):
    """Anthropic did not serve the call (after the SDK's own retries); the admin has been told."""

    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind = kind
        self.user_message = _UNAVAILABLE[kind]


def _failure_kind(error: anthropic.APIError) -> str | None:
    """Failures of the service, not of the request: 402, 429, 5xx, no connection."""
    status = getattr(error, "status_code", None)
    # An exhausted prepaid balance may also come as a 400 "credit balance is too low".
    if status == 402 or "credit balance" in str(error):
        return "billing"
    if status == 429:
        return "rate_limit"
    if isinstance(error, anthropic.APIConnectionError) or (status or 0) >= 500:
        return "unavailable"
    return None


def _output_config(effort: str, schema: dict | None = None) -> dict:
    config: dict = {}
    if effort:
        config["effort"] = effort
    if schema:
        config["format"] = {"type": "json_schema", "schema": schema}
    return {"output_config": config} if config else {}


class ClaudeGateway:
    """Wraps Claude Messages API calls. Returns parsed JSON or (text, tool_calls, message)."""

    def __init__(self, model: str = CLAUDE_MODEL_FAST):
        self._model = model
        self._client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    def _create(self, call: str, model: str, messages: list, **kwargs):
        """One API call: usage is journalled, a service failure reaches the admin, a refusal is an error."""
        try:
            response = self._client.messages.create(
                model=model, max_tokens=_MAX_TOKENS, messages=messages, **kwargs,
            )
        except anthropic.APIError as e:
            kind = _failure_kind(e)
            if not kind:
                raise
            llm_journal.report_failure(kind, str(e))
            raise LlmUnavailable(kind, str(e)) from e
        llm_journal.record_usage(call, response)
        if response.stop_reason == "refusal":
            raise LlmRefusal
        return response

    @staticmethod
    def _text(response) -> str:
        return "".join(b.text for b in response.content if b.type == "text").strip()

    def search_web(self, query: str, model: str | None = None) -> str:
        """Search the web via Claude's server-side web search tool."""
        messages = [{"role": "user", "content": query}]
        response = self._create("web_search", model or CLAUDE_MODEL_SMART, messages, tools=[_WEB_SEARCH_TOOL])
        while response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            response = self._create("web_search", model or CLAUDE_MODEL_SMART, messages, tools=[_WEB_SEARCH_TOOL])
        return self._text(response)

    def call(self, prompt: str, model: str | None = None, *,
             schema: dict | None = None, effort: str = "", timeout: float | None = None) -> dict:
        """Send a prompt and return parsed JSON. With `schema` the API itself guarantees the JSON shape.

        `timeout` (seconds per attempt) is for background jobs that must not wait the SDK's ten minutes.
        """
        messages = [{"role": "user", "content": prompt}]
        limits = {"timeout": timeout} if timeout else {}
        try:
            response = self._create("json", model or self._model, messages, **_output_config(effort, schema), **limits)
        except anthropic.BadRequestError as e:
            if not (schema and _SCHEMA_REJECTED.search(str(e))):
                raise
            # The API turned the schema down (model or schema limits): the prompt still asks for JSON.
            logger.warning("Structured output rejected, falling back to plain JSON", exc_info=True)
            response = self._create("json", model or self._model, messages, **_output_config(effort), **limits)
        if response.stop_reason == "max_tokens":
            raise LlmTruncated
        return self._extract_json(self._text(response))

    def call_with_tools(self, system_prompt: str, messages: list[dict],
                        tool_declarations: list[dict],
                        model: str | None = None, *, context: str = "") -> tuple[str | None, list[dict], dict]:
        """First call of a turn: `messages` is the dialogue so far, ending with the user's message.

        `system_prompt` is the part that never changes and is cached; `context` — what is true for this
        turn only (date, knowledge) — follows it as a second system block.
        """
        response = self._create(
            "react", model or self._model, messages, **self._prefix(system_prompt, tool_declarations, context),
        )
        return self._parse_tool_response(response)

    def continue_with_tool_results(self, history: list, tool_results: list[dict],  # noqa: PLR0913
                                   tool_declarations: list[dict],
                                   model: str | None = None, *,
                                   final: bool = False,
                                   system_prompt: str = "", context: str = "") -> tuple[str | None, list[dict], dict]:
        """Continue a conversation after tool execution. history[-1] is the assistant tool_use turn.

        `final`: the model may not call tools any more and has to answer in text.
        """
        results_message = self.tool_results_message(history[-1], tool_results)
        tool_choice = {"tool_choice": {"type": "none"}} if final else {}
        response = self._create(
            "react", model or self._model, [*history, results_message],
            **self._prefix(system_prompt, tool_declarations, context), **tool_choice,
        )
        return self._parse_tool_response(response)

    @staticmethod
    def user_message(text: str) -> dict:
        return {"role": "user", "content": text}

    @staticmethod
    def tool_results_message(assistant_message: dict, tool_results: list[dict]) -> dict:
        """Pair tool results (in call order) with the tool_use ids of the assistant turn."""
        tool_uses = [b for b in assistant_message["content"] if b.type == "tool_use"]
        return {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": use.id,
             "content": json.dumps(r["result"], ensure_ascii=False, default=str),
             "is_error": isinstance(r["result"], dict) and "error" in r["result"]}
            for use, r in zip(tool_uses, tool_results, strict=True)
        ]}

    @classmethod
    def _prefix(cls, system_prompt: str, declarations: list[dict], context: str = "") -> dict:
        """Request parts that repeat from call to call, marked for prompt caching.

        The cache is a prefix match over tools → system → messages. Tools and the first system block
        are the same for every turn in an environment; `context` changes per turn, so it comes after
        that breakpoint. The top-level marker caches the dialogue as it grows between the steps of
        one turn. A chat without tools is a plain call: no empty tool list is sent.
        """
        kwargs: dict = {"cache_control": _CACHE, **_output_config(CLAUDE_EFFORT_REACT)}
        system = []
        if system_prompt:
            system.append({"type": "text", "text": system_prompt, "cache_control": _CACHE})
        if context:
            system.append({"type": "text", "text": context})
        if system:
            kwargs["system"] = system
        if declarations:
            kwargs["tools"] = cls._tools(declarations)
        return kwargs

    @staticmethod
    def _tools(declarations: list[dict]) -> list[dict]:
        tools = [
            {"name": d["name"], "description": d["description"], "input_schema": d["parameters"]}
            for d in declarations
        ]
        tools[-1]["cache_control"] = _CACHE
        return tools

    @staticmethod
    def _parse_tool_response(response) -> tuple[str | None, list[dict], dict]:
        """Extract text and tool calls from a Claude response."""
        text = ClaudeGateway._text(response) or None
        message = {"role": "assistant", "content": response.content}
        if response.stop_reason == "max_tokens":
            # A tool call cut off mid-way has incomplete arguments: nothing is run, the user is told.
            return (f"{text}\n\n{_TRUNCATED}" if text else _TRUNCATED), [], message
        tool_calls = [
            {"name": b.name, "args": dict(b.input)}
            for b in response.content if b.type == "tool_use"
        ]
        return text, tool_calls, message

    @staticmethod
    def _extract_json(raw: str) -> dict:
        """Extract JSON object from LLM response (handles markdown fences)."""
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
            if raw.endswith("```"):
                raw = raw[:-3].strip()

        def _try_loads(s: str) -> dict:
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                # Escape control chars inside JSON string values only
                cleaned = re.sub(
                    r'(?<=": ")((?:[^"\\]|\\.)*)(?=")',
                    lambda m: m.group(0).replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"),
                    s,
                )
                try:
                    return json.loads(cleaned)
                except json.JSONDecodeError:
                    # Fallback: escape all control chars globally
                    brutal = re.sub(r'[\x00-\x1f]', lambda m: f'\\u{ord(m.group()):04x}', s)
                    return json.loads(brutal)

        if raw.startswith("{"):
            return _try_loads(raw)
        start = raw.find("{")
        end = raw.rfind("}") + 1
        if start >= 0 and end > start:
            return _try_loads(raw[start:end])
        return {"raw_parsed": raw}
