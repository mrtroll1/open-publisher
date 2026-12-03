import logging
import threading
import time

from backend.config import SUBSCRIPTION_SERVICE_URL
from backend.infrastructure.gateways.embedding_gateway import EmbeddingGateway, embed_for_write, embed_or_none
from backend.infrastructure.memory.prices import subscription_prices
from backend.infrastructure.repositories.postgres import DbGateway

logger = logging.getLogger(__name__)

_PRICES = "{{SUBSCRIPTION_PRICES}}"


def _format_entries(entries: list[dict]) -> str:
    parts = []
    for e in entries:
        title = e.get("title", "")
        content = e["content"]
        if title:
            parts.append(f"## {title}\n{content}")
        else:
            parts.append(content)
    return "\n\n".join(parts)


class KnowledgeRetriever:

    def __init__(self, db: DbGateway | None = None, embed: EmbeddingGateway | None = None,
                 redefine=None):
        self._db = db or DbGateway()
        self._embed = embed or EmbeddingGateway()
        self._redefine = redefine  # read gateway to the Redefine DB: live prices

    def format(self, entries: list[dict]) -> str:
        """Entries as prompt text, with live values in place of placeholders."""
        text = _format_entries(entries).replace("{{SUBSCRIPTION_SERVICE_URL}}", SUBSCRIPTION_SERVICE_URL)
        if _PRICES in text:
            text = text.replace(_PRICES, subscription_prices(self._redefine))
        return text

    def get_core(self) -> str:
        entries = self._db.get_knowledge_by_tier("core")
        return self.format(entries)

    def get_context(self, *, role: str = "admin", user_id: str | None = None,
                    environment: str | None = None) -> str:
        """Core (always public) + meta entries visible to caller."""
        core = self._db.get_knowledge_by_tier("core")
        meta = self._db.get_visible_meta(role=role, user_id=user_id, environment=environment)
        return self.format(core + meta)

    def get_domain_context(self, domain: str) -> str:
        """Core (global) + meta (domain-wide) knowledge. For internal pipelines."""
        entries = self._db.get_domain_context(domain)
        return self.format(entries)

    def search(self, query: str, *, role: str = "admin", user_id: str | None = None,  # noqa: PLR0913
               environment: str | None = None, domain: str | None = None,
               limit: int = 5, min_similarity: float = 0.6) -> list[dict]:
        """Nothing is found while embeddings are down: core and meta knowledge still come from the DB."""
        return self.search_or_none(
            query, role=role, user_id=user_id, environment=environment,
            domain=domain, limit=limit, min_similarity=min_similarity,
        ) or []

    def search_or_none(self, query: str, *, role: str = "admin", user_id: str | None = None,  # noqa: PLR0913
                       environment: str | None = None, domain: str | None = None,
                       limit: int = 5, min_similarity: float = 0.6) -> list[dict] | None:
        """None when the search could not run, as opposed to an empty list when nothing matched."""
        embedding = embed_or_none(self._embed, query, "knowledge search")
        if embedding is None:
            return None
        entries = self._db.search_knowledge(
            embedding, role=role, user_id=user_id, environment=environment,
            domain=domain, limit=limit,
        )
        return [e for e in entries if e["similarity"] >= min_similarity]

    def retrieve(self, query: str, **filters) -> str:
        return self.format(self.search(query, **filters))

    def retrieve_full_domain(self, domain: str) -> str:
        entries = self._db.get_knowledge_by_domain(domain)
        return self.format(entries)

    def store(self, text: str, domain: str, source: str, *,  # noqa: PLR0913
              tier: str = "specific",
              user_id: str | None = None,
              source_url: str | None = None,
              expires_at=None,
              visibility: str = "public",
              environment_id: str | None = None,
              source_type: str = "",
              replace_duplicate: bool = True) -> str:
        embedding = embed_for_write(self._embed, text)
        by_url = self._db.find_by_source_url(source_url) if source_url else None
        if by_url:
            self._db.update_knowledge_entry(by_url["id"], text, embedding)
            return by_url["id"]
        duplicate_id = replace_duplicate and self._db.find_duplicate(
            embedding, domain=domain, visibility=visibility,
            user_id=user_id, environment_id=environment_id,
        )
        if duplicate_id:
            # The previous version stays in the table, inactive.
            self._db.deactivate_knowledge(duplicate_id)
        return self._db.save_knowledge_entry(
            tier=tier, domain=domain, title=text[:60].strip(),
            content=text, source=source, embedding=embedding, user_id=user_id,
            source_url=source_url, expires_at=expires_at,
            visibility=visibility, environment_id=environment_id, source_type=source_type,
        )

    def store_feedback(self, text: str, domain: str) -> str:
        return self.store(text, domain, "admin_feedback")

    def store_user_knowledge(self, user_id: str, text: str, domain: str = "general") -> str:
        return self.store(text, domain, "admin_teach", user_id=user_id, visibility="user")

    def store_teaching(self, text: str, domain: str = "general", tier: str = "specific",
                       visibility: str = "public", expires_at=None) -> str:
        return self.store(text, domain, "admin_teach", tier=tier, visibility=visibility,
                          expires_at=expires_at)

    def embed_missing(self) -> int:
        """Embed entries a migration wrote or rewrote (embedding IS NULL). Returns how many are left."""
        left = 0
        for entry in self._db.list_unembedded():
            try:
                self._db.set_embedding(entry["id"], self._embed.embed_one(entry["content"]))
            except Exception:
                logger.exception("Could not embed knowledge entry %s", entry["id"])
                left += 1
        return left

    def embed_missing_in_background(self, retry_seconds: float = 600) -> threading.Thread:
        """Startup never waits for the embedding service: retry until nothing is left."""
        def run():
            while True:
                try:
                    if not self.embed_missing():
                        return
                except Exception:
                    logger.exception("Could not list knowledge entries to embed")
                time.sleep(retry_seconds)

        thread = threading.Thread(target=run, daemon=True, name="embed-missing")
        thread.start()
        return thread

    def get_user_context(self, user_id: str) -> str:
        user = self._db.get_user(user_id)
        if not user:
            return ""
        entries = self._db.get_user_knowledge(user_id, limit=5)
        if not entries:
            return ""
        parts = []
        if user.get("name"):
            parts.append(f"## {user['name']}")
        parts.append(self.format(entries))
        return "\n\n".join(parts)
