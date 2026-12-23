"""独立进程探针。由 lifespan 关闭服务，退出前直接检查仍存活的任务。"""

import asyncio
import os
import secrets
from pathlib import Path

from backend.app import create_app
from backend.modules.agent.loop import AgentLoop
from backend.modules.providers.base import StreamChunk


async def probe(mode):
    started = asyncio.Event()
    cleaned = asyncio.Event()

    class Provider:
        async def chat_stream(self, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
                yield StreamChunk(content="unreachable")
            finally:
                await asyncio.sleep(0)
                cleaned.set()

    app = create_app(mode)
    async with app.router.lifespan_context(app):
        service = app.state.run_service
        template = AgentLoop(Provider(), Path.cwd(), None)
        a = service.submit(template, session_id="same", message="A")
        await asyncio.wait_for(started.wait(), timeout=3)
        b = service.submit(template, session_id="same", message="B")
        await asyncio.sleep(0)
        assert b.state == "queued"
    assert cleaned.is_set()
    assert a.state == b.state == "cancelled"
    assert not service.manager.running_tasks and not service.manager.tasks
    assert all(sum(e["kind"] == "terminal" for e in run.events) == 1 for run in (a, b))
    pending = asyncio.all_tasks() - {asyncio.current_task()}
    assert not pending, pending
    print(mode, a.state, b.state, "pending", len(pending))


if __name__ == "__main__":
    os.environ.update(
        FACTORYMIND_MODEL_MODE="replay", FACTORYMIND_CORE_USERS="101",
        FACTORYMIND_SERVICE_TOKEN=secrets.token_urlsafe(32),
        FACTORYMIND_CORE_URL="", FACTORYMIND_CORE_SCOPE="",
    )
    for name in ("demo", "integration"):
        asyncio.run(probe(name), debug=True)
