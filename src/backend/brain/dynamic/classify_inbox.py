from __future__ import annotations

from backend.brain.base_genai import BaseGenAI
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway
from backend.infrastructure.memory.retriever import KnowledgeRetriever

_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["tech_support", "editorial", "ignore"]},
        "reason": {"type": "string"},
    },
    "required": ["category", "reason"],
    "additionalProperties": False,
}


class ClassifyInbox(BaseGenAI):
    SCHEMA = _SCHEMA

    def __init__(self, llm: ClaudeGateway, retriever: KnowledgeRetriever):
        super().__init__(llm)
        self._retriever = retriever

    def _pick_template(self, _input: str, _context: dict) -> str:
        return "email/inbox-classify.md"

    def _build_context(self, input: str, _context: dict) -> dict:
        core = self._retriever.get_core()
        return {
            "CORE_KNOWLEDGE": core,
            "EMAIL": input,
        }

    def _parse_response(self, raw: dict) -> dict:
        return {
            "category": raw.get("category", "ignore"),
            "reason": raw.get("reason", ""),
        }
