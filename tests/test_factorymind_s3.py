"""S3 经过真实 AgentLoop、SubagentManager、FactoryToolRegistry 的离线契约。"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.modules.agent.loop import AgentLoop
from backend.modules.bacs.fixtures import FixtureReader, SAMPLE_SCOPE
from backend.modules.bacs.production import ProductionByDevice
from backend.modules.bacs.readers import ReadFailure
from backend.modules.manufacturing.run import RunLimits
from backend.modules.manufacturing.service import Node, RunService
from backend.modules.providers.base import StreamChunk, ToolCall
from backend.modules.tools.execution import ErrorCategory, ToolResult
from backend.modules.tools.outcome_projection import read_projection
from backend.modules.tools.setup import FactoryToolRegistry

pytestmark = pytest.mark.asyncio
NAME = SAMPLE_SCOPE.tool
PARAMS = SAMPLE_SCOPE.model_dump()
STOP = StreamChunk(finish_reason="stop", usage={"total_tokens": 12})
TOOLS = StreamChunk(finish_reason="tool_calls", usage={"input_tokens": 7, "output_tokens": 5})
OK = [StreamChunk(content="答"), StreamChunk(content="案"), STOP]


def call(uid="one", name=NAME, args=None):
    return StreamChunk(tool_call=ToolCall(uid, name, PARAMS if args is None else args))


class Script:
    provider_id = "script"
    default_model = "offline"

    def __init__(self, *turns):
        self.turns = turns
        self.sent = []

    async def chat_stream(self, messages, tools, **kwargs):
        turn = self.turns[len(self.sent)]
        self.sent.append((list(messages), tools, kwargs))
        for chunk in turn:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def template(provider, **kwargs):
    return AgentLoop(provider, Path.cwd(), None, retry_delay=0, max_iterations=1, **kwargs)


def service(reader=None):
    return RunService(FactoryToolRegistry.for_reader(reader or FixtureReader()))


async def ask(provider, *, reader=None, limits=RunLimits(), **kwargs):
    owner = service(reader)
    try:
        run = owner.submit(template(provider), session_id="session", message="q", limits=limits, **kwargs)
        await asyncio.wait_for(run.wait(), 8)
        assert not owner.manager.running_tasks
        assert not owner.manager.tasks
        assert run.tokens_reserved == 0 and run._reserved_attempts == 0 and run._reserved_models == 0
        assert [e["kind"] for e in run.events].count("terminal") == 1
        assert run.events[-1]["kind"] == "terminal"
        return run
    finally:
        await owner.aclose()


async def test_streamed_text_and_independent_budgets():
    chunks = []
    plain = await ask(Script(OK), limits=RunLimits(max_model_requests=1, max_tool_attempts=0),
                      on_delta=lambda node, chunk: chunks.append(chunk))
    assert plain.state == "completed" and chunks == ["答", "案"]
    assert (plain.model_requests, plain.logical_calls, plain.tool_attempts) == (1, 0, 0)

    p = Script([call(), call(), call("two"), TOOLS], [call("three", args={**PARAMS, "shiftId": 2}), TOOLS], OK)
    run = await ask(p, limits=RunLimits(max_model_requests=3, max_tool_attempts=3))
    assert (run.state, run.outputs) == ("completed", {"main": "答案"})
    assert (run.model_requests, run.logical_calls, run.tool_attempts) == (3, 3, 3)
    assert run.tokens_charged == 36 and run.tokens_estimated == 0
    results = [m for m in p.sent[-1][0] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in results] == ["one", "two", "three"]
    assert {json.loads(m["content"])["run_id"] for m in results} == {run.run_id}


@pytest.mark.parametrize("end, expected", [
    (StreamChunk(error="private", raw_error="401 invalid api key"), "stream_error"),
    (RuntimeError("raw private exception"), "model_error"),
    (StreamChunk(finish_reason="length"), "truncated"),
    (StreamChunk(finish_reason="max_tokens"), "truncated"),
    (None, "unfinished"),
])
async def test_interrupted_stream_never_splices_or_executes_unfinished_calls(end, expected):
    received = []
    turn = [StreamChunk(content="前缀"), call()] + ([end] if end else [])
    run = await ask(Script(turn, OK), on_delta=lambda _, delta: received.append(delta))
    assert (run.state, run.reason) == ("interrupted", expected)
    assert received == ["前缀"] and run.outputs == {}
    assert run.model_requests == 1 and run.tool_attempts == 0
    assert "private" not in str(run.events)


@pytest.mark.parametrize("maximum, expected, sent", [(1, "budget_exhausted", 1), (2, "completed", 2)])
async def test_rotation_counts_real_requests_and_uses_only_frozen_keys(monkeypatch, maximum, expected, sent):
    from backend.modules import providers

    first = Script([StreamChunk(error="401 invalid api key")])
    first.api_keys = ["key-alpha", "key-beta"]
    first.api_key = first.api_keys[0]
    second = Script(OK)
    choices = []

    def rotate(**kwargs):
        choices.append(kwargs["key_override"])
        return second

    monkeypatch.setattr(providers, "create_provider", rotate)
    run = await ask(first, limits=RunLimits(max_model_requests=maximum))
    assert choices == ["key-beta"] and first.api_key == "key-alpha"
    assert run.state == expected and len(first.sent) + len(second.sent) == run.model_requests == sent
    assert "key-" not in str(run.events)


@pytest.mark.parametrize("budget, calls", [(1, 1), (2, 2)])
async def test_sdk_internal_retry_cannot_escape_budget(monkeypatch, budget, calls):
    import openai
    from backend.modules.providers import openai_provider

    sent = []

    async def create(**params):
        sent.append(params)
        raise TimeoutError("connection timed out")

    def sdk(**kwargs):
        assert kwargs["max_retries"] == 0
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setattr(openai, "AsyncOpenAI", sdk)
    monkeypatch.setattr(openai_provider, "retry_backoff_seconds", lambda *_: 0)
    monkeypatch.setattr(openai_provider, "is_retryable_error", lambda _: True)
    provider = openai_provider.OpenAIProvider(api_key="offline", max_retries=3)
    run = await ask(provider, limits=RunLimits(max_model_requests=budget))
    assert (run.state, run.reason) == ("budget_exhausted", "model_requests")
    assert len(sent) == run.model_requests == calls
    assert run.tokens_charged == run.tokens_estimated > 0


async def test_token_reservation_and_reconciliation():
    from backend.modules.compression.tokens import estimate_request_tokens

    n = estimate_request_tokens([dict(role="user", content="q")], tools=[])
    script = Script(OK)
    stopped = await ask(script, allowed_tools=frozenset(), limits=RunLimits(max_tokens=n))
    assert (stopped.reason, script.sent) == ("tokens", [])
    run = await ask(script, allowed_tools=frozenset(), limits=RunLimits(max_tokens=n + 30))
    assert script.sent[0][2]["max_tokens"] == 30 and run.tokens_charged == 12
    assert run.state == "completed"
    over = await ask(Script([StreamChunk(content="ok"), StreamChunk(finish_reason="stop", usage={"total_tokens": 999})]),
                     allowed_tools=frozenset(), limits=RunLimits(max_tokens=100))
    assert over.state == "budget_exhausted" and over.tokens_charged == 999 and not over.outputs


@pytest.mark.parametrize("failure, cap, state, attempts", [
    ("recover", 2, "completed", ["FAILED", "SUCCEEDED"]),
    ("recover", 1, "budget_exhausted", ["FAILED"]),
    ("timeout", 8, "timed_out", ["FAILED", "FAILED"]),
    ("business", 8, "failed", ["FAILED"]),
    ("unknown", 8, "failed", ["UNKNOWN_OUTCOME"]),
    ("cancelled", 8, "cancelled", ["CANCELLED"]),
    ("literal", 8, "completed", ["SUCCEEDED"]),
])
async def test_attempt_is_the_source_of_events_audit_and_hints(monkeypatch, failure, cap, state, attempts):
    seen = []

    async def execute(self, **arguments):
        seen.append(arguments)
        if failure == "recover" and len(seen) == 2 or failure == "literal":
            return ToolResult.success("Error: 合法业务字符串")
        if failure == "unknown":
            return ToolResult.unknown_outcome(ErrorCategory.INTERNAL, "private raw body", retryable=True)
        if failure == "cancelled":
            return ToolResult.cancelled()
        from backend.modules.tools.execution import RetrySafety

        return ToolResult.failure(
            ErrorCategory.TIMEOUT if failure != "business" else ErrorCategory.EXECUTION,
            "private raw body", retryable=failure != "business", retry_safety=RetrySafety.SAFE,
        )

    monkeypatch.setattr(ProductionByDevice, "execute_outcome", execute)
    script = Script([call("private raw id"), TOOLS], OK)
    run = await ask(script, limits=RunLimits(max_tool_attempts=cap))
    assert run.state == state and run.logical_calls == 1 and len(seen) == len(attempts)
    assert run.tool_attempts == (0 if failure == "cancelled" else len(attempts))
    assert [item["state"] for item in run.audit] == attempts
    assert len({item["operation_id"] for item in run.audit}) == 1
    assert len({item["attempt_id"] for item in run.audit}) == len(seen)
    assert [item["attempt_ordinal"] for item in run.audit] == list(range(1, len(seen) + 1))
    events = [e for e in run.events if e["kind"] == "tool_attempt"]
    for event, record in zip(events, run.audit, strict=True):
        assert record == read_projection(event["attempt"])
        assert (event["hint"] == "查询成功") == (record["state"] == "SUCCEEDED")
    assert "private" not in str(run.events) and "业务字符串" not in str(run.events)
    if state == "completed":
        assert script.sent[-1][0][-1]["content"] == "Error: 合法业务字符串"
    else:
        assert not run.outputs and len(script.sent) == 1


async def test_validation_refunds_slot_and_role_and_scope_are_enforced():
    invalid = await ask(Script([call(args={}), TOOLS]))
    assert invalid.audit[0]["error_category"] == "VALIDATION" and invalid.tool_attempts == 0
    for tc, allowed in [(call(), frozenset()), (call(name="shell"), None),
                        (call(args={**PARAMS, "date": "2024-12-31"}), None)]:
        p = Script([tc, TOOLS])
        denied = await ask(p, allowed_tools=allowed)
        assert denied.reason == "permission" and not denied.audit and not denied.tool_attempts
        if allowed == frozenset():
            assert p.sent[0][1] == []


async def test_recheck_access_before_safe_retry():
    class Changed(FixtureReader):
        sent = 0

        async def read(self, query):
            self.sent += 1
            self.access = self.access.model_copy(update={"principal": "new"})
            raise ReadFailure(ErrorCategory.TIMEOUT, "timeout", retryable=True)

    reader = Changed()
    run = await ask(Script([call(), TOOLS]), reader=reader)
    assert run.reason == "permission" and run.tool_attempts == reader.sent == 1


class Blocking:
    def __init__(self):
        self.entered = asyncio.Event()
        self.released = asyncio.Event()
        self.exited = asyncio.Event()
        self.calls = []

    async def chat_stream(self, messages, tools, **kwargs):
        self.calls.append((messages[-1]["content"], kwargs["model"]))
        self.entered.set()
        try:
            await self.released.wait()
        except asyncio.CancelledError:
            # 模拟清理连接后仍返回末帧的适配器。
            await asyncio.sleep(0)
            yield StreamChunk(content="迟到")
        finally:
            self.exited.set()
        yield StreamChunk(content="完成")
        yield STOP


class SlowRead(FixtureReader):
    def __init__(self):
        super().__init__()
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()
        self.sent = 0

    async def read(self, query):
        self.sent += 1
        self.entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0)
            return await super().read(query)
        finally:
            self.exited.set()


@pytest.mark.parametrize("where", ["queue", "model", "tool", "retry"])
async def test_at06_cancel_only_a_and_wait_for_cleanup(where):
    class Transient(SlowRead):
        async def read(self, query):
            self.sent += 1
            self.entered.set()
            raise ReadFailure(ErrorCategory.TIMEOUT, "timeout", retryable=True)

    reader = Transient() if where == "retry" else SlowRead()
    owner = service(reader)
    other = Blocking()
    b = owner.submit(template(other, model="B"), session_id="b", message="B")
    try:
        await asyncio.wait_for(other.entered.wait(), 2)
        p = Blocking() if where in {"model", "queue"} else Script([call(), TOOLS], OK)
        loop = template(p, model="A")
        loop.retry_delay = 60
        leaked = []
        a = owner.submit(loop, session_id="b" if where == "queue" else "a", message="A",
                         on_delta=lambda _, value: leaked.append(value))
        if where == "queue":
            await asyncio.sleep(0)
            assert a.state == "queued" and not a.children
        else:
            gate = reader if where in {"tool", "retry"} else p
            await asyncio.wait_for(gate.entered.wait(), 2)
            assert a.children["main"].task_id != b.children["main"].task_id
            assert a.children["main"].parent_id == a.run_id
        assert await asyncio.wait_for(owner.cancel(a.run_id), 2)
        assert a.state == "cancelled" and b.state == "running"
        assert not a.outputs and not leaked
        if where == "queue":
            assert not p.calls
        elif where == "retry":
            assert reader.sent == 1 and a.audit[-1]["error_category"] == "TIMEOUT"
        else:
            assert gate.exited.is_set()
        if where == "tool":
            assert [item["state"] for item in a.audit] == ["UNKNOWN_OUTCOME"]
        assert set(owner.manager.running_tasks) == {b.children["main"].task_id}
        events = list(a.events)
        assert not await owner.cancel(a.run_id)
        other.released.set()
        await asyncio.wait_for(b.wait(), 2)
        assert b.state == "completed" and b.outputs == {"main": "完成"}
        assert a.events == events and a.events[-1]["state"] == "cancelled"
        assert not any(e["kind"] == "node_completed" for e in events)
        assert sum(e["kind"] == "terminal" for e in events) == 1
        assert not owner.manager.running_tasks
    finally:
        await owner.aclose()


@pytest.mark.parametrize("where", ["deadline", "tool", "queue"])
async def test_deadline_also_bounds_queue_and_in_flight_reads(where):
    reader, blocked = SlowRead(), Blocking()
    owner = service(reader)
    try:
        b = owner.submit(template(blocked), session_id="b", message="block")
        await asyncio.wait_for(blocked.entered.wait(), 2)
        p = Script([call(), TOOLS], OK) if where == "tool" else Blocking()
        limits = RunLimits(timeout_seconds=2 if where == "tool" else 0.1, tool_timeout_seconds=0.05)
        a = owner.submit(template(p), session_id="b" if where == "queue" else "a", message="A", limits=limits)
        await asyncio.wait_for(a.wait(), 3)
        assert a.state == "timed_out" and not a.outputs
        assert a.reason == ("tool_timeout" if where == "tool" else "deadline")
        if where == "tool":
            assert reader.exited.is_set() and a.tool_attempts == 1 and a.audit[0]["state"] == "UNKNOWN_OUTCOME"
        if where == "queue":
            assert not p.calls
        assert not await owner.cancel(a.run_id)
        blocked.released.set()
        assert (await b.wait()).state == "completed"
    finally:
        await owner.aclose()


async def test_single_admission_for_last_concurrent_attempt():
    reader = SlowRead()
    owner = service(reader)

    class Both:
        async def chat_stream(self, messages, **kwargs):
            if messages[-1]["content"] == "second":
                await reader.entered.wait()
            yield call()
            yield TOOLS

    try:
        run = owner.submit_nodes(template(Both()), session_id="A", nodes=(Node("x", "first"), Node("y", "second")),
                                 limits=RunLimits(max_tool_attempts=1))
        await asyncio.wait_for(run.wait(), 2)
        assert (run.state, run.reason, run.logical_calls) == ("budget_exhausted", "tool_attempts", 2)
        assert reader.sent == run.tool_attempts == 1 and reader.exited.is_set()
        assert len(run.audit) == 1 and run._reserved_attempts == 0
        assert not owner.manager.running_tasks
    finally:
        await owner.aclose()


async def test_single_admission_for_last_model_request():
    owner, p = service(), Blocking()
    try:
        run = owner.submit_nodes(template(p), session_id="A", nodes=(Node("x", "first"), Node("y", "second")),
                                 limits=RunLimits(max_model_requests=1))
        await asyncio.wait_for(run.wait(), 2)
        assert (run.state, run.reason) == ("budget_exhausted", "model_requests")
        assert run.model_requests == len(p.calls) == 1 and p.exited.is_set()
        assert run.tokens_reserved == 0
    finally:
        await owner.aclose()


async def test_queued_node_snapshot_and_parallel_limit():
    owner, p = service(), Blocking()
    loop = template(p, model="fixed")
    try:
        a = owner.submit_nodes(loop, session_id="same", nodes=(Node("x", "first"), Node("y", "second")),
                               limits=RunLimits(max_parallel_nodes=1))
        b = owner.submit(loop, session_id="same", message="third")
        await asyncio.wait_for(p.entered.wait(), 2)
        loop.provider = Script(OK)
        loop.model = "changed"
        assert len(p.calls) == 1 and len(a.children) == 2 and b.state == "queued"
        assert (await owner.cancel(a.run_id)) and a.state == "cancelled"
        p.released.set()
        assert (await b.wait()).state == "completed"
        assert p.calls == [("first", "fixed"), ("third", "fixed")]
        assert a.run_id != b.run_id
    finally:
        await owner.aclose()


async def test_service_immediate_cancel_and_shutdown_are_idempotent():
    owner, p = service(), Blocking()
    a = owner.submit(template(p), session_id="a", message="first")
    assert await owner.cancel(a.run_id)
    assert not p.calls and [e["kind"] for e in a.events] == ["queued", "terminal"]
    b = owner.submit(template(p), session_id="b", message="second")
    await asyncio.wait_for(p.entered.wait(), 2)
    await asyncio.gather(owner.aclose(), owner.aclose())
    assert b.state == "cancelled" and p.exited.is_set()
    assert not owner.manager.running_tasks and not owner.manager.tasks
    with pytest.raises(RuntimeError):
        owner.submit(template(p), session_id="c", message="closed")


@pytest.mark.parametrize("adapter", ["chat", "responses", "messages"])
async def test_adapter_eof_does_not_claim_completion_or_add_server_tools(monkeypatch, adapter):
    import anthropic
    import openai
    from backend.modules.providers.anthropic_provider import AnthropicProvider
    from backend.modules.providers.openai_provider import OpenAIProvider
    from backend.modules.providers.openai_responses_provider import OpenAIResponsesProvider

    sent, received = [], []

    async def incomplete():
        if adapter == "chat":
            choice = SimpleNamespace(delta=SimpleNamespace(content="未结束", tool_calls=None), finish_reason=None)
            yield SimpleNamespace(choices=[choice])
        elif adapter == "responses":
            yield SimpleNamespace(type="response.output_text.delta", delta="未结束")
        else:
            yield SimpleNamespace(type="content_block_delta", index=0,
                                  delta=SimpleNamespace(type="text_delta", text="未结束"))

    async def create(**params):
        sent.append(params)
        return incomplete()

    def sdk(**kwargs):
        endpoint = SimpleNamespace(create=create)
        return SimpleNamespace(chat=SimpleNamespace(completions=endpoint), responses=endpoint, messages=endpoint)

    monkeypatch.setattr(anthropic, "AsyncAnthropic", sdk)
    monkeypatch.setattr(openai, "AsyncOpenAI", sdk)
    cls = {"chat": OpenAIProvider, "responses": OpenAIResponsesProvider, "messages": AnthropicProvider}[adapter]
    provider = cls(api_key="unused", provider_id="anthropic" if adapter == "messages" else "deepseek",
                   native_capabilities={"web_search": True, "read_url": True}, max_retries=1)
    run = await ask(provider, allowed_tools=frozenset({NAME}), on_delta=lambda _, piece: received.append(piece))
    assert len(sent) == run.model_requests == 1
    assert len(sent[0]["tools"]) == 1 and NAME in str(sent[0]["tools"])
    assert (run.state, run.reason, received) == ("interrupted", "unfinished", ["未结束"])
    assert not run.outputs


async def test_coverage_is_independent_of_stream_and_hints_are_not_mutable():
    class Gap(FixtureReader):
        async def _fetch(self, query):
            response = json.loads(await super()._fetch(query))
            response["data"]["items"].pop(1)
            return json.dumps(response).encode()

    tc = call(name="production_trend", args=dict(
        startDate="2026-06-01", endDate="2026-06-02", shiftId=1, locationId="DM-02",
    ))
    partial = await ask(Script([tc, TOOLS], OK), reader=Gap())
    assert (partial.state, partial.reason) == ("partial", "evidence_gap")
    conflict = await ask(Script([call(), TOOLS], OK), reader=FixtureReader(fault="conflict"))
    assert conflict.state == "failed" and not conflict.outputs
    assert conflict.audit[0]["state"] == "SUCCEEDED"  # 读请求成功，但数据对账失败。
    conflict.audit[0]["state"] = "FAILED"
    conflict.events[-1]["state"] = "completed"
    assert conflict.audit[0]["state"] == "SUCCEEDED" and conflict.events[-1]["state"] == "failed"


async def test_only_final_turn_is_a_node_answer():
    p = Script([StreamChunk(content="先查设备"), call(), TOOLS], OK)
    received = []
    run = await ask(p, on_delta=lambda _, piece: received.append(piece))
    assert received == ["先查设备", "答", "案"]
    assert run.outputs == {"main": "答案"}


async def test_observer_failure_closes_stream_and_refunds_reservation():
    async_generator_exited = asyncio.Event()

    class Provider:
        async def chat_stream(self, **kwargs):
            try:
                yield StreamChunk(content="开头")
                yield STOP
            finally:
                async_generator_exited.set()

    def throw(*_):
        raise RuntimeError("secret observer")

    run = await ask(Provider(), on_delta=throw)
    assert run.state == "failed" and async_generator_exited.is_set()
    assert run.model_requests == 1 and "secret" not in str(run.events)


async def test_cancel_as_last_chunk_arrives_and_observe_without_overwriting():
    owner = service()
    pending = []

    def cancel_on_delta(node, chunk):
        if chunk == "答案":
            pending.append(asyncio.create_task(owner.cancel(run.run_id)))

    class End:
        async def chat_stream(self, **kwargs):
            yield StreamChunk(content="答案")
            await asyncio.sleep(0)
            yield STOP

    try:
        run = owner.submit(template(End()), session_id="a", message="a", on_delta=cancel_on_delta)
        await asyncio.wait_for(run.wait(), 2)
        assert await pending[0]
        assert not run.outputs and run.state == "cancelled"
        assert not owner.manager.running_tasks and not owner.manager.tasks
        assert not await owner.cancel(run.run_id)
        assert [e["kind"] for e in run.events].count("terminal") == 1
        with pytest.raises(TypeError):
            run.children["foreign"] = run.children["main"]
    finally:
        await owner.aclose()


async def test_per_node_grants_cannot_be_restored_by_model_or_configuration():
    owner = service()
    sent = {}

    class Agent:
        async def chat_stream(self, messages, tools, **kwargs):
            sent[messages[0]["content"]] = {t["function"]["name"] for t in tools}
            yield StreamChunk(content="已确认")
            yield STOP

    try:
        run = owner.submit_nodes(
            template(Agent()), session_id="s", allowed_tools=frozenset({NAME, "alarm_summary"}),
            nodes=(Node("A", "A", frozenset({"part_details", NAME, "shell"})),
                   Node("B", "B", frozenset({"alarm_summary", "web_fetch"}))),
        )
        owner.registry.sync_disabled(["production_by_device"])
        owner.registry.sync_disabled([])
        assert (await run.wait()).state == "completed"
        assert sent == {"A": {NAME}, "B": {"alarm_summary"}}
        assert len(set(o.task_id for o in run.children.values())) == 2
    finally:
        await owner.aclose()


@pytest.mark.parametrize("via_token", [True, False])
async def test_workflow_waits_for_owned_workers_even_before_first_chunk(via_token):
    from backend.modules.agent.subagent import SubagentManager, TaskStatus
    from backend.modules.agent.task_manager import CancellationToken
    from backend.modules.agent.workflow import WorkflowEngine

    p = Blocking()
    manager = SubagentManager(p, Path.cwd(), "offline")
    token = CancellationToken()
    engine = WorkflowEngine(manager, cancel_token=token)
    workflow = asyncio.create_task(engine.run_pipeline("A", [{"id": "owned", "task": "wait"}]))
    b = None
    try:
        await asyncio.wait_for(p.entered.wait(), 2)
        a, = manager.running_tasks
        b = manager.create_task("B", "not owned", cancel_token=CancellationToken())
        await manager.execute_task(b)
        if via_token:
            token.cancel()
        else:
            workflow.cancel()
        done, _ = await asyncio.wait({workflow}, timeout=2)
        assert workflow in done and workflow.cancelled()
        assert not token._callbacks
        assert manager.tasks[a].status is TaskStatus.CANCELLED
        assert manager.tasks[a].done_event.is_set() and p.exited.is_set()
        assert set(manager.running_tasks) == {b}
        p.released.set()
        await asyncio.wait_for(manager.tasks[b].done_event.wait(), 2)
        assert manager.tasks[b].status is TaskStatus.COMPLETED
    finally:
        if not workflow.done():
            workflow.cancel()
        await asyncio.gather(workflow, return_exceptions=True)
        await manager.cancel_tasks(set(manager.running_tasks))


async def test_managed_run_does_not_leak_ids_or_save_cancelled_turn(monkeypatch):
    from unittest.mock import Mock

    from loguru import logger

    from backend.modules.agent.session_gate import SessionTurnGate
    from backend.modules.agent.subagent import SubagentManager

    db = Mock(side_effect=AssertionError("managed tasks must not write CountBot history"))
    registry = FactoryToolRegistry.for_reader(FixtureReader())
    manager = SubagentManager(None, Path.cwd(), "", factory_tools=registry, db_session_factory=db)
    owner = RunService(registry, manager=manager)
    monkeypatch.setattr(SessionTurnGate, "SLOW_WAIT_WARNING_SECONDS", 0)
    logs = []
    sink = logger.add(lambda message: logs.append(str(message)), level="DEBUG")
    try:
        busy = Blocking()
        params = dict(session_id="private-session", message="private-question")
        a = owner.submit(template(busy), **params)
        await asyncio.wait_for(busy.entered.wait(), 2)
        tc = call("private-model-id")
        b = owner.submit(template(Script([tc, tc, TOOLS], OK)), **params)
        await asyncio.sleep(0)
        assert await owner.cancel(a.run_id)
        assert (await asyncio.wait_for(b.wait(), 2)).state == "completed"
        assert b.tool_attempts == 1
        c = owner.submit(template(Script([call(name="private-tool-name"), TOOLS])), **params)
        assert (await asyncio.wait_for(c.wait(), 2)).reason == "permission"
    finally:
        await owner.aclose()
        logger.remove(sink)

    assert b.run_id in "".join(logs)
    assert "private-" not in "".join(logs)
    assert not db.called
