"""工业 DAG、可比较调度、故障降级、跨会话取消及两个 SSE 入口。"""

import asyncio
from dataclasses import replace
from datetime import date
import json

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.modules.agent.workflow_spec import NodeState
from backend.modules.bacs.fixtures import DEMO_ACCESS, FixtureReader
from backend.modules.bacs.queries import Alarms, ByDevice, PartDetails, Records, Summary, Trend
from backend.modules.manufacturing import chat, single_agent
from backend.modules.manufacturing.dialogue import prepare_turn
from backend.modules.manufacturing.service import RunService
from backend.modules.manufacturing.single_agent import Analyst, ModelBudget, ScriptedAnalyst
from backend.modules.manufacturing.templates import compile_template, template
from backend.modules.providers.base import StreamChunk, ToolCall
from backend.modules.tools.setup import FactoryToolRegistry
from contracts.s4.verify import QUESTIONS, read_stream, verify as verify_chat
from contracts.s5.scenarios import CASES, exercise, inputs
from contracts.s5.verify import check, facts, record


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for key in ("VARIANT", "CORE_SCOPE", "CORE_URL", "MODEL_NAME", "MODEL_BASE", "MODEL_KEY"):
        monkeypatch.delenv("FACTORYMIND_" + key, raising=False)
    monkeypatch.setenv("FACTORYMIND_MODEL_MODE", "replay")


def configured(variant, provider=None):
    return Analyst(provider or ScriptedAnalyst(), variant=variant)


def service(reader):
    return RunService(FactoryToolRegistry.for_reader(reader))


def test_strict_compilation_rejects_replacement_before_legacy_fold():
    _, plan, _ = inputs("U2")
    steps = template(plan)
    for corrupt, message in [
        (steps + (steps[-1],), "唯一"),
        ((replace(steps[0], node_id=""), *steps[1:]), "无效"),
        ((replace(steps[0], needs=("unknown",)), *steps[1:]), "未知依赖"),
        ((replace(steps[0], needs=("alarm",)), *steps[1:]), "环"),
        ((*steps[:-1], replace(steps[-1], needs=("previous",))), "固定"),
        ((*steps[:-1], replace(steps[-1], required=True)), "固定"),
    ]:
        with pytest.raises(ValueError, match=message):
            compile_template(plan, corrupt)
    for forged in [replace(steps[-1], role="production"), replace(steps[-1], tool=PartDetails.tool),
                   replace(steps[-1], tool="web_fetch"), replace(steps[-1], role="arbitrary")]:
        with pytest.raises(PermissionError):
            compile_template(plan, (*steps[:-1], forged))
    with pytest.raises(ValueError):
        compile_template(replace(plan, previous=plan.day))


