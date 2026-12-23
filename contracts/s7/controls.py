"""复用真实的 RunService、AgentLoop 与共享调度器，以事件同步竞态，禁止靠 sleep 猜测时序。"""

import asyncio
from pathlib import Path

from backend.modules.agent.loop import AgentLoop
from backend.modules.bacs.fixtures import FixtureReader, SAMPLE_SCOPE
from backend.modules.manufacturing.run import RunLimits
from backend.modules.manufacturing.service import Node, RunService
from backend.modules.providers.base import StreamChunk, ToolCall
from backend.modules.tools.setup import FactoryToolRegistry


class Gate(FixtureReader):
    def __init__(self):
        super().__init__()
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()
        self.reads = 0

    async def read(self, query):
        self.reads += 1
        self.entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.exited.set()


class Probe:
    provider_id = "s7-gate"
    default_model = "s7-gate"

    def __init__(self, gate=None):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.gate = gate

    async def chat_stream(self, messages, **kwargs):
        self.entered.set()
        if self.gate:
            if messages[-1]["content"] == "second":
                await self.gate.entered.wait()
            yield StreamChunk(tool_call=ToolCall("read", SAMPLE_SCOPE.tool, SAMPLE_SCOPE.model_dump()))
            yield StreamChunk(finish_reason="tool_calls")
        else:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                yield StreamChunk(content="迟到")
            yield StreamChunk(content="完成")
            yield StreamChunk(finish_reason="stop")

    def loop(self):
        return AgentLoop(self, Path.cwd(), None, retry_delay=0, max_iterations=1)


def stats(run):
    return dict(run_id=run.run_id, state=run.state, reason=run.reason,
                tasks=sorted(n.task_id for n in run.children.values()),
                terminals=[e["state"] for e in run.events if e["kind"] == "terminal"],
                attempt_ids=[a["attempt_id"] for a in run.audit], attempts=run.tool_attempts,
                logical=run.logical_calls, requests=run.model_requests,
                elapsed_us=run.events[-1]["elapsed_ns"] // 1000,
                reserved=run.tokens_reserved + run._reserved_models + run._reserved_attempts)


async def cancel(where):
    port = Gate()
    owner = RunService(FactoryToolRegistry.for_reader(port))
    other, target = Probe(), Probe(port if where == "tool" else None)
    leaks = []
    try:
        b = owner.submit(other.loop(), session_id="peer", message="B")
        await other.entered.wait()
        a = owner.submit(target.loop(), session_id="peer" if where == "queue" else "own",
                         message="A", on_delta=lambda _, text: leaks.append(text))
        if where == "queue":
            await asyncio.sleep(0)  # 让第二个会话锁获取协程进入等待。
        else:
            await (port if where == "tool" else target).entered.wait()
        before = a.state
        await owner.cancel(a.run_id)
        events = a.events
        other.release.set()
        await b.wait()
        return dict(stage=where, before=before, target=stats(a), peer=stats(b),
                    peer_ok=b.outputs == {"main": "完成"}, emitted=len(leaks), late_events=len(a.events)-len(events),
                    entered=target.entered.is_set(), read_exited=port.exited.is_set(),
                    workers=len(owner.manager.running_tasks))
    finally:
        await owner.aclose()


async def last_credit():
    port = Gate()
    owner = RunService(FactoryToolRegistry.for_reader(port))
    try:
        run = owner.submit_nodes(Probe(port).loop(), session_id="both",
                                 nodes=(Node("x", "first"), Node("y", "second")),
                                 limits=RunLimits(max_tool_attempts=1))
        await run.wait()
        return dict(**stats(run), remaining=run.spec.limits.max_tool_attempts - run.tool_attempts, reads=port.reads, read_exited=port.exited.is_set(),
                    workers=len(owner.manager.running_tasks))
    finally:
        await owner.aclose()


async def exercise(case):
    async with asyncio.timeout(10):
        if case == "AC-05":
            phases = [await cancel(stage) for stage in ("queue", "model", "tool")]
            return dict(state=phases[-1]["target"]["state"], phases=phases)
        return await last_credit()
