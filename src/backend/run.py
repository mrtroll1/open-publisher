"""Backend API entry point with scheduled tasks."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

import uvicorn

from backend.api import app

logger = logging.getLogger(__name__)

GOAL_MONITOR_INTERVAL = int(os.getenv("GOAL_MONITOR_INTERVAL", ""))
KNOWLEDGE_WATCH_CHECK_SECONDS = 3600  # how often to look whether the weekly watch is due


async def _goal_monitor_loop():
    from backend.api import db, llm, retriever  # noqa: PLC0415
    from backend.brain.agent_executor import AgentTaskExecutor  # noqa: PLC0415
    from backend.brain.react import conversation_handler  # noqa: PLC0415
    from backend.commands.goal_monitor import GoalMonitor  # noqa: PLC0415
    from backend.commands.llm_spend import LlmSpendMonitor  # noqa: PLC0415

    conv_fn = conversation_handler(llm, db, retriever)
    executor = AgentTaskExecutor(conv_fn)
    monitor = GoalMonitor(db, llm, agent_executor=executor)
    spend = LlmSpendMonitor(db)
    while True:
        await asyncio.sleep(GOAL_MONITOR_INTERVAL)
        try:
            result = await asyncio.get_event_loop().run_in_executor(None, monitor.run)
            logger.info("GoalMonitor: %s", result)
        except Exception:
            logger.exception("GoalMonitor failed")
        try:
            await asyncio.get_event_loop().run_in_executor(None, spend.run)
        except Exception:
            logger.exception("LlmSpendMonitor failed")


async def _knowledge_watch_loop():
    """Its own task: reading two schemas over SSH and asking the model must not hold up GoalMonitor."""
    from backend.api import db, llm  # noqa: PLC0415
    from backend.commands.knowledge_watch import KnowledgeWatch  # noqa: PLC0415
    from backend.wiring import create_query_gateways  # noqa: PLC0415

    watch = KnowledgeWatch(db, llm, create_query_gateways)
    while True:
        try:
            found = await asyncio.get_event_loop().run_in_executor(None, watch.run_if_due)
            if found:
                logger.info("KnowledgeWatch: %s", found)
        except Exception:
            logger.exception("KnowledgeWatch failed")
        await asyncio.sleep(KNOWLEDGE_WATCH_CHECK_SECONDS)


@asynccontextmanager
async def lifespan(_app):
    """Start background tasks on API startup."""
    tasks = [
        asyncio.create_task(_goal_monitor_loop()),
        asyncio.create_task(_knowledge_watch_loop()),
    ]
    yield
    for t in tasks:
        t.cancel()


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    )
    # Patch the app lifespan before running
    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="0.0.0.0", port=8100)


if __name__ == "__main__":
    main()