def topology(run):
    return [(n.node_id, n.needs, n.condition, n.meta, n.system_prompt) for n in run.turn.spec.nodes]


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.asyncio
async def test_same_questions_and_faults_across_all_groups(case):
    runs, rows = {}, {}
    for variant in "ABC":
        run, queries, other = await exercise(configured(variant), case)
        row = record(run, case, variant, other)
        check(row, run)
        rows[variant], runs[variant] = row, run
        if case == "deny-details":
            assert all(isinstance(q, Records) for q in queries)
        if case in {"U2", "alarm-error", "alarm-timeout"}:
            alarms = [q for q in queries if isinstance(q, Alarms)]
            assert all(q.locationId == "DM-02" and q.shiftId == 1
                       and q.startDate == q.endDate == "2026-06-02" for q in alarms)
            assert len(alarms) == (2 if case == "alarm-timeout" else 1)
            assert {c["event"]["attempt_id"] for c in run.turn.report.calls} <= {
                a["attempt_id"] for a in run.audit
            }
        if variant == "A":
            continue
        if case == "U2":
            assert len(run.children) == 5 and "locate" not in run.children
            assert run.model_requests == run.logical_calls == run.tool_attempts == 5
            assert len({entry.task_id for entry in run.children.values()}) == 5
            assert all(owner.run_id == owner.parent_id == run.run_id for owner in run.children.values())
            assert "DM-02" not in json.dumps(run.turn.workflow.external_outputs)
        if case in {"alarm-error", "alarm-timeout"}:
            assert run.turn.workflow.state_of("alarm") is NodeState.FAILED
            assert run.turn.missing == {"alarm": "evidence_gap"}
            assert not any(c.section == "alarms" for c in run.turn.report.claims)
            attempts = [a for a in run.audit if a["tool_name"] == "alarm_summary"]
            assert len({a["operation_id"] for a in attempts}) == 1
            assert [a["attempt_ordinal"] for a in attempts] == list(range(1, len(alarms) + 1))
        if case in {"conflict", "previous-error"}:
            assert set(run.children) == {"current", "previous"}
            assert all(row["nodes"][n] == "blocked" for n in ("locate", "summary", "trend", "alarm"))
            assert all(isinstance(q, ByDevice) for q in queries)
            assert not any(c.section == "comparison" for c in run.turn.report.claims)
        if case == "deny-details":
            assert run.turn.missing == {"details": "not_permitted"}
            assert run.turn.workflow.state_of("details") is NodeState.FAILED
            assert set(run.children) == {"records"}
        if case == "cancel-retry":
            assert not set(x.task_id for x in run.children.values()) & set(x.task_id for x in other.children.values())
            assert not run.turn.parts and run.audit[-1]["state"] == "UNKNOWN_OUTCOME"
    assert len({v["facts_sha256"] for v in rows.values()}) == 1
    assert topology(runs["B"]) == topology(runs["C"])
    assert replace(runs["C"].spec.limits, max_parallel_nodes=1) == runs["B"].spec.limits == runs["A"].spec.limits


class ReverseReader(FixtureReader):
    """当期等待对照日，摘要和趋势等待告警。串行伪装成并发会卡在门闩。"""

    def __init__(self):
        super().__init__()
        self.previous = asyncio.Event()
        self.alarm = asyncio.Event()
        self.finished = []

    async def _fetch(self, query):
        if isinstance(query, ByDevice):
            if query.date == "2026-06-01":
                self.previous.set()
            else:
                await self.previous.wait()
        elif isinstance(query, Alarms):
            assert len(self.finished) == 2 and query.locationId == "DM-02"
            self.alarm.set()
        else:
            assert isinstance(query, (Summary, Trend))
            await self.alarm.wait()
        self.finished.append(query)
        return await super()._fetch(query)


@pytest.mark.asyncio
async def test_out_of_order_reads_cannot_change_scope_claims_or_audit():
    reader = ReverseReader()
    owner = service(reader)
    try:
        run = await asyncio.wait_for(configured("C").submit(owner, "c", *inputs("U2")).wait(), 4)
        assert reader.finished[0].date == "2026-06-01" and isinstance(reader.finished[2], Alarms)
        assert "班次对账 · 2026-06-02" in run.outputs["main"]
        assert "同班对比 · 2026-06-01 → 2026-06-02" in run.outputs["main"]
        assert "DM-02 减产最多，减少 100 件" in run.outputs["main"]
        control = service(FixtureReader())
        try:
            ref = await configured("B").submit(control, "b", *inputs("U2")).wait()
        finally:
            await control.aclose()
        assert facts(run.turn.report) == facts(ref.turn.report)
        for node, cursor in run.turn.roles.items():
            attempt = next(a for a in run.audit if a["task_id"] == run.children[node].task_id)
            assert attempt["tool_name"] == cursor.result.tool
            if node in {"previous", "current"}:
                assert cursor.result.scope["date"] == ("2026-06-01" if node == "previous" else "2026-06-02")
        windows = record(run, "U2", "C", None)["calls"]
        for group in (windows[:2], windows[2:]):
            assert max(c[3] for c in group) < min(c[5] for c in group)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("variant", ["B", "C"])
