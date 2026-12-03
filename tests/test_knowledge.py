"""Knowledge base: where taught facts land, what gets overwritten, what reaches the prompt."""

from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from conftest import FakeDb, make_tool
from test_conversation import _make_auth, _make_handler

from backend import config
from backend.brain.dynamic.classify_teaching import ClassifyTeaching
from backend.brain.dynamic.tech_support import TechSupport
from backend.brain.tool import ToolContext
from backend.brain.tools.search import make_search_tool
from backend.brain.tools.teach import make_teach_tool
from backend.infrastructure.gateways import embedding_gateway
from backend.infrastructure.gateways.embedding_gateway import MemoryUnavailableError
from backend.infrastructure.memory.memory_service import MemoryService
from backend.infrastructure.memory.prices import subscription_prices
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


# ── Live prices ──────────────────────────────────────────────────────


class FakeRedefine:
    def __init__(self, rows=None, error=None):
        self.rows, self.error, self.queries = rows or [], error, []

    def execute(self, sql, params=()):
        self.queries.append(sql)
        if self.error:
            raise self.error
        return self.rows


NEXT_MONTH = (date.today() + timedelta(days=30)).isoformat()

ACTIVE_PRICES = [
    {"type": "YEAR", "currency": "RUB", "value": "25000.00"},
    {"type": "MONTH", "currency": "EUR", "value": "20.00"},
    {"type": "MONTH", "currency": "RUB", "value": "2500.00"},
    {"type": "YEAR", "currency": "EUR", "value": "150.00"},
]


def test_prices_are_read_from_active_redefine_prices():
    redefine = FakeRedefine(ACTIVE_PRICES)

    assert subscription_prices(redefine) == (
        "- месяц: 20 € или 2625 ₽ (2500 ₽ + 5% НДС)\n"
        "- год: 150 € или 26250 ₽ (25000 ₽ + 5% НДС)"
    )
    assert "status = 'ACTIVE'" in redefine.queries[0]


def test_weekly_price_is_listed_only_while_the_plan_is_on_sale():
    on_sale = FakeRedefine([*ACTIVE_PRICES, {"type": "WEEK", "currency": "EUR", "value": "10.00"}])

    assert subscription_prices(on_sale).startswith("- неделя: 10 €\n")
    assert "type <> 'WEEK' OR (SELECT is_enabled FROM feature_flag WHERE key = 'show-weekly-plan')" \
        in on_sale.queries[0]


def test_prices_are_never_guessed_without_redefine():
    assert "не называй" in subscription_prices(None)
    assert "не называй" in subscription_prices(FakeRedefine(error=RuntimeError("tunnel down")))


def test_price_placeholder_in_knowledge_is_filled_with_live_prices():
    db = MagicMock()
    db.get_knowledge_by_domain.return_value = [
        {"title": "", "content": "Цены на подписку:\n{{SUBSCRIPTION_PRICES}}"},
    ]
    retriever = KnowledgeRetriever(db=db, embed=FakeEmbed(), redefine=FakeRedefine(ACTIVE_PRICES))

    text = retriever.retrieve_full_domain("tech_support")

    assert "- месяц: 20 € или 2625 ₽" in text
    assert "{{" not in text


def test_knowledge_without_price_placeholder_does_not_query_redefine():
    db = MagicMock()
    db.get_knowledge_by_tier.return_value = [{"title": "", "content": "Republic — медиа"}]
    redefine = FakeRedefine(ACTIVE_PRICES)

    KnowledgeRetriever(db=db, embed=FakeEmbed(), redefine=redefine).get_core()

    assert redefine.queries == []


# ── Temporary knowledge ──────────────────────────────────────────────


def test_announcement_is_stored_with_expiry(fake_llm):
    classifier, _ = _classifier(fake_llm)
    fake_llm.enqueue({"content": "Скоро выйдет приложение"})  # extract
    fake_llm.enqueue({"domain": "internal_releases", "tier": "specific",
                      "visibility": "role:editor", "expires_at": NEXT_MONTH})
    memory = MagicMock()
    memory.teach.return_value = "id-1"
    teach = make_teach_tool(classifier, memory, fake_llm)

    teach.fn({"text": "запомни: скоро выйдет приложение"}, MagicMock())

    memory.teach.assert_called_once_with(
        "Скоро выйдет приложение", "internal_releases", "specific",
        visibility="role:editor", expires_at=NEXT_MONTH,
    )


def test_permanent_fact_has_no_expiry(fake_llm):
    classifier, _ = _classifier(fake_llm)
    fake_llm.enqueue({"domain": "general", "expires_at": None})

    assert classifier.run("Republic основан в 2009 году", {})["expires_at"] is None


