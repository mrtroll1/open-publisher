"""Claude API gateway — thin JSON-returning LLM wrapper."""

from __future__ import annotations

import json
import re

import anthropic

from backend.config import ANTHROPIC_API_KEY, CLAUDE_MODEL_FAST, CLAUDE_MODEL_SMART

_MAX_TOKENS = 16000
_WEB_SEARCH_TOOL = {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}


class ClaudeGateway:
    """Wraps Claude Messages API calls. Returns parsed JSON or (text, tool_calls, message)."""

    def __init__(self, model: str = CLAUDE_MODEL_FAST):
        self._model = model
        self._client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    def _create(self, model: str, messages: list, **kwargs):
        return self._client.messages.create(
            model=model, max_tokens=_MAX_TOKENS, messages=messages, **kwargs,
        )

    @staticmethod
    def _text(response) -> str:
        return "".join(b.text for b in response.content if b.type == "text").strip()

    def search_web(self, query: str, model: str | None = None) -> str:
        """Search the web via Claude's server-side web search tool."""
        messages = [{"role": "user", "content": query}]
        response = self._create(model or CLAUDE_MODEL_SMART, messages, tools=[_WEB_SEARCH_TOOL])
        while response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            response = self._create(model or CLAUDE_MODEL_SMART, messages, tools=[_WEB_SEARCH_TOOL])
        return self._text(response)

    def call(self, prompt: str, model: str | None = None, timeout: float | None = None) -> dict:
        """Send a prompt and return parsed JSON from the response.

        `timeout` (seconds per attempt) is for background jobs that must not wait the SDK's ten minutes.
        """
        limits = {"timeout": timeout} if timeout else {}
        response = self._create(model or self._model, [{"role": "user", "content": prompt}], **limits)
        return self._extract_json(self._text(response))

    def call_with_tools(self, system_prompt: str, messages: list[dict],
                        tool_declarations: list[dict],
                        model: str | None = None) -> tuple[str | None, list[dict], dict]:
        """First call of a turn: `messages` is the dialogue so far, ending with the user's message."""
        response = self._create(
            model or self._model, messages,
            system=system_prompt, **self._tools_kwarg(tool_declarations),
        )
        return self._parse_tool_response(response)

    def continue_with_tool_results(self, history: list, tool_results: list[dict],  # noqa: PLR0913
                                   tool_declarations: list[dict],
                                   model: str | None = None,
                                   extra_instruction: str | None = None,
                                   system_prompt: str = "") -> tuple[str | None, list[dict], dict]:
        """Continue a conversation after tool execution. history[-1] is the assistant tool_use turn."""
        results_message = self.tool_results_message(history[-1], tool_results)
        if extra_instruction:
            results_message["content"].append({"type": "text", "text": extra_instruction})
        response = self._create(
            model or self._model, [*history, results_message],
            system=system_prompt, tools=self._tools(tool_declarations),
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
    def _tools_kwarg(cls, declarations: list[dict]) -> dict:
        """A chat without tools is a plain call: no empty tool list is sent."""
        return {"tools": cls._tools(declarations)} if declarations else {}

    @staticmethod
    def _tools(declarations: list[dict]) -> list[dict]:
        return [
            {"name": d["name"], "description": d["description"], "input_schema": d["parameters"]}
            for d in declarations
        ]

    @staticmethod
    def _parse_tool_response(response) -> tuple[str | None, list[dict], dict]:
        """Extract text and tool calls from a Claude response."""
        tool_calls = [
            {"name": b.name, "args": dict(b.input)}
            for b in response.content if b.type == "tool_use"
        ]
        text = ClaudeGateway._text(response) or None
        return text, tool_calls, {"role": "assistant", "content": response.content}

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
