"""工作台的运行所有者。HTTP 和 WebSocket 都不拥有后台任务的生命周期。"""

import asyncio
import hashlib
import json
import logging
import re
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from uuid import uuid4

from sqlalchemy import insert, select

from backend.models.message import Message
from backend.modules.bacs.fixtures import DEMO_ACCESS, FixtureReader
from backend.modules.bacs.queries import Alarms, ByDevice, Records, Trend
from backend.modules.session.manager import SessionManager
from backend.modules.tools.setup import FactoryToolRegistry

from .dialogue import Capability, Clarify, NeedsScope, Plan, prepare_turn
from .journal import (
    ACTIVE, RETENTION_DAYS, Conflict, Journal, Missing, append, attempts, evidence, reports,
    require_run, require_session, runs, stopped, utcnow,
)
from .presentation import Progress, public_report
from .service import RunService
from .single_agent import ScriptedAnalyst


QUESTIONS = {
    "u1": "昨天一班 DM 系列计划多少、完成多少？按设备列出来。",
    "u2": "昨天一班 DM 系列与前一个工作日比，哪台减产最多？能确定是报警导致的吗？",
    "u3": "查 6 月 2 日 DM-02 的一条 NOK 记录，展开该件的工序和检测结果。",
}
FAULTS = {"alarm-error": "u2", "alarm-timeout": "u2", "conflict": "u1"}
SAMPLE_NAMES = {
    "u1": "DM 系列 · 班次对账", "u2": "DM 系列 · 减产分析", "u3": "DM-02 · 单件追溯",
    "alarm-error": "减产分析 · 告警异常", "alarm-timeout": "减产分析 · 告警超时",
    "conflict": "班次对账 · 合计冲突",
}
REPLAY_STEP_SECONDS = 0.55


class PacedReplay(ScriptedAnalyst):
    """只给工作台回放留出观察与停止的时间。实时模型、工具及 SSE 不加延时。"""

    async def chat_stream(self, *args, **kwargs):
        await asyncio.sleep(REPLAY_STEP_SECONDS)
        async for part in super().chat_stream(*args, **kwargs):
            yield part


@dataclass
class Job:
    service: RunService
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()


_ABSOLUTE_QUERY = re.compile(
    r"\d{4}-\d{2}-\d{2}\s*(?:[一二三夜123]班|班次\s*[123])\s*"
    r"(?:[A-Z0-9_]{1,40}-?\s*系列|DM-\d{2}|全部设备|所有设备|全厂)\s*"
    r"(?:产量|计划|合格数|OEE|总量|合计)(?:是多少|多少)?[?？。]?", re.I,
)


def _explicit(plan, original=""):
    """保存可独立解析的范围，重试短追问不依赖后来出现的消息。"""
    # 保留自足、白名单内的绝对日期原问，因重复提问而产生的两轮不能去重。
    # 相对时间、短追问或任意自由文本仍只保存已经解析的范围。
    if plan.intent == "U1" and _ABSOLUTE_QUERY.fullmatch(original):
        return original
    query = plan.current
    if isinstance(query, Records):
        part = plan.part_id or ""
        action = {"count": "统计", "count_nok": "统计 NOK", "first_nok": "第一条 NOK"}.get(plan.action, "")
        return f"{plan.day} {query.locationId} {action}过站记录 {part}".strip()
    if isinstance(query, Trend):
        purpose = "是否连续下降" if plan.action == "continuity" else "产量趋势"
        return f"{query.startDate} 至 {query.endDate} 班次{query.shiftId} {query.locationId} {purpose}"
    if isinstance(query, ByDevice):
        device = f"{query.locationPrefix[:-1]} 系列" if query.locationPrefix else "全部设备"
    else:
        device = query.locationId
    if isinstance(query, Alarms):
        action = "告警排行"
    elif plan.previous:
        purpose = {"metrics": "产量", "matched": "哪台减产"}.get(plan.action, "减产")
        action = f"与 {plan.previous} 对比{purpose}"
    else:
        action = "产量和告警" if plan.action == "with_alarm" else "产量"
    return f"{plan.day} 班次{query.shiftId} {device} {action}"


