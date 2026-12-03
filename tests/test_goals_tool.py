"""Tests for the goals tool (make_goals_tool)."""

from datetime import UTC, datetime

from backend.brain.tool import ToolContext
from backend.brain.tools.goals import make_goals_tool


def _ctx():
    return ToolContext(env={"name": "main"}, user={"id": "u1", "role": "admin"})


def test_list_empty(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    result = tool.fn({"action": "list"}, _ctx())
    assert result == {"goals": []}


def test_create_and_list(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    created = tool.fn({"action": "create", "title": "New goal", "priority": 2}, _ctx())
    assert "goal" in created
    assert created["goal"]["title"] == "New goal"

    listed = tool.fn({"action": "list"}, _ctx())
    assert len(listed["goals"]) == 1
    assert listed["goals"][0]["id"] == created["goal"]["id"]


def test_create_missing_title(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    result = tool.fn({"action": "create"}, _ctx())
    assert "error" in result


def test_update_goal(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    created = tool.fn({"action": "create", "title": "G1"}, _ctx())
    goal_id = created["goal"]["id"]

    updated = tool.fn({"action": "update", "goal_id": goal_id, "status": "paused"}, _ctx())
    assert updated["updated"]["status"] == "paused"


def test_progress_action(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    created = tool.fn({"action": "create", "title": "G1"}, _ctx())
    goal_id = created["goal"]["id"]

    tool.fn({"action": "progress", "goal_id": goal_id, "note": "Step done"}, _ctx())

    status = tool.fn({"action": "status", "goal_id": goal_id}, _ctx())
    assert len(status["recent_progress"]) == 1
    assert status["recent_progress"][0]["note"] == "Step done"


def test_plan_action(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    created = tool.fn({"action": "create", "title": "Big goal"}, _ctx())
    goal_id = created["goal"]["id"]

    fake_llm.enqueue({"tasks": [{"title": "T1", "assigned_to": "user"}]})

    result = tool.fn({"action": "plan", "goal_id": goal_id}, _ctx())
    assert len(result["tasks_created"]) == 1
    assert result["tasks_created"][0]["title"] == "T1"
    assert result["tasks_created"][0]["goal_id"] == goal_id

    tasks = fake_db.list_tasks(goal_id=goal_id)
    assert len(tasks) == 1


def test_plan_creates_dependency_chain(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    created = tool.fn({"action": "create", "title": "Pipeline goal"}, _ctx())
    goal_id = created["goal"]["id"]

    fake_llm.enqueue({"tasks": [
        {"title": "Research", "assigned_to": "agent", "depends_on_index": None},
        {"title": "Review", "assigned_to": "user", "depends_on_index": 0},
        {"title": "Execute", "assigned_to": "agent", "depends_on_index": 1},
    ]})

    result = tool.fn({"action": "plan", "goal_id": goal_id}, _ctx())
    tasks = result["tasks_created"]
    assert len(tasks) == 3
    assert tasks[0]["depends_on"] is None
    assert tasks[1]["depends_on"] == tasks[0]["id"]
    assert tasks[2]["depends_on"] == tasks[1]["id"]


def test_launch_creates_and_plans(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    fake_llm.enqueue({"tasks": [
        {"title": "T1", "assigned_to": "agent", "depends_on_index": None},
        {"title": "T2", "assigned_to": "user", "depends_on_index": 0},
    ]})
    result = tool.fn({"action": "launch", "title": "New initiative", "description": "Do things"}, _ctx())
    assert "goal" in result
    assert len(result["tasks_created"]) == 2
    # First agent task activated
    first_task = fake_db.get_task(result["tasks_created"][0]["id"])
    assert first_task["status"] == "in_progress"


def test_launch_missing_title(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    result = tool.fn({"action": "launch"}, _ctx())
    assert "error" in result


# ── Text for a direct (router) call ─────────────────────────────────


def test_format_goal_list(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    assert tool.nl_format(tool.fn({"action": "list"}, _ctx())) == "Целей нет"

    fake_db.create_goal("Запустить рассылку", priority=1, deadline=datetime(2026, 12, 31, tzinfo=UTC))
    fake_db.create_goal("Обновить сайт", priority=2)

    assert tool.nl_format(tool.fn({"action": "list"}, _ctx())) == (
        "• Запустить рассылку — active, приоритет 1, до 2026-12-31\n"
        "• Обновить сайт — active, приоритет 2"
    )


def test_list_ignores_status_that_is_not_a_goal_status(fake_db, fake_llm):
    tool = make_goals_tool(fake_db, fake_llm)
    active = fake_db.create_goal("Активная")
    paused = fake_db.create_goal("На паузе")
    fake_db.update_goal(paused["id"], status="paused")

    def listed(status):
        return {g["id"] for g in tool.fn({"action": "list", "status": status}, _ctx())["goals"]}

    assert listed("paused") == {paused["id"]}
    assert listed("активные") == {active["id"], paused["id"]}
    assert listed(["active"]) == {active["id"], paused["id"]}
