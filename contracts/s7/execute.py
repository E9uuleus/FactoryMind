"""经工作台 API 执行。采集层只见题目、历史和合成环境，不读取答案与判分条件。"""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import date
import os
from unittest.mock import patch

import httpx

from backend.app import create_app
from sqlalchemy import select

from backend.modules.manufacturing.journal import evidence, runs
from backend.modules.manufacturing.service import RunService
from backend.modules.manufacturing.single_agent import Analyst, ScriptedAnalyst
from backend.modules.providers.base import StreamChunk
from backend.modules.tools.setup import FactoryToolRegistry
from contracts.s5.verify import record
from .context import CaptureHistory, change_window
from .controls import exercise
from .scenarios import Scenario


SESSIONS, RUNS = "/api/v1/sessions", "/api/v1/runs"
ORIGIN = "http://127.0.0.1:18765"


class InstrumentedService(RunService):
    def __init__(self, source):
        super().__init__(FactoryToolRegistry.for_reader(source))
        self.runs = {}

    def submit(self, *args, **kwargs):
        run = super().submit(*args, **kwargs)
        self.runs[run.run_id] = run
        return run


class Incomplete(ScriptedAnalyst):
    async def chat_stream(self, *args, **kwargs):
        yield StreamChunk(content="未完成的片段")


async def new_session(client):
    return (await client.post(SESSIONS, json={})).raise_for_status().json()["session"]["id"]


async def finish(workspace, client, rid):
    job = workspace.jobs.get(rid)
    if job:
        await job.task
    return (await client.get(f"{RUNS}/{rid}")).raise_for_status().json()


async def previous_turns(workspace, client, sid, case, history):
    """按历史的用户轮次实际执行，历史答复不作为本轮的数值证据。"""
    ids = []
    if case == "CT-04":
        sid = await new_session(client)
        history = [{"role": "user", "content": "昨天一班 DM-02 产量"}]
    if case == "CT-07":
        # 原历史未写明日期和班次。先在旧样例中建立其已知统计范围，再提交原文。
        history = [dict(role="user", content="2026-06-02 一班 DM-02 产量"), *history]
    for i, message in enumerate(history):
        if message["role"] != "user":
            continue
        resp = await client.post(RUNS, json=dict(session_id=sid, client_request_id=f"prior-{i}",
                                                 question=message["content"]))
        rid = resp.raise_for_status().json()["run_id"]
        snap = await finish(workspace, client, rid)
        prior = dict(run_id=rid, scope=snap["scope"], status=snap["status"])
        if case == "CT-07" and snap["has_report"]:
            report = (await client.get(f"{RUNS}/{rid}/report")).raise_for_status().json()
            eid = next(c["evidence_ids"][0] for c in report["claims"] if c["metric"] == "part_count")
            prior["old"] = (await client.get(f"{RUNS}/{rid}/evidence/{eid}")).raise_for_status().json()
        ids.append(prior)
    return ids


async def other_visitor(app, client, sid, rid):
    """独立 HTTP 访客和同一 ASGI 应用的真实 WebSocket 握手。"""
    prefix = f"{RUNS}/{rid}"
    before = (await client.get(prefix)).raise_for_status().json()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as b:
        await b.get(SESSIONS)
        decisions = {}
        for path in ("", "/report", "/evidence/ev-002"):
            resp = await b.get(prefix + path)
            decisions[path or "/run"] = resp.status_code
        decisions["/messages"] = (await b.get(f"{SESSIONS}/{sid}/messages")).status_code
        decisions["/cancel"] = (await b.post(prefix + "/cancel")).status_code
        messages = asyncio.Queue()
        messages.put_nowait({"type": "websocket.connect"})
        messages.put_nowait({"type": "websocket.disconnect", "code": 1000})
        deliveries = []

        async def send(event):
            deliveries.append((event["type"], event.get("code")))

        cookie = b.build_request("GET", "/").headers["cookie"]
        await app({"type": "websocket", "path": f"/ws/v1/runs/{rid}", "scheme": "ws",
                   "query_string": b"", "headers": [(b"host", b"127.0.0.1:18765"),
                   (b"origin", ORIGIN.encode()), (b"cookie", cookie.encode())]}, messages.get, send)
    after = (await client.get(prefix)).raise_for_status().json()
    return dict(access=decisions, handshake=deliveries, unchanged=before == after, owner_status=after["status"])


