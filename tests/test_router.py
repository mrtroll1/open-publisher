"""Router — does it classify NL to the right tool (or conversation)?"""

from unittest.mock import MagicMock, patch

from conftest import FakeLLM, make_tool

from backend.brain import Brain
from backend.brain.authorizer import AuthContext
from backend.brain.router import Router
from backend.brain.tool import Tool, ToolContext
from backend.brain.tools.contractors import make_contractors_tool


def _make_router(llm_response: dict):
    llm = FakeLLM()
    llm.enqueue(llm_response)
    return Router(llm)


# ── Classification ──────────────────────────────────────────────────


def test_routes_to_matching_tool():
    tool = make_tool("health")
    router = _make_router({"command": "health"})

    result = router.route("run health check", [tool])

    assert result.tool is tool


def test_conversation_keyword_returns_none():
    tool = make_tool("health")
    router = _make_router({"command": "conversation"})

    result = router.route("how are you?", [tool])

    assert result is None


def test_unknown_tool_name_returns_none():
    tool = make_tool("health")
    router = _make_router({"command": "nonexistent"})

    result = router.route("do something weird", [tool])

    assert result is None


# ── Filtering ────────────────────────────────────────────────────────


def test_non_routable_tools_filtered_out():
    routable = make_tool("health", nl_routable=True)
    non_routable = make_tool("invoice", nl_routable=False)
    router = _make_router({"command": "invoice"})

    result = router.route("generate invoice", [routable, non_routable])

    # Even though LLM said "invoice", it was filtered out
    assert result is None


def test_empty_tools_returns_none_without_calling_llm():
    llm = FakeLLM()
    # Don't enqueue anything — if the LLM is called, it'll return a default
    router = Router(llm)

    result = router.route("hello", [])

    assert result is None


def test_all_non_routable_returns_none():
    non_routable = make_tool("db", nl_routable=False)
    llm = FakeLLM()
    router = Router(llm)

    result = router.route("query the database", [non_routable])

    assert result is None


# ── Arguments ────────────────────────────────────────────────────────


def _structured_tool():
    return Tool(
        name="contractors",
        description="Контрагенты",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["lookup", "get_rate"], "description": "Действие"},
                "name": {"type": "string", "description": "Имя контрагента"},
            },
            "required": ["action"],
        },
        fn=lambda args, ctx: args,
    )


def _text_tool():
    return Tool(
        name="search",
        description="Поиск",
        parameters={"type": "object", "properties": {
            "query": {"type": "string", "description": "Запрос"},
            "domain": {"type": "string", "description": "Домен"},
        }, "required": ["query"]},
        fn=lambda args, ctx: args,
        nl_param="query",
    )


def test_classifier_args_reach_structured_tool():
    router = _make_router({"command": "contractors", "args": {"action": "lookup", "name": "Иванов"}})

    route = router.route("найди подрядчика Иванова", [_structured_tool()])

    assert route.args == {"action": "lookup", "name": "Иванов"}


def test_undeclared_and_empty_args_are_dropped():
    router = _make_router({"command": "contractors",
                           "args": {"action": "lookup", "name": "", "eur": None, "made_up": 1}})

    route = router.route("найди подрядчика", [_structured_tool()])

    assert route.args == {"action": "lookup"}


def test_missing_required_arg_goes_to_conversation():
    router = _make_router({"command": "contractors", "args": ""})

    assert router.route("что там с подрядчиками", [_structured_tool()]) is None


def test_text_tool_gets_the_user_text_not_classifier_args():
    router = _make_router({"command": "search", "args": {"query": "paraphrase", "domain": "x"}})

    route = router.route("найди информацию про подписки", [_text_tool()])

    assert route.args == {"query": "найди информацию про подписки"}


def test_tool_without_parameters_gets_no_args():
    tool = Tool(name="health", description="Здоровье",
                parameters={"type": "object", "properties": {}}, fn=lambda args, ctx: args)
    router = _make_router({"command": "health", "args": {}})

    assert router.route("сайт лежит", [tool]).args == {}


def test_prompt_lists_arguments_only_for_structured_tools():
    commands = Router(FakeLLM())._build_context("x", {"tools": [_structured_tool(), _text_tool()]})["COMMANDS"]

    assert "`action` (lookup | get_rate, обязательный) -- Действие" in commands
    assert "`name` (string) -- Имя контрагента" in commands
    assert "`query`" not in commands


@patch("backend.brain.tools.contractors.load_all_contractors", return_value=[])
@patch("backend.brain.tools.contractors.fuzzy_find")
def test_nl_contractor_lookup_end_to_end(mock_fuzzy, *_):
    contractor = MagicMock(id="c1", display_name="Иван Иванов", is_stub=True)
    mock_fuzzy.return_value = [(contractor, 0.9)]
    tool = make_contractors_tool()
    ctx = ToolContext(env={"name": "main"}, user={"id": "u1", "role": "admin"})
    auth = AuthContext(ctx=ctx, tools=[tool], env_name="main", role="admin")
    router = _make_router({"command": "contractors", "args": {"action": "lookup", "name": "Иванов"}})
    brain = Brain(MagicMock(authorize=lambda env_id, user_id: auth), router)

    result = brain.process("найди подрядчика Иванова", "env1", "u1")

    assert mock_fuzzy.call_args.args[0] == "Иванов"
    assert result["contractors"][0]["name"] == "Иван Иванов"
