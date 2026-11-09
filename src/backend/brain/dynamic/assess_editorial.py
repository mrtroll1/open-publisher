from __future__ import annotations

from backend.brain.base_genai import BaseGenAI
from backend.config import CLAUDE_MODEL_SMART
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway
from backend.infrastructure.memory.retriever import KnowledgeRetriever


class AssessEditorial(BaseGenAI):

    def __init__(self, llm: ClaudeGateway, retriever: KnowledgeRetriever):
        super().__init__(llm)
        self._model = CLAUDE_MODEL_SMART
        self._retriever = retriever

    def _pick_template(self, _input: str, _context: dict) -> str:
        return "email/editorial-assess.md"

    def _build_context(self, input: str, _context: dict) -> dict:
        core = self._retriever.get_core()
        return {
            "CORE_KNOWLEDGE": core,
            "EMAIL": input,
        }

    def _parse_response(self, raw: dict) -> dict:
        return {
            "forward": raw.get("forward", False),
            "reply": raw.get("reply", ""),
        }