async def evaluate(sample, analyst, first_question, *, window=None, protocol=None):
    case = sample["id"]
    if case in {"AC-05", "AC-06"}:
        return await exercise(case)
    environment = Scenario(case)
    async with AsyncExitStack() as stack:
        # 每道题都有独立内存库。准备历史用回放，计时和模型用量只记录本轮。
        stack.enter_context(patch.dict(os.environ, FACTORYMIND_MODEL_MODE="replay", FACTORYMIND_VARIANT="A",
                                       FACTORYMIND_DEMO_DB=":memory:"))
        app = create_app("demo")
        await stack.enter_async_context(app.router.lifespan_context(app))
        client = await stack.enter_async_context(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)
        )
        ws = app.state.workspace
        preparation = CaptureHistory() if case == "CT-06" else ScriptedAnalyst()
        ws.analyst = Analyst(preparation)
        sid = await new_session(client)
        prior = await previous_turns(ws, client, sid, case, sample["history"])
        if case == "CT-05":
            ws.chat.today = date(2026, 6, 4)
        ws.chat.calendar = environment.calendar
        service = InstrumentedService(environment.reader)
        stack.push_async_callback(service.aclose)
        ws.services["default"] = service
        ws.analyst = analyst
        if case == "FL-08":
            ws.analyst = replace(analyst, provider=Incomplete())
        elif case == "CT-08":
            ws.analyst = replace(analyst, provider=CaptureHistory())

        data = dict(prior=prior, http=environment.calls, source=environment.reader.source)
        if case == "CT-06":
            data.update(preparation.compact())
        if window:
            change_window(ws, window, protocol, data)
        question = first_question if case in {"AC-03", "AC-04"} else sample["question"]
        body = dict(session_id=sid, client_request_id="query-1", question=question)
        if case == "AC-01":
            bad = await client.post(RUNS, json={**body, "tool": "shell", "url": "https://example.invalid"})
            return dict(**data, state="denied" if bad.status_code == 422 else "accepted",
                        decision=bad.status_code, started=len(service.runs))
        if case == "AC-03":
            reqs = await asyncio.gather(client.post(RUNS, json=body), client.post(RUNS, json=body))
            data.update(submissions=[r.raise_for_status().json()["run_id"] for r in reqs],
                        client_request_id=body["client_request_id"])
            resp = reqs[0]
        else:
            resp = await client.post(RUNS, json=body)
        rid = resp.raise_for_status().json()["run_id"]
        current = await finish(ws, client, rid)
        async with ws.journal.transaction() as db:
            config = await db.scalar(select(runs.c.config).where(runs.c.id == rid))
            data["trace_id"] = config["trace_id"]
        if case == "AC-04":
            decision = await other_visitor(app, client, sid, rid)
            denied = set(decision["access"].values()) == {404} and decision["handshake"] == [("websocket.close", 1008)]
            return dict(run_id=rid, trace_id=data["trace_id"], state="denied" if denied else "accepted", **decision)
        state = current["status"]
        data.update(run_id=rid, state="clarify" if state == "clarification" else state,
                    notice=current["notice"], scope=current["scope"], previous=current["previous"],
                    intent=current["intent"], started=len(service.runs), published=current["has_report"])
        if case == "CT-08":
            messages = ws.analyst.provider.messages
            data["user_turns"] = [m["content"] for m in messages if m["role"] == "user"]
        if current.get("reference"):
            ref = current["reference"]
            old = await client.get(f"{RUNS}/{ref['run_id']}/evidence/{ref['id']}")
            data.update(reference=ref, original=old.raise_for_status().json())
        if current.get("capability"):
            data["capability"] = current["capability"]
        run = service.runs.get(rid)
        if not run:
            return data
        measurements = record(run, case, analyst.variant, None)
        data.update(execution=measurements, reason=run.reason, terminals=[e["state"] for e in run.events if e["kind"] == "terminal"],
                    attempts=[{k: a.get(k) for k in ("tool_name", "attempt_ordinal", "operation_id",
                               "attempt_id", "state", "error_category")} for a in run.audit],
                    checks=[{k: c[k] for k in ("status", "coverage", "error")} for c in run.turn.builder.calls],
                    text=run.outputs.get("main", ""), orphan_workers=len(service.manager.running_tasks))
        if current["has_report"]:
            report = (await client.get(f"{RUNS}/{rid}/report")).raise_for_status().json()
            data["report"] = report
            # 比较 API 放出的依据和运行快照，由独立评分器继续回查原响应。
            ids = sorted({k for claim in report["claims"] for k in claim["evidence_ids"]})
            async with ws.journal.transaction() as db:
                data["facts"] = list(await db.scalars(select(evidence.c.body).where(
                    evidence.c.run_id == rid, evidence.c.eid.in_(ids))))
        return data