def _part(question):
    matches = set(re.findall(r"\bDEMO-P[0-9]+\b", question.upper(), re.ASCII))
    if len(matches) > 1 or matches - DEMO_ACCESS.full_parts:
        raise Clarify("该编号不在可追溯的合成样例中。可查询 6 月 2 日 DM-02 的 DEMO-P07。")
    if not matches and re.search(r"产品编号|件号|DEMO-|[A-Z]+-?P\d+", question, re.I):
        raise Clarify("请指定样例产品编号，例如 DEMO-P07。")
    return next(iter(matches), None)


def _supplement(previous, question):
    if not previous or not previous.snapshot.get("needs_scope"):
        return question
    # 仅把范围短句接在待澄清的问题后，新的业务问题独立解析。
    if re.search(r"产量|生产|对账|减产|对比|告警|OEE|NOK|追溯|过站|检测|计划|工序", question, re.I):
        return question
    return previous.resolved + " " + question


_CITATION = re.compile(
    r"(?:前面|上面|刚才|上次|上轮)?的?(?:OEE)?(?:为|是)?(\d{1,3}(?:\.\d{1,4})?)[%％]"
    r"(?:的)?(?:取自哪里|来自哪里|从哪来|怎么来的|来源|依据|出处)(?:是什么)?[?？。]?", re.I,
)


async def _reference(db, owner, sid, value):
    """只回指本会话最近一份已发布报告中的唯一 OEE 证据。不把它当成本次查询。"""
    recent = (select(runs.c.id).join(reports, reports.c.run_id == runs.c.id)
              .where(runs.c.owner == owner, runs.c.session_id == sid, runs.c.status.in_(("completed", "partial")))
              .order_by(runs.c.created_at.desc()).limit(1).scalar_subquery())
    latest = (await db.execute(select(reports.c.body, runs.c.snapshot)
                               .join(runs, reports.c.run_id == runs.c.id).where(reports.c.run_id == recent))).first()
    found = [] if not latest else [c for c in latest.body["claims"]
                                   if c["section"] == "production" and c["kind"] == "observed"
                                   and c["metric"] == "oee_rate" and c["unit"] == "%" and c["value"] == value]
    if len(found) != 1:
        raise Clarify("上份报告中没有唯一匹配的 OEE 证据。请打开原报告，按设备和工作日查看引用。")
    claim = found[0]
    (eid,) = claim["evidence_ids"]
    origin = latest.snapshot
    fact = await db.scalar(select(evidence.c.body).where(
        evidence.c.run_id == origin["run_id"], evidence.c.eid == eid))
    if not fact or fact["run_id"] != origin["run_id"] or fact["value"] != value or fact["metric"] != "oee_rate":
        raise Clarify("无法核对原始引用，请重新查询该设备和工作日。")
    ref = dict(run_id=fact["run_id"], id=eid, claim=claim, mode=origin["mode"], variant=origin["variant"])
    return dict(status="completed", scope=fact["scope"], reference=ref,
                notice=f"上份报告的 OEE 来自 {fact['source_path']} [{fact['id']}]。"
                       "这是服务端汇总值，未提供计算所需的原始分母。")


