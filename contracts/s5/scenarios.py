"""S5 共用同一套 FM-001 模拟 HTTP 读端口，完全隔离现场地址和账号。"""

import asyncio
from dataclasses import replace
from datetime import date
from unittest.mock import patch

import httpx

from backend.modules.bacs.core import CoreReader
from backend.modules.bacs.fixtures import DEMO_ACCESS, FixtureReader
from backend.modules.bacs.queries import Alarms, ByDevice, PartDetails, QUERIES
from backend.modules.manufacturing import single_agent
from backend.modules.manufacturing.dialogue import prepare_turn
from backend.modules.manufacturing.service import RunService
from backend.modules.tools.setup import FactoryToolRegistry
from contracts.s4.verify import QUESTIONS


CASES = {
    "U1": "completed", "U2": "completed", "U3": "completed",
    "alarm-error": "partial", "alarm-timeout": "partial", "conflict": "failed",
    "previous-error": "partial", "deny-details": "partial",
    "retry-budget": "budget_exhausted", "cancel-retry": "cancelled",
}
PATHS = {"/sample-api" + q.path: q for q in QUERIES}


def inputs(case):
    idx = 0 if case == "U1" else 2 if case in {"U3", "deny-details"} else 1
    question = QUESTIONS[idx][1]
    history = [] if idx != 1 else [
        {"role": "user", "content": QUESTIONS[0][1]}, {"role": "assistant", "content": "已完成查询"},
    ]
    plan, context = prepare_turn(history, question, today=date(2026, 6, 3), calendar=FixtureReader().calendar)
    return question, plan, context


class FixtureAPI:
    def __init__(self, case):
        self.case = case
        self.queries = []
        self.retry_entered = asyncio.Event()
        self.retry_exited = asyncio.Event()
        self.denied = DEMO_ACCESS.model_copy(update={"full_parts": frozenset({"DEMO-OTHER"})})
        access = self.denied if case == "deny-details" else DEMO_ACCESS
        self.reader = CoreReader("http://127.0.0.1:12345", access, mode="integration",
                                 transport=httpx.MockTransport(self.handle))

    async def handle(self, request):
        assert request.method == "GET" and request.url.host == "127.0.0.1"
        path = request.url.path
        if path.startswith("/sample-api/units/"):
            assert path == "/sample-api/units/DEMO-P07/details" and not request.url.params
            query = PartDetails(identNo="DEMO-P07")
        else:
            query = PATHS[path].model_validate_strings(dict(request.url.params))
        self.queries.append(query)
        if isinstance(query, Alarms):
            if self.case == "cancel-retry" and self.queries.count(query) == 2:
                self.retry_entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    self.retry_exited.set()
            if self.case in {"alarm-timeout", "retry-budget", "cancel-retry"}:
                raise httpx.ReadTimeout("synthetic")
        if self.case == "previous-error" and isinstance(query, ByDevice) and query.date == "2026-06-01":
            return httpx.Response(200, json={"code": 500})
        fault = self.case if self.case in {"conflict", "alarm-error"} else None
        # 三组均异步读相同的合成文件，不在计时路径加入人造延时。
        fixture = await asyncio.to_thread(FixtureReader, fault=fault)
        return httpx.Response(200, headers={"Content-Type": "application/json"}, content=await fixture._fetch(query))


async def exercise(analyst, case):
    api = FixtureAPI(case)
    owner = RunService(FactoryToolRegistry.for_reader(api.reader))
    limits = single_agent.LIMITS
    if case == "retry-budget":
        limits = replace(limits, max_tool_attempts=5)
    other = None
    try:
        with patch.object(single_agent, "LIMITS", limits):
            run = analyst.submit(owner, "first", *inputs(case))
            if case == "cancel-retry":
                await asyncio.wait_for(api.retry_entered.wait(), 5)
                other = analyst.submit(owner, "other", *inputs("U1"))
                assert await asyncio.wait_for(owner.cancel(run.run_id), 5)
                stopped = run.events
                await asyncio.wait_for(other.wait(), 5)
                assert api.retry_exited.is_set() and other.state == "completed" and "1500 件" in other.outputs["main"]
                assert run.events == stopped and not await owner.cancel(run.run_id)
            await run.wait()
        assert not owner.manager.running_tasks and not owner.manager.tasks
        assert not run.tokens_reserved and not run._reserved_attempts and not run._reserved_models
        assert run.events[-1]["kind"] == "terminal" and sum(e["kind"] == "terminal" for e in run.events) == 1
        return run, api.queries, other
    finally:
        await owner.aclose()