def test_expired_entries_are_left_out_of_full_domain_and_meta_loads():
    repo, cursor = _repo()

    repo.get_knowledge_by_domain("internal_releases")

    assert "expires_at IS NULL OR expires_at > NOW()" in cursor.sql


def test_malformed_expiry_means_no_expiry(fake_llm):
    classifier, _ = _classifier(fake_llm)
    fake_llm.enqueue({"domain": "general", "expires_at": "через месяц"})

    assert classifier.run("скоро выйдет приложение", {})["expires_at"] is None


def test_expiry_not_after_today_is_dropped(fake_llm):
    classifier, _ = _classifier(fake_llm)
    fake_llm.enqueue({"domain": "general", "expires_at": date.today().isoformat()})
    fake_llm.enqueue({"domain": "general", "expires_at": "2026-03-19"})

    assert classifier.run("акция до конца дня", {})["expires_at"] is None
    assert classifier.run("тезисы выйдут 19 марта", {})["expires_at"] is None


def test_classifier_prompt_names_today(fake_llm):
    classifier, _ = _classifier(fake_llm)
    fake_llm.call = MagicMock(return_value={"domain": "general"})

    classifier.run("скоро выйдет приложение", {})

    assert f"Сегодня {date.today().isoformat()}." in fake_llm.call.call_args.args[0]


# ── Mobile apps are not active ───────────────────────────────────────


def test_product_knowledge_does_not_present_apps_as_a_way_to_subscribe():
    backend = Path(__file__).parent.parent / "src" / "backend"
    migration = (backend / "infrastructure/repositories/postgres/migrations/015_fresh_product_knowledge.sql").read_text()
    prompt = (backend / "templates/email/support-agent.md").read_text()

    assert "Мобильных приложений Republic (iOS, Android) сейчас нет" in migration
    assert "в iOS-приложении (" not in migration and "In-App Purchase" not in migration
    assert "мобильных приложений нет" in prompt


# ── Embedding service is down (REP-93) ───────────────────────────────


class BrokenEmbed:
    def embed_one(self, text: str) -> list[float]:
        raise RuntimeError("402 payment required")


def _retriever_without_embeddings():
    db = MagicMock()
    db.get_user.return_value = None
    db.get_knowledge_by_tier.return_value = [{"title": "", "content": "Republic — медиа"}]
    db.get_visible_meta.return_value = []
    db.get_domain_context.return_value = [{"title": "", "content": "Отвечай вежливо"}]
    return KnowledgeRetriever(db=db, embed=BrokenEmbed()), db


def test_bot_still_answers_when_embeddings_are_down(fake_llm, caplog):
    retriever, db = _retriever_without_embeddings()
    fake_llm.enqueue_tool_response("ответ без памяти", None)
    handle = _make_handler(fake_llm, retriever=retriever)

    with caplog.at_level("WARNING"):
        result = handle("сколько стоит подписка?", _make_auth(tools=[]))

    assert result["reply"] == "ответ без памяти"
    db.search_knowledge.assert_not_called()
    assert "Embeddings unavailable" in caplog.text
    assert "402 payment required" in caplog.text


def test_search_without_embeddings_is_empty_and_core_knowledge_stays():
    retriever, _ = _retriever_without_embeddings()

    assert retriever.search("вопрос") == []
    assert retriever.retrieve("вопрос", domain="tech_support", limit=5) == ""
    assert "Republic — медиа" in retriever.get_context()


def test_tech_support_drafts_reply_from_domain_knowledge_without_vector_search(fake_llm):
    retriever, db = _retriever_without_embeddings()
    fake_llm.enqueue({"reply": "Здравствуйте!", "can_answer": True})
    support = TechSupport(fake_llm, retriever, MagicMock(), user_lookup=MagicMock())

    draft = support._draft_reply("не могу войти", "", "")

    assert draft["reply"] == "Здравствуйте!"
    db.get_domain_context.assert_called_once_with("tech_support")
    db.search_knowledge.assert_not_called()


def test_recall_without_embeddings_says_search_is_unavailable():
    memory = MemoryService(db=MagicMock(), embed=BrokenEmbed())

    with pytest.raises(MemoryUnavailableError, match="Поиск по памяти временно недоступен"):
        memory.recall("вопрос")


def test_search_tool_warns_the_model_instead_of_plain_empty_results():
    retriever, _ = _retriever_without_embeddings()
    ctx = ToolContext(env={"name": "test"}, user={"id": "u1", "role": "admin"})

    result = make_search_tool(retriever).fn({"query": "вопрос"}, ctx)

    assert result["results"] == ""
    assert "Поиск по памяти временно недоступен" in result["warning"]


