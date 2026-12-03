from __future__ import annotations

from backend.brain.prompt_loader import load_template
from backend.config import CLAUDE_MODEL_FAST
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway


class RecursionLimitError(Exception):
    pass


class BaseGenAI:
    MAX_DEPTH = 5
    SCHEMA: dict | None = None  # JSON schema of the answer: the API then guarantees its shape
    EFFORT = ""  # empty = the model's default

    def __init__(self, llm: ClaudeGateway):
        self._llm = llm
        self._model = CLAUDE_MODEL_FAST

    def run(self, input: str, context: dict, *, _depth: int = 0) -> dict:
        if _depth >= self.MAX_DEPTH:
            raise RecursionLimitError(f"Recursion depth {_depth} exceeds limit {self.MAX_DEPTH}")
        template = self._pick_template(input, context)
        built_context = self._build_context(input, context)
        prompt = load_template(template, built_context)
        raw = self._call_ai(prompt)
        return self._parse_response(raw)

    def _pick_template(self, input: str, context: dict) -> str:
        raise NotImplementedError

    def _build_context(self, input: str, context: dict) -> dict:
        raise NotImplementedError

    def _call_ai(self, prompt: str) -> dict:
        return self._llm.call(prompt, self._model, schema=self.SCHEMA, effort=self.EFFORT)

    def _parse_response(self, raw: dict) -> dict:
        raise NotImplementedError