@pytest.mark.parametrize("question,count,expected", [
    ("昨天一班 DM-02 与前一个工作日相比减产多少", 3, "下降 18 个百分点"),
    ("昨天一班 DM-01 与前一个工作日相比减产多少", 2, "1000 → 1000"),
    ("昨天二班 DM-02 同班相比减产多少", 2, "没有匹配记录"),
    ("查昨天 DM-01 的 NOK 记录", 1, "没有匹配的过站记录"),
])
@pytest.mark.asyncio
async def test_followups_require_a_verified_target(variant, question, count, expected):
    reader = FixtureReader()
    owner = service(reader)
    plan, context = prepare_turn([], question, today=date(2026, 6, 3), calendar=reader.calendar)
    try:
        run = await configured(variant).submit(owner, "s", question, plan, context).wait()
        assert run.tool_attempts == count and expected in run.outputs["main"]
        if count < 3:
            assert not {"details", "alarm"} & run.children.keys()
            assert run.turn.workflow.state_of("details" if count == 1 else "alarm") is NodeState.SKIPPED
    finally:
        await owner.aclose()


@pytest.mark.parametrize("variant", ["B", "C"])
@pytest.mark.asyncio
async def test_role_grants_runtime_and_model_intersection(variant):
    access = DEMO_ACCESS.model_copy(update={"tools": DEMO_ACCESS.tools - {Alarms.tool, Trend.tool}})
    seen = []

    class Capture(ScriptedAnalyst):
        async def chat_stream(self, messages, tools, **kwargs):
            seen.append((messages[0]["content"], [t["function"]["name"] for t in tools]))
            async for event in super().chat_stream(messages, tools, **kwargs):
                yield event

    owner = service(FixtureReader(access=access))
    try:
        run = await configured(variant, Capture()).submit(owner, "s", *inputs("U2")).wait()
        assert run.state == "partial" and "减少 100 件" in run.outputs["main"]
        assert run.turn.missing == {"alarm": "not_permitted", "trend": "not_permitted"}
        assert sorted(t for _, t in seen) == [[ByDevice.tool], [ByDevice.tool], [Summary.tool]]
        assert all("生产分析员" in prompt for prompt, _ in seen)
        assert not {Alarms.tool, Trend.tool} & run.spec.tools
        assert not {"alarm", "trend"} & run.children.keys()
    finally:
        await owner.aclose()


@pytest.mark.parametrize("attack", ["tool", "device", "batch", "answer"])
@pytest.mark.asyncio
async def test_role_cannot_choose_another_step_or_inject_text(attack):
    class Forged(ScriptedAnalyst):
        async def chat_stream(self, messages, tools, **kwargs):
            if tools[0]["function"]["name"] != Alarms.tool:
                async for chunk in super().chat_stream(messages, tools, **kwargs):
                    yield chunk
                return
            if attack == "answer":
                yield StreamChunk(content="伪造 9999 件")
                yield StreamChunk(finish_reason="stop")
                return
            action = json.loads(messages[0]["content"].split("\n")[-1])["next"]
            args = action["arguments"]
            if attack == "device":
                args["locationId"] = "DM-01"
            yield StreamChunk(tool_call=ToolCall("private", "web_fetch" if attack == "tool" else Alarms.tool, args))
            if attack == "batch":
                yield StreamChunk(tool_call=ToolCall("second", Alarms.tool, args))
            yield StreamChunk(finish_reason="tool_calls")

    owner = service(FixtureReader())
    try:
        run = await configured("C", Forged()).submit(owner, "s", *inputs("U2")).wait()
        assert run.state == "failed" and not run.turn.parts and "main" not in run.outputs
        assert all(a["tool_name"] not in {Alarms.tool, "web_fetch"} for a in run.audit)
        assert "private" not in str(run.events) and "9999 件" not in str(run.outputs)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("resource", ["model", "attempt", "live"])