class Workspace:
    def __init__(self, chat):
        self.chat = chat
        self.journal = Journal()
        self.jobs: dict[str, Job] = {}
        self.analyst = chat.analyst
        self.services = {"default": chat.services["demo"]}
        if self.analyst.mode == "replay":
            self.analyst = replace(self.analyst, provider=PacedReplay())

    @asynccontextmanager
    async def open(self):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(self.journal.open())
            if self.analyst.mode == "replay":
                for fault in FAULTS:
                    registry = FactoryToolRegistry.for_reader(FixtureReader(fault=fault))
                    stack.callback(registry.clear)
                    self.services[fault] = RunService(registry)
                    stack.push_async_callback(self.services[fault].aclose)
            purge = asyncio.create_task(self._purge())
            try:
                yield self
            finally:
                purge.cancel()
                await asyncio.gather(purge, return_exceptions=True)
                await asyncio.gather(*(self._stop(rid, job) for rid, job in list(self.jobs.items())))

    async def _purge(self):
        while True:
            await asyncio.sleep(3600)
            await self.journal.purge()

    def info(self):
        return dict(mode=self.analyst.mode, variant=self.analyst.variant, today=self.chat.today.isoformat(),
                    source=FixtureReader.source, retention_days=RETENTION_DAYS, samples=QUESTIONS,
                    traceable_parts=sorted(DEMO_ACCESS.full_parts),
                    scenarios=list(FAULTS) if self.analyst.mode == "replay" else [])

    async def _prepare(self, db, owner, sid, question):
        part = _part(question)
        if part:
            question = re.sub(re.escape(part), "", question, flags=re.I) + " 过站"
        history = await SessionManager(db, owner_id=owner).get_messages(sid, limit=16)
        plan, context = prepare_turn([{"role": m.role, "content": m.content} for m in history], question,
                                     today=self.chat.today, calendar=self.chat.calendar)
        if plan.day not in DEMO_ACCESS.days or (plan.previous and plan.previous not in DEMO_ACCESS.days):
            raise Clarify("合成数据覆盖 2026 年 6 月 1 日至 3 日，请调整日期。")
        return replace(plan, part_id=part), context

    async def start(self, owner, body):
        sid, key = body.session_id, body.client_request_id
        sample = body.sample_id
        scenario = FAULTS.get(sample, sample)
        if sample and (scenario not in QUESTIONS or (sample in FAULTS and sample not in self.services)):
            raise Conflict("此示例不可用。")
        question = QUESTIONS[scenario] if sample else body.question
        signature = json.dumps([body.question, sample, body.retry_of], ensure_ascii=False)
        fingerprint = hashlib.sha256(signature.encode()).hexdigest()
        async with self.journal.transaction() as db:
            session = await require_session(db, owner, sid)
            same_session = select(runs).where(runs.c.session_id == sid)
            existing = (await db.execute(same_session.where(runs.c.request_key == key))).first()
            if existing:
                if existing.fingerprint != fingerprint:
                    raise Conflict("该请求键已用于其他问题。")
                return existing.snapshot
            last = (await db.execute(same_session.order_by(runs.c.created_at.desc()).limit(1))).first()
            if last and last.status in ACTIVE:
                raise Conflict("该会话已有任务运行中。")
            if body.retry_of:
                prior = await require_run(db, owner, body.retry_of)
                if prior.session_id != sid:
                    raise Missing
                if (prior.status in (*ACTIVE, "completed", "clarification")
                        or question != prior.snapshot["question"] or sample):
                    raise Conflict("请使用原任务的问题重试。")
                effective = prior.resolved
            else:
                effective = question if sample else _supplement(last, question)
            rid, trace = uuid4().hex, uuid4().hex
            now = utcnow()
            snapshot = dict(run_id=rid, session_id=sid, question=question, sample_id=sample, seq=0,
                            retry_of=body.retry_of, created_at=now.isoformat(), status="queued", steps=[],
                            mode=self.analyst.mode, variant=None, scope={}, previous=None,
                            intent=None, has_report=False, needs_scope=False, notice="")
            plan = None
            resolved = effective[:512]
            try:
                if citation := _CITATION.fullmatch(re.sub(r"\s+", "", effective)):
                    snapshot.update(await _reference(db, owner, sid, float(citation[1])))
                else:
                    plan, context = await self._prepare(db, owner, sid, effective)
            except Capability as exc:
                snapshot.update(status="completed", notice=str(exc), capability={"operations": False})
            except Clarify as exc:
                snapshot.update(status="clarification", notice=str(exc), needs_scope=isinstance(exc, NeedsScope))
            if plan:
                resolved = _explicit(plan, effective)
                snapshot.update(variant=self.analyst.variant_for(plan), intent=plan.intent, previous=plan.previous, scope={
                    "date_basis": plan.current.date_basis, **plan.current.model_dump(exclude_none=True),
                })
            config = dict(mode=self.analyst.mode, variant=snapshot["variant"], source=FixtureReader.source,
                          trace_id=trace, model=self.analyst.provider.default_model, scenario=sample)
            if not last:
                session.name = SAMPLE_NAMES.get(sample, question[:40])
            snapshot["session_name"] = session.name
            session.updated_at = now
            await db.execute(insert(runs).values(
                id=rid, session_id=sid, owner=owner, request_key=key, fingerprint=fingerprint,
                config=config, resolved=resolved, status=snapshot["status"], snapshot=snapshot,
                created_at=snapshot["created_at"],
            ))
            snapshot = await append(db, snapshot)
        if plan:
            job = self.jobs[rid] = Job(self.services.get(sample, self.services["default"]))
            job.task = asyncio.create_task(self._drive(job, owner, snapshot, plan, context, trace),
                                           name=f"workspace:{rid}")
        return snapshot

    async def _save_report(self, db, row, report):
        if report.run_id != row.id:
            raise ValueError("跨运行报告")
        public, facts = public_report(report)
        await db.execute(insert(reports).values(run_id=row.id, version=1, body=public))
        if facts:
            await db.execute(insert(evidence), [{"run_id": row.id, "eid": f["id"], "body": f} for f in facts])
        # 只有核验成功、成对的消息可供下一轮消解条件。
        db.add(Message(session_id=row.session_id, role="user", content=row.resolved))
        db.add(Message(session_id=row.session_id, role="assistant", content=report.status))

    async def _drive(self, job, owner, snapshot, plan, context, trace):
        rid = snapshot["run_id"]
        progress = Progress(plan, trace)
        try:
            run = self.analyst.submit(job.service, snapshot["session_id"], snapshot["question"],
                                      plan, context, run_id=rid)
            async for batch in run.updates():
                terminal = batch[-1]["kind"] == "terminal"
                progress.apply(batch, run)
                async with self.journal.transaction() as db:
                    row = await require_run(db, owner, rid)
                    if progress.log:
                        await db.execute(insert(attempts), progress.log)
                        progress.log.clear()
                    if row.status == "stopping":
                        if not terminal:
                            continue
                        current = stopped(row.snapshot, "cancelled", "任务已停止。")
                    else:
                        current = progress.update(row.snapshot, run, terminal)
                    if current["has_report"]:
                        await self._save_report(db, row, run.turn.report)
                    if current != row.snapshot:
                        await append(db, current)
                job.notify()
        except Exception as exc:
            logging.getLogger(__name__).warning("工作台运行中止 (%s)", type(exc).__name__)
            await job.service.cancel(rid)
            async with self.journal.transaction() as db:
                row = await require_run(db, owner, rid)
                if row.status in ACTIVE:
                    cancelled = row.status == "stopping"
                    await append(db, stopped(row.snapshot, "cancelled" if cancelled else "failed",
                                             "任务已停止。" if cancelled else "运行失败，请重试。"))
        finally:
            self.jobs.pop(rid, None)
            job.notify()

    async def _stop(self, rid, job):
        await job.service.cancel(rid)
        await job.task

    async def cancel(self, owner, rid):
        async with self.journal.transaction() as db:
            row = await require_run(db, owner, rid)
            if row.status not in ACTIVE:
                return row.snapshot
            if row.status != "stopping":
                await append(db, {**row.snapshot, "status": "stopping"})
        job = self.jobs.get(rid)
        if job:
            job.notify()
            await asyncio.shield(self._stop(rid, job))
        return await self.journal.snapshot(owner, rid)
