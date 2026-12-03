from __future__ import annotations

from datetime import date

from backend.brain.base_genai import BaseGenAI
from backend.infrastructure.gateways.claude_gateway import ClaudeGateway
from backend.infrastructure.gateways.embedding_gateway import EmbeddingGateway, embed_or_none
from backend.infrastructure.repositories.postgres import DbGateway
from backend.infrastructure.repositories.postgres.knowledge_repo import clean_domain


def _expiry(value) -> str | None:
    """The LLM's date if it is a date in the future, else no expiry."""
    try:
        expires = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return expires.isoformat() if expires > date.today() else None


_SCHEMA = {
    "type": "object",
    "properties": {
        "domain": {"type": "string"},
        "tier": {"type": "string", "enum": ["core", "meta", "specific"]},
        "visibility": {"type": "string",
                           "enum": ["public", "environment", "role:editor", "role:admin", "user"]},
        "expires_at": {"type": ["string", "null"]},
    },
    "required": ["domain", "tier", "visibility", "expires_at"],
    "additionalProperties": False,
}


class ClassifyTeaching(BaseGenAI):
    SCHEMA = _SCHEMA

    def __init__(self, llm: ClaudeGateway, db: DbGateway, embed: EmbeddingGateway):
        super().__init__(llm)
        self._db = db
        self._embed = embed

    def _pick_template(self, _input: str, _context: dict) -> str:
        return "knowledge/classify-teaching.md"

    def _build_context(self, input: str, _context: dict) -> dict:
        embedding = embed_or_none(self._embed, input, "teaching classification")
        similar = self._db.search_knowledge(embedding, limit=5) if embedding else []
        examples = "\n".join(e["content"][:200] for e in similar) if similar else "(пусто)"

        # Only described domains are offered: the rest are one-off topics.
        domains = "\n".join(
            f"- **{d['name']}** — {d['description']}"
            for d in self._db.list_domains() if d["description"]
        )

        return {
            "TEXT": input,
            "EXAMPLES": examples,
            "DOMAINS": domains or "(пусто)",
            "TODAY": date.today().isoformat(),
        }

    def _parse_response(self, raw: dict) -> dict:
        domain = clean_domain(raw.get("domain", "general"))
        tier = raw.get("tier", "specific")
        visibility = raw.get("visibility", "public")
        self._db.get_or_create_domain(domain)
        return {"domain": domain, "tier": tier, "visibility": visibility,
                "expires_at": _expiry(raw.get("expires_at"))}
