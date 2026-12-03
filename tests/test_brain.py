"""Brain — does routing dispatch correctly?"""

import pytest
from conftest import make_tool

from backend.brain import Brain, current_links
from backend.brain.authorizer import AuthContext
from backend.brain.router import Route
from backend.brain.tool import ToolContext, register_tool


def _make_auth(tools=None, role="admin"):
    ctx = ToolContext(env={"name": "main"}, user={"id": "u1", "role": role})
    return AuthContext(ctx=ctx, tools=tools or [], env_name="main", role=role)


def _make_brain(auth, router_returns=None, conversation_returns=None):
    class FakeAuthorizer:
        def authorize(self, env_id, user_id):
            return auth

    class FakeRouter:
        def route(self, input, tools, **kwargs):
            return router_returns

    def conversation_fn(input, auth, **kw):
        return conversation_returns or {"reply": "conversation"}
    return Brain(FakeAuthorizer(), FakeRouter(), conversation_fn)


# ── Routing decision ────────────────────────────────────────────────


def test_router_returns_tool_executes_it():
    tool = make_tool("greet", fn=lambda args, ctx: {"greeting": f"hello {args['name']}"})
    auth = _make_auth(tools=[tool])
    brain = _make_brain(auth, router_returns=Route(tool, {"name": "Ivanov"}))

    result = brain.process("say hi to Ivanov", "env1", "user1")

    assert result == {"greeting": "hello Ivanov"}


def test_router_returns_none_goes_to_conversation():
    auth = _make_auth()
    brain = _make_brain(auth, router_returns=None, conversation_returns={"reply": "thought about it"})

    result = brain.process("what is life", "env1", "user1")

    assert result == {"reply": "thought about it"}


# ── Slash commands ──────────────────────────────────────────────────


def test_process_command_bypasses_router():
    tool = make_tool("health", fn=lambda args, ctx: {"status": "ok"})
    register_tool(tool)
    auth = _make_auth(tools=[tool])

    # Router that would fail if called
    class FailRouter:
        def route(self, *a):
            raise AssertionError("Router should not be called for commands")

    class FakeAuthorizer:
        def authorize(self, env_id, user_id):
            return auth

    brain = Brain(FakeAuthorizer(), FailRouter())

    result = brain.process_command("health", "", "env1", "user1")

    assert result == {"status": "ok"}


def test_process_command_passes_args_as_input():
    received = {}

    def capture(args, ctx):
        received.update(args)
        return {"ok": True}

    tool = make_tool("teach", fn=capture)
    register_tool(tool)
    auth = _make_auth(tools=[tool])

    class FakeAuthorizer:
        def authorize(self, env_id, user_id):
            return auth

    brain = Brain(FakeAuthorizer(), None)

    brain.process_command("teach", "https://example.com/article", "env1", "user1")

    assert received["input"] == "https://example.com/article"


# ── republic.ru links → republicmag.io ──────────────────────────────


@pytest.mark.parametrize(("said", "sent"), [
    ("https://republic.ru/posts/118123", "https://republicmag.io/posts/118123"),
    ("http://republic.ru/posts/1", "http://republicmag.io/posts/1"),
    ("https://www.republic.ru/posts/1", "https://republicmag.io/posts/1"),
    ("www.republic.ru", "republicmag.io"),
    ("republic.ru/posts/1", "republicmag.io/posts/1"),
    ("[Статья](https://republic.ru/posts/109789)", "[Статья](https://republicmag.io/posts/109789)"),
    ("Читайте на https://Republic.ru.", "Читайте на https://republicmag.io."),
    ("[republic.ru](https://republic.ru/posts/1)", "[republicmag.io](https://republicmag.io/posts/1)"),
    ("[www.republic.ru](https://www.republic.ru)", "[republicmag.io](https://republicmag.io)"),
    ('<a href="https://republic.ru/posts/1">republic.ru</a>', '<a href="https://republicmag.io/posts/1">republicmag.io</a>'),
    ('<a href="https://www.republic.ru">www.republic.ru</a>', '<a href="https://republicmag.io">republicmag.io</a>'),
    ("1. https://republic.ru/posts/1\n2. https://republic.ru/posts/2",
     "1. https://republicmag.io/posts/1\n2. https://republicmag.io/posts/2"),
])
def test_old_domain_links_point_to_the_current_site(said, sent):
    assert current_links(said) == sent


@pytest.mark.parametrize("text", [
    "https://republicmag.io/posts/1",
    "Старый адрес (republic.ru) больше не работает.",
    "regarding the old republic.ru domain",
    "info@republic.ru",
    "https://old.republic.ru/posts/1",
    "https://republic.ru.com/posts/1",
    "https://notrepublic.ru/posts/1",
    "https://republic.run/x",
    "https://example.com/republic.ru/x",
    "[republic.ru](https://ru.wikipedia.org/wiki/Republic)",
    '<a href="https://example.com/history">republic.ru</a>',
    "раньше сайт назывался [republic.ru], теперь нет",
])
def test_other_addresses_and_plain_mentions_stay(text):
    assert current_links(text) == text


def test_conversation_reply_gets_current_links():
    brain = _make_brain(_make_auth(), conversation_returns={"reply": "https://republic.ru/posts/1", "run_id": "r1"})

    assert brain.process("что почитать", "env1", "user1") == {"reply": "https://republicmag.io/posts/1", "run_id": "r1"}


def test_tool_reply_gets_current_links_only_in_its_text():
    tool = make_tool("top", fn=lambda args, ctx: {"text": "https://republic.ru/posts/1", "url": "https://republic.ru/x"})
    brain = _make_brain(_make_auth(tools=[tool]), router_returns=Route(tool, {}))

    result = brain.process("топ", "env1", "user1")

    assert result == {"text": "https://republicmag.io/posts/1", "url": "https://republic.ru/x"}


def test_slash_command_reply_gets_current_links():
    tool = make_tool("top_cmd", fn=lambda args, ctx: {"text": "https://republic.ru/posts/1"})
    register_tool(tool)
    brain = _make_brain(_make_auth(tools=[tool]))

    assert brain.process_command("top_cmd", "", "env1", "user1") == {"text": "https://republicmag.io/posts/1"}


def test_formatted_tool_result_gets_current_links():
    tool = make_tool("top", fn=lambda args, ctx: {"posts": [1]})
    tool.nl_format = lambda result: "\n".join(f"https://republic.ru/posts/{p}" for p in result["posts"])
    brain = _make_brain(_make_auth(tools=[tool]), router_returns=Route(tool, {}))

    assert brain.process("топ", "env1", "user1") == {"text": "https://republicmag.io/posts/1"}


# ── Routed tool result as text ──────────────────────────────────────


def test_routed_tool_result_is_shown_as_text_when_tool_formats_it():
    tool = make_tool("goals", fn=lambda args, ctx: {"goals": ["a", "b"]})
    tool.nl_format = lambda result: ", ".join(result["goals"])
    brain = _make_brain(_make_auth(tools=[tool]), router_returns=Route(tool, {"action": "list"}))

    assert brain.process("какие у меня цели", "env1", "user1") == {"text": "a, b"}
