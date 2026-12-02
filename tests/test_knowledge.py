"""Knowledge base: where taught facts land, what gets overwritten, what reaches the prompt."""

from pathlib import Path
from unittest.mock import MagicMock

from conftest import FakeDb, make_tool
from test_conversation import _make_auth, _make_handler

from backend.brain.dynamic.classify_teaching import ClassifyTeaching
from backend.infrastructure.memory.retriever import KnowledgeRetriever
from backend.infrastructure.repositories.postgres.knowledge_repo import KnowledgeRepo, clean_domain


class FakeEmbed:
    def embed_one(self, text: str) -> list[float]:
        return [0.1]


class FakeCursor:
    """Records SQL; returns the canned rows."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.sql = ""
        self.params = ()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        self.sql, self.params = sql, params

    def fetchall(self):
        return self.rows


def _repo(rows=()):
    repo = KnowledgeRepo()
    cursor = FakeCursor(rows)
    repo._cursor = lambda: cursor
    return repo, cursor


def _retriever(duplicate_id=None):
    db = MagicMock()
    db.find_duplicate.return_value = duplicate_id
    db.save_knowledge_entry.return_value = "new-id"
    return KnowledgeRetriever(db=db, embed=FakeEmbed()), db


# ── Dedup ────────────────────────────────────────────────────────────


def test_duplicate_is_looked_up_within_same_owner_and_visibility():
    retriever, db = _retriever()

    retriever.store("fact", "general", "admin_teach", user_id="u1", visibility="user")

    db.find_duplicate.assert_called_once_with(
        [0.1], domain="general", visibility="user", user_id="u1", environment_id=None,
    )


def test_duplicate_is_kept_inactive_not_overwritten():
    retriever, db = _retriever(duplicate_id="old-id")

    entry_id = retriever.store_teaching("fact", domain="general")

    assert entry_id == "new-id"
    db.deactivate_knowledge.assert_called_once_with("old-id")
    db.update_knowledge_entry.assert_not_called()


def test_meta_teaching_is_deduplicated_too():
    retriever, db = _retriever(duplicate_id="old-id")

    retriever.store_teaching("rule", domain="tech_support", tier="meta")

    db.deactivate_knowledge.assert_called_once_with("old-id")


def test_same_source_url_refreshes_entry_in_place():
    retriever, db = _retriever()
    db.find_by_source_url.return_value = {"id": "digest-id"}

    entry_id = retriever.store("digest", "competitors", "tg", source_url="tg://x/digest/1")

    assert entry_id == "digest-id"
    db.update_knowledge_entry.assert_called_once_with("digest-id", "digest", [0.1])
    db.save_knowledge_entry.assert_not_called()


def test_find_duplicate_filters_by_owner_and_threshold():
    row = ("id-1", "specific", "general", "", "text", "admin_teach", 0.95)
    repo, cursor = _repo([row])

    found = repo.find_duplicate([0.1], domain="general", visibility="user",
                                user_id="u1", environment_id=None)

    assert found == "id-1"
    assert "visibility = %s" in cursor.sql
    assert "user_id IS NOT DISTINCT FROM %s" in cursor.sql
    assert cursor.params[1:5] == ("general", "user", "u1", None)


def test_find_duplicate_ignores_merely_similar_entry():
    row = ("id-1", "specific", "general", "", "text", "admin_teach", 0.85)
    repo, _ = _repo([row])

    assert repo.find_duplicate([0.1], domain="general", visibility="public",
                               user_id=None, environment_id=None) is None


# ── Retrieval ────────────────────────────────────────────────────────


def test_search_without_domain_skips_digests():
    repo, cursor = _repo()

    repo.search_knowledge([0.1])

    assert "domain <> %s" in cursor.sql
    assert "competitors" in cursor.params


def test_search_with_domain_reaches_digests():
    repo, cursor = _repo()

    repo.search_knowledge([0.1], domain="competitors")

    assert "domain = %s" in cursor.sql
    assert "competitors" in cursor.params


def test_retrieved_entries_are_logged_with_id_and_similarity(fake_llm):
    retriever = MagicMock()
    retriever.get_context.return_value = ""
    retriever.get_user_context.return_value = ""
    retriever.format.return_value = "fact"
    retriever.search.return_value = [
        {"id": "k1", "domain": "tech_support", "content": "fact", "similarity": 0.71234},
    ]
    db = FakeDb()
    handle = _make_handler(fake_llm, db=db, retriever=retriever)

    handle("hello", _make_auth(tools=[make_tool("search", conversational=True)]))

    logged = next(log for log in db.run_logs if log["type"] == "input")
    assert logged["content"]["knowledge"] == [
        {"id": "k1", "domain": "tech_support", "similarity": 0.712},
    ]


def test_embed_missing_fills_entries_rewritten_by_migration():
    retriever, db = _retriever()
    db.list_unembedded.return_value = [{"id": "a", "content": "xx"}, {"id": "b", "content": "yyy"}]

    assert retriever.embed_missing() == 0
    db.set_embedding.assert_any_call("a", [0.1])
    db.set_embedding.assert_any_call("b", [0.1])


def test_one_failed_embedding_does_not_stop_the_rest():
    retriever, db = _retriever()
    db.list_unembedded.return_value = [{"id": "a", "content": "xx"}, {"id": "b", "content": "yyy"}]
    retriever._embed = MagicMock()
    retriever._embed.embed_one.side_effect = [RuntimeError("402 payment required"), [0.2]]

    assert retriever.embed_missing() == 1
    db.set_embedding.assert_called_once_with("b", [0.2])


def test_failing_embedding_service_does_not_break_startup_and_is_retried():
    retriever, db = _retriever()
    db.list_unembedded.side_effect = [
        RuntimeError("db hiccup"),
        [{"id": "a", "content": "xx"}],  # embedding fails
        [{"id": "a", "content": "xx"}],  # embedding works
    ]
    retriever._embed = MagicMock()
    retriever._embed.embed_one.side_effect = [RuntimeError("429"), [0.3]]

    thread = retriever.embed_missing_in_background(retry_seconds=0)  # must not raise
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert thread.daemon
    db.set_embedding.assert_called_once_with("a", [0.3])


def test_create_brain_embeds_in_background_only():
    wiring = (Path(__file__).parent.parent / "src" / "backend" / "wiring.py").read_text()

    assert "retriever.embed_missing_in_background()" in wiring
    assert "retriever.embed_missing()" not in wiring


# ── Classification ───────────────────────────────────────────────────


def _classifier(fake_llm):
    db = MagicMock()
    db.search_knowledge.return_value = []
    db.list_domains.return_value = [
        {"name": "republic_db", "description": "Таблицы базы Republic"},
        {"name": "ukraine_war_coverage", "description": ""},
    ]
    return ClassifyTeaching(fake_llm, db, FakeEmbed()), db


def test_classifier_is_offered_only_described_domains(fake_llm):
    classifier, _ = _classifier(fake_llm)

    context = classifier._build_context("в posts есть колонка status", {})

    assert context["DOMAINS"] == "- **republic_db** — Таблицы базы Republic"


def test_classifier_prompt_sends_table_facts_to_db_domains(fake_llm):
    classifier, _ = _classifier(fake_llm)
    fake_llm.call = MagicMock(return_value={"domain": "republic_db"})

    result = classifier.run("в posts есть колонка status", {})

    prompt = fake_llm.call.call_args.args[0]
    assert "republic_db, redefine_db или agent_db" in prompt
    assert result["domain"] == "republic_db"


def test_glued_domain_falls_back_to_general(fake_llm):
    classifier, db = _classifier(fake_llm)
    fake_llm.enqueue({"domain": "economy_russia, political_repression_russia"})

    result = classifier.run("текст", {})

    assert result["domain"] == "general"
    db.get_or_create_domain.assert_called_once_with("general")


def test_clean_domain():
    assert clean_domain("redefine_db") == "redefine_db"
    assert clean_domain("media, media_ethics") == "general"
    assert clean_domain("Новый домен") == "general"