def test_search_tool_has_no_warning_when_search_ran_and_found_nothing():
    retriever, db = _retriever()
    db.search_knowledge.return_value = []
    ctx = ToolContext(env={"name": "test"}, user={"id": "u1", "role": "admin"})

    assert make_search_tool(retriever).fn({"query": "вопрос"}, ctx) == {"results": ""}


def test_writing_to_memory_without_embeddings_is_refused_explicitly():
    retriever, db = _retriever_without_embeddings()
    memory = MemoryService(db=db, embed=BrokenEmbed(), retriever=retriever)

    for write in (
        lambda: memory.remember("факт", "general"),
        lambda: memory.teach("факт", "general", "specific"),
        lambda: memory.update_entry("id-1", "факт"),
    ):
        with pytest.raises(MemoryUnavailableError, match="Память временно недоступна"):
            write()
    db.save_knowledge_entry.assert_not_called()
    db.update_knowledge_entry.assert_not_called()


def test_teach_tool_says_memory_is_unavailable(fake_llm):
    retriever, db = _retriever_without_embeddings()
    db.list_domains.return_value = []
    fake_llm.enqueue({"content": "Скоро выйдет приложение"})  # extract
    fake_llm.enqueue({"domain": "general", "tier": "specific"})  # classified without similar examples
    classifier = ClassifyTeaching(fake_llm, db, BrokenEmbed())
    memory = MemoryService(db=db, embed=BrokenEmbed(), retriever=retriever)
    teach = make_teach_tool(classifier, memory, fake_llm)

    result = teach.fn({"text": "запомни: скоро выйдет приложение"}, MagicMock())

    assert "Память временно недоступна" in result["error"]
    assert result["text"] == result["error"]
    assert "confirmation" not in result


def test_embedding_client_is_created_once_with_timeout(monkeypatch):
    created = []

    class FakeClient:
        def __init__(self, **kwargs):
            created.append(kwargs)
            self.models = MagicMock()
            self.models.embed_content.return_value = MagicMock(embeddings=[MagicMock(values=[0.5])])

    monkeypatch.setattr(embedding_gateway.genai, "Client", FakeClient)
    gateway = embedding_gateway.EmbeddingGateway(timeout_seconds=7)

    assert gateway.embed_one("a") == [0.5]
    assert gateway.embed_one("b") == [0.5]
    assert len(created) == 1
    assert created[0]["http_options"].timeout == 7000


def _gateway_with_failing_service(monkeypatch, pause_seconds):
    models = MagicMock()
    models.embed_content.side_effect = RuntimeError("402 payment required")
    monkeypatch.setattr(embedding_gateway.genai, "Client", lambda **_: MagicMock(models=models))
    return embedding_gateway.EmbeddingGateway(pause_seconds=pause_seconds), models


def test_failed_embedding_service_is_not_called_again_during_the_pause(monkeypatch):
    gateway, models = _gateway_with_failing_service(monkeypatch, pause_seconds=60)

    with pytest.raises(RuntimeError):
        gateway.embed_one("a")
    with pytest.raises(embedding_gateway.EmbeddingPausedError):
        gateway.embed_one("b")

    assert models.embed_content.call_count == 1
    assert embedding_gateway.embed_or_none(gateway, "c", "test") is None
    with pytest.raises(MemoryUnavailableError):
        embedding_gateway.embed_for_write(gateway, "d")
    assert models.embed_content.call_count == 1


def test_embedding_service_is_tried_again_after_the_pause(monkeypatch):
    gateway, models = _gateway_with_failing_service(monkeypatch, pause_seconds=0)

    with pytest.raises(RuntimeError):
        gateway.embed_one("a")
    models.embed_content.side_effect = None
    models.embed_content.return_value = MagicMock(embeddings=[MagicMock(values=[0.5])])

    assert gateway.embed_one("b") == [0.5]


@pytest.mark.parametrize("raw", ["0", "-3", "abc", "nan", "inf"])
def test_bad_embedding_timeout_falls_back_to_default(monkeypatch, caplog, raw):
    monkeypatch.setenv("EMBEDDING_TIMEOUT_SECONDS", raw)

    with caplog.at_level("WARNING"):
        assert config._positive_seconds("EMBEDDING_TIMEOUT_SECONDS", 5) == 5

    assert "EMBEDDING_TIMEOUT_SECONDS" in caplog.text


def test_embedding_timeout_is_five_seconds_unless_set(monkeypatch):
    monkeypatch.delenv("EMBEDDING_TIMEOUT_SECONDS", raising=False)
    assert config._positive_seconds("EMBEDDING_TIMEOUT_SECONDS", 5) == 5

    monkeypatch.setenv("EMBEDDING_TIMEOUT_SECONDS", "2.5")
    assert config._positive_seconds("EMBEDDING_TIMEOUT_SECONDS", 5) == 2.5