@pytest.mark.asyncio
async def test_concurrent_last_slot_stops_other_worker_and_releases_reservations(monkeypatch, resource):
    class Held(FixtureReader):
        async def _fetch(self, query):
            await asyncio.Event().wait()

    owner = service(Held())
    limits = single_agent.LIMITS
    budget = None
    if resource == "live":
        budget = ModelBudget(1)
    else:
        limits = replace(limits, **{"max_model_requests" if resource == "model" else "max_tool_attempts": 1})
    monkeypatch.setattr(single_agent, "LIMITS", limits)
    try:
        agent = Analyst(ScriptedAnalyst(), variant="C", budget=budget)
        run = await asyncio.wait_for(agent.submit(owner, "s", *inputs("U2")).wait(), 3)
        assert run.state == "budget_exhausted"
        assert run.reason == {"model": "model_requests", "attempt": "tool_attempts", "live": "live_requests"}[resource]
        assert run.tool_attempts == 1 and run.model_requests == (2 if resource == "attempt" else 1)
        assert not run.tokens_reserved and not run._reserved_attempts and not run._reserved_models
        assert not owner.manager.running_tasks and not owner.manager.tasks and not run.turn.parts
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_cancel_during_two_parallel_model_streams_no_late_output():
    class HoldBoth(ScriptedAnalyst):
        def __init__(self):
            self.ready = asyncio.Event()
            self.started = []
            self.exited = []

        async def chat_stream(self, messages, tools, **kwargs):
            self.started.append(messages[0]["content"])
            if len(self.started) == 2:
                self.ready.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                yield StreamChunk(content="late")
            finally:
                self.exited.append(True)

    provider = HoldBoth()
    owner = service(FixtureReader())
    try:
        run = configured("C", provider).submit(owner, "s", *inputs("U2"))
        await asyncio.wait_for(provider.ready.wait(), 3)
        other = configured("C").submit(owner, "other", *inputs("U2"))
        assert await asyncio.wait_for(owner.cancel(run.run_id), 3)
        assert run.state == "cancelled" and len(provider.exited) == 2
        initial = run.events
        assert (await asyncio.wait_for(other.wait(), 3)).state == "completed"
        assert run.events == initial and not run.outputs and not run.turn.parts
        assert [e["kind"] for e in initial].count("terminal") == 1
        assert not owner.manager.running_tasks and not owner.manager.tasks
    finally:
        await owner.aclose()


@pytest.mark.parametrize("variant", ["B", "C"])
def test_sse_eight_turns_preserve_history_on_both_entries(monkeypatch, variant):
    monkeypatch.setenv("FACTORYMIND_VARIANT", variant)
    demo = verify_chat()
    assert demo == verify_chat(entry="integration")
    assert "减少 100 件" in demo[1] and "涉及 1 件产品" in demo[2]


def test_server_variant_only_and_visitors_cannot_read_each_others_reports(monkeypatch):
    with TestClient(create_app("demo")) as client:
        assert client.app.state.chat.analyst.variant == "A"
    monkeypatch.setenv("FACTORYMIND_VARIANT", "pipeline")
    with pytest.raises(ValueError, match="VARIANT"):
        with TestClient(create_app("demo")):
            pytest.fail("无效配置不能启动")
    monkeypatch.setenv("FACTORYMIND_VARIANT", "C")
    path = "/api/demo/chat/stream"
    with TestClient(create_app("demo")) as client:
        runtime = client.app.state.chat
        assert runtime.analyst.variant == "C"
        for key, value in {"variant": "B", "workflow": {"nodes": []}, "url": "http://example.invalid",
                           "tools": ["web_fetch"], "allowed_tools": [PartDetails.tool]}.items():
            assert client.post(path, json={"question": "昨天一班", key: value}).status_code == 422
        assert not runtime.deliveries
        assert "1500 件" in read_stream(client.post(path, json={"question": "昨天一班"}))[1]
        run_id = runtime.deliveries[-1].run_id
        visitor = client.cookies["fm_visitor"]
        client.cookies.clear()
        assert client.post(path, json={"question": "DM-02", "run_id": run_id}).status_code == 422
        assert client.get(f"/api/demo/runs/{run_id}/report").status_code == 404
        events, text = read_stream(client.post(path, json={"question": "DM-02"}))
        assert events == ["error"] and "1500" not in text and "500 件" not in text
        assert client.cookies["fm_visitor"] != visitor
        assert runtime.deliveries[-1].tool_attempts == 0
        client.cookies.clear()
        client.cookies.set("fm_visitor", visitor)
        events, text = read_stream(client.post(path, json={"question": QUESTIONS[1][1]}))
        assert events[-1] == "done" and "减少 100 件" in text and "node_state" not in text


@pytest.mark.parametrize("variant", ["B", "C"])
def test_integration_grants_are_isolated_under_same_session_id(monkeypatch, variant):
    monkeypatch.setenv("FACTORYMIND_VARIANT", variant)
    monkeypatch.setenv("FACTORYMIND_SERVICE_TOKEN", "x" * 40)
    monkeypatch.setenv("FACTORYMIND_CORE_URL", "http://127.0.0.1:30123")
    restricted = DEMO_ACCESS.model_copy(update={"full_parts": frozenset()})
    monkeypatch.setenv("FACTORYMIND_CORE_SCOPE", json.dumps({
        "101": restricted.model_dump(mode="json"), "102": DEMO_ACCESS.model_dump(mode="json"),
    }))
    monkeypatch.setattr(chat, "CoreReader", lambda origin, access, mode: FixtureReader(access=access))
    path = "/sample/chat/stream"
    headers = {"Authorization": "Bearer " + "x" * 40}
    question = {"role": "user", "content": QUESTIONS[2][1]}
    with TestClient(create_app("integration"), base_url="http://127.0.0.1", client=("127.0.0.1", 51000)) as client:
        body = {"userId": 102, "sessionId": 77, "messages": [question]}
        assert client.post(path, json=body).status_code == 403
        assert client.post(path, headers=headers, json={**body, "variant": "A"}).status_code == 422
        assert "参数 A" in read_stream(client.post(path, headers=headers, json=body))[1]
        body["userId"] = 101
        events, text = read_stream(client.post(path, headers=headers, json=body))
        assert "单件详情不可用" in text and "参数 A" not in text and events[-1] == "done"
        assert client.app.state.chat.deliveries[-1].tool_attempts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["tool_timeout", "model_error", "unknown_outcome", "deadline"])
async def test_optional_transport_failure_or_run_deadline(monkeypatch, fault):
    class AlarmReader(FixtureReader):
        async def _fetch(self, query):
            if isinstance(query, Alarms):
                if fault == "unknown_outcome":
                    raise RuntimeError("private reader detail")
                await asyncio.Event().wait()
            return await super()._fetch(query)

    class Agent(ScriptedAnalyst):
        async def chat_stream(self, messages, tools, **kwargs):
            if fault == "model_error" and tools[0]["function"]["name"] == Alarms.tool:
                raise TimeoutError("private model detail")
            async for piece in super().chat_stream(messages, tools, **kwargs):
                yield piece

    limits = replace(single_agent.LIMITS, tool_timeout_seconds=3 if fault == "deadline" else 0.2,
                     timeout_seconds=0.3 if fault == "deadline" else 3)
    monkeypatch.setattr(single_agent, "LIMITS", limits)
    owner = service(AlarmReader())
    try:
        run = await asyncio.wait_for(configured("C", Agent()).submit(owner, "s", *inputs("U2")).wait(), 4)
        assert not owner.manager.running_tasks and not run.tokens_reserved
        assert "private" not in str(run.events) + str(run.outputs)
        if fault == "deadline":
            assert run.state == "timed_out" and not run.turn.parts
            assert sum(event["kind"] == "terminal" for event in run.events) == 1
            return
        assert run.state == "partial" and "减少 100 件" in run.outputs["main"]
        assert run.turn.missing == {"alarm": fault} and "不能判断有无告警" in run.outputs["main"]
        assert [a["state"] for a in run.audit if a["tool_name"] == Alarms.tool] == (
            [] if fault == "model_error" else ["UNKNOWN_OUTCOME"]
        )
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("trailer", ["usage", "absent", "extra_choices"])
async def test_local_stream_usage_is_bound_to_the_right_model_call(monkeypatch, trailer):
    from contextlib import AsyncExitStack
    import httpx

    async def respond(transport, request):
        body = json.loads(request.content)
        assert body["stream_options"] == {"include_usage": True}
        props = body["response_format"]["json_schema"]["schema"]["properties"]
        args = {k: v["enum"][0] for k, v in props["arguments"]["properties"].items()}
        content = json.dumps({"name": props["name"]["enum"][0], "arguments": args})
        frames = [{"choices": [{"index": 0, "delta": {"content": content}, "finish_reason": "stop"}]}]
        if trailer == "usage":
            frames.append({"choices": [], "usage": {"prompt_tokens": 40, "completion_tokens": 8, "total_tokens": 48}})
        elif trailer == "extra_choices":
            frames.append(frames[0])
        data = "".join("data: " + json.dumps(f) + "\n\n" for f in frames) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=data.encode())

    monkeypatch.setenv("FACTORYMIND_VARIANT", "C")
    monkeypatch.setenv("FACTORYMIND_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORYMIND_MODEL_NAME", "local-usage-probe")
    monkeypatch.setenv("FACTORYMIND_MODEL_BASE", "http://127.0.0.1:12345/v1")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    async with AsyncExitStack() as stack:
        agent = await chat._analyst(stack)
        owner = service(FixtureReader())
        stack.push_async_callback(owner.aclose)
        run = await agent.submit(owner, "s", *inputs("U2")).wait()
        if trailer == "extra_choices":
            assert not run.tool_attempts and not run.turn.parts
            return
        assert run.state == "completed" and run.model_requests == 5
        if trailer == "usage":
            assert run.tokens_charged == 5 * 48 and run.tokens_estimated == 0
            assert all(e["tokens"] == 48 for e in run.events if e["kind"] == "model_request")
        else:
            assert run.tokens_charged == run.tokens_estimated > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("delta", [100, 150])
async def test_device_selection_is_recomputed_and_ties_do_not_query_alarms(delta):
    class ChangedPrior(FixtureReader):
        def __init__(self):
            super().__init__()
            self.followups = []
            day = "2026-06-01"

            def change(row):
                if row.date == day and row.shiftId == 1 and row.locationId in (None, "DM-01"):
                    return row.model_copy(update={"partCount": row.partCount + delta, "okCount": row.okCount + delta})
                return row

            self._rows = [change(row) for row in self._rows]
            self._totals[day, 1] = change(self._totals[day, 1])

        async def _fetch(self, query):
            if not isinstance(query, ByDevice):
                self.followups.append(query)
            return await super()._fetch(query)

    reader = ChangedPrior()
    owner = service(reader)
    try:
        run = await configured("C").submit(owner, "s", *inputs("U2")).wait()
        if delta == 100:
            assert run.state == "partial" and "减产并列" in run.outputs["main"]
            assert not reader.followups and run.turn.workflow.state_of("alarm") is NodeState.SKIPPED
        else:
            assert "DM-01 减产最多，减少 150 件" in run.outputs["main"]
            assert len(reader.followups) == 3 and all(q.locationId == "DM-01" for q in reader.followups)
    finally:
        await owner.aclose()
