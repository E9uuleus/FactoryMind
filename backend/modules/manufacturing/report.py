"""核算器声明每批独立查询。串行与工作流共用对账、定位、复核和追溯规则。"""

from datetime import date
import re

from backend.modules.bacs.queries import Alarms, ByDevice, PartDetails, Query, Records, Summary, Trend
from backend.modules.tools.execution import ExecutionState
from backend.modules.tools.outcome_projection import project_attempt
from backend.modules.tools.setup import FactoryToolRegistry

from .claims import Claim, Report, derive
from .evidence import Evidence, ToolData


class _Stop(Exception):
    pass


def _at(result: ToolData, path: str) -> Evidence:
    return next(e for e in result.evidence if e.source_path == "data." + path.lstrip("."))


def _devices(result: ToolData):
    return {row["locationId"] or "未归属设备": f"items[{i}]" for i, row in enumerate(result.data["items"])}


def supports_trend(previous: str, current: str) -> bool:
    return (date.fromisoformat(current) - date.fromisoformat(previous)).days < 31


class ReportBuilder:
    def __init__(self, tools: FactoryToolRegistry, *, part_id: str | None = None, action="standard"):
        self.action = action
        self.answered_with_gap = False
        self.part_id = part_id
        self.tools = tools
        self.run_id = tools.book.run_id
        self.claims: list[Claim] = []
        self.evidence: list[Evidence] = []
        self.calls = []
        self.notes = []
        self.incomplete = False
        self.terminal = None

    def gap(self, text: str):
        self.incomplete = True
        self.notes.append(text)

    async def call(self, query: Query) -> ToolData | None:
        tool = self.tools.get_tool(query.tool)
        if tool is None:
            self.gap(f"{query.tool} 未获授权或已关闭，未发起查询。")
            return None
        outcome = await self.tools.execute_outcome(
            query.tool,
            query.model_dump(exclude_none=True),
            correlation_id=self.run_id,
        )
        return self.accept(query, outcome, project_attempt(outcome, source="factorymind.s2"))

    def accept(self, query: Query, outcome, event: dict) -> ToolData | None:
        tool = self.tools.get_tool(query.tool)
        if not tool:
            raise ValueError("工具授权已失效")
        call = dict(event=event, coverage="unknown", status="error", error=None)
        self.calls.append(call)
        if outcome.state is not ExecutionState.SUCCEEDED:
            code = outcome.error_category.value
            message = f"{query.tool} 查询失败（{code}），缺少相关证据。"
            if re.fullmatch(r"Core 业务失败（code=[0-9]{3}）", outcome.display_text):
                message = f"{query.tool} {outcome.display_text}，缺少相关证据。"
            call["error"] = dict(code=code, retryable=outcome.retryable, safe_message=message)
            self.gap(message)
            if outcome.state in (ExecutionState.CANCELLED, ExecutionState.UNKNOWN_OUTCOME):
                self.terminal = "cancelled" if outcome.state is ExecutionState.CANCELLED else "unknown"
                call["status"] = self.terminal
                raise _Stop
            return None
        try:
            result = ToolData.model_validate_json(outcome.output)
            if (
                result.tool != query.tool
                or result.run_id != self.run_id
                or result.source != tool.reader.source
                or result.scope != {"date_basis": query.date_basis, **query.model_dump(exclude_none=True)}
            ):
                raise ValueError("证据范围不符")
        except (ValueError, TypeError, KeyError):
            message = f"{query.tool} 证据格式或查询范围不符。"
            call["error"] = dict(code="RESULT_CONTRACT", retryable=False, safe_message=message)
            self.gap(message)
            return None
        call.update(status="ok", coverage=result.coverage)
        self.notes.extend(result.limitations)
        if result.coverage != "complete":
            # 接口仍报告 partial。只有完整、稳定地收齐所有行，且唯一问题是相同 UID
            # 重复时，才能准确回答“去重后有多少条”。不放宽工序明细或截断分页。
            data = result.data
            if (self.action in {"count", "count_nok"} and isinstance(query, Records)
                    and result.coverage == "partial" and data["duplicates"] > 0
                    and not data["total_changed"] and not data["truncated"]
                    and data["received"] == data["total"] and len(result.limitations) == 1):
                self.answered_with_gap = True
            elif (self.action == "continuity" and isinstance(query, Trend) and result.coverage == "partial"
                  and len(result.limitations) == 1 and len(data["items"]) >= 2
                  and data["items"][0]["workingDay"] == query.startDate
                  and data["items"][-1]["workingDay"] == query.endDate):
                # “是否连续”可以回答为无法证实，两个端点均需有凭据。完整逐日报表仍为 partial。
                self.answered_with_gap = True
            else:
                self.incomplete = True
        if result.coverage in {"unknown", "conflict"}:
            return None
        self.evidence.extend(result.evidence)
        return result

    def observe(self, section: str, subject: str, *items: Evidence):
        for item in items:
            self.claims.append(
                Claim(
                    section=section,
                    subject=subject,
                    kind="observed",
                    metric=item.metric,
                    value=item.value,
                    unit=item.unit,
                    evidence_ids=(item.id,),
                )
            )

    def production(self, current: ToolData):
        single = current.tool == Summary.tool
        if single and not current.data["hasData"]:
            self.observe("production", current.scope["locationId"], _at(current, "hasData"))
            return
        if not current.data["hasData"]:
            self.observe("production", "合计", _at(current, "total.hasData"))
            return
        if not single and self.action == "standard":
            self.notes.append("合计 OEE 引用服务端汇总，缺少原始分母，不能对设备 OEE 取算术平均或自行复算。")
        if single and current.data["partCount"] == 0:
            self.notes.append("有记录但产量为零，无法据此判定是否开工或停机。")
        subjects = {current.scope["locationId"]: ""} if single else {**_devices(current), "合计": "total"}
        for subject, path in subjects.items():
            rows = [e for e in current.evidence if single or e.source_path.startswith(f"data.{path}.")]
            self.observe("production", subject, *rows)
            count = _at(current, path + ".partCount")
            self.claims.append(
                derive("production", subject, "plan_gap", _at(current, path + ".planCount"), count)
            )
            self.claims.append(
                derive("production", subject, "ok_share", _at(current, path + ".okCount"), count)
            )

    def compare(self, current: ToolData, query: ByDevice | Summary, previous: str, before: ToolData | None):
        if not before:
            return
        if not before.data["hasData"]:
            self.gap("对照工作日没有匹配记录，不能按零计算变化。")
            return
        single = isinstance(query, Summary)
        old, new = ({query.locationId: ""}, {query.locationId: ""}) if single else (_devices(before), _devices(current))
        matched = (old.keys() & new.keys()) - {"未归属设备"}
        for label in sorted(set(old) ^ set(new)):
            change = "前期出现，当期缺报" if label in old else "当期出现，属于新增记录"
            message = f"{label} 仅在{change}，不纳入同设备比较。"
            if self.action == "matched" and matched:
                self.notes.append(message)
            else:
                self.gap(message)
        changes = {}
        for label in ([query.locationId] if single else ["合计", *sorted(old.keys() & new.keys())]):
            a, b = ("total", "total") if label == "合计" else (old[label], new[label])
            x, y = _at(before, a + ".partCount"), _at(current, b + ".partCount")
            change = derive("comparison", label, "part_delta", x, y)
            self.claims.extend(
                (
                    change,
                    derive("comparison", label, "ok_share", _at(before, a + ".okCount"), x),
                    derive(
                        "comparison",
                        label,
                        "oee_delta",
                        _at(before, a + ".oeeRate"),
                        _at(current, b + ".oeeRate"),
                    ),
                    derive(
                        "comparison",
                        label,
                        "share_delta",
                        _at(before, a + ".okCount"),
                        x,
                        _at(current, b + ".okCount"),
                        y,
                    ),
                )
            )
            if label not in ("合计", "未归属设备") and change.value < 0:
                changes[label] = change.value
        if not changes or self.action == "metrics":
            return
        minimum = min(changes.values())
        leaders = [k for k, value in changes.items() if value == minimum]
        if len(leaders) > 1:
            self.gap("多台设备减产并列，需指定要核查告警的设备。")
            return
        device = leaders[0]
        scope = dict(shiftId=query.shiftId, locationId=device)
        checks = []
        if not single:
            checks.append(Summary(date=query.date, **scope))
            if supports_trend(previous, query.date):
                checks.append(Trend(startDate=previous, endDate=query.date, **scope))
        checks.append(Alarms(startDate=query.date, endDate=query.date, **scope))
        results = yield tuple(checks)
        verified = {q.tool: result for q, result in zip(checks, results, strict=True)}
        if not single:
            self.cross_check(device, current, before, verified.get(Summary.tool), verified.get(Trend.tool))
        self.alarms(device, verified[Alarms.tool])

    def alarms(self, device: str, alarm: ToolData | None):
        if alarm:
            for i, _ in enumerate(alarm.data["items"]):
                fields = [e for e in alarm.evidence if e.source_path.startswith(f"data.items[{i}].")]
                self.observe("alarms", f"{device} #{i + 1}", *fields)
            if not alarm.data["items"]:
                self.notes.append(f"{device} 在查询范围内没有匹配的告警记录。")
        else:
            self.notes.append(f"{device} 的告警证据不可用，不能判断有无告警。")
        self.notes.append(
            "告警百分比相对最长项。时段可能重叠，不能相加推断停机总长，排行不足以证明减产原因。"
        )

    def cross_check(self, device, current, before, summary, trend):
        # 两次独立读取可能看到不同快照。只核对相同设备和班次，不追加到产量。
        row = next(r for r in current.data["items"] if r["locationId"] == device)
        if summary and summary.data != row:
            self.gap(f"{device} 单机摘要与设备分项不一致，需复核两个查询的快照。")
        if trend:
            points = {p["workingDay"]: p for p in trend.data["items"]}
            for result in (before, current):
                item = next(r for r in result.data["items"] if r["locationId"] == device)
                point = points.get(item["date"])
                if point and any(
                    point[k] != item[k] for k in ("partCount", "okCount", "nokCount", "oeeRate")
                ):
                    self.gap(f"{device} 趋势与系列分项不一致，需复核。")

    def trace(self, query: Records):
        self.notes.append("过站按 result_date 自然日查询，不支持按班次过滤，不能据此判定夜班或整件放行。")
        (records,) = yield (query,)
        if not records:
            return
        rows = records.data["rows"]
        if not rows:
            self.observe("trace", "已查范围", _at(records, "total"))
            return
        for key, metric in (("record_id", "visit_count"), ("part_id", "unique_parts")):
            ids = [e for e in records.evidence if e.metric == key]
            self.claims.append(derive("trace", "已查范围", metric, *ids))
        if self.action == "count_nok":
            states = {e.subject: e for e in records.evidence if e.metric == "result_state"}
            if any(e.value is None for e in states.values()):
                self.gap("部分过站状态缺失，无法确定 NOK 数量。")
                return
            for key, metric in (("record_id", "nok_visits"), ("part_id", "nok_parts")):
                pairs = [item for e in records.evidence if e.metric == key for item in (e, states[e.subject])]
                self.claims.append(derive("trace", "已查范围", metric, *pairs))
            self.notes.append("NOK 过站按记录 ID 计数，涉及产品按产品编号去重。")
        if self.action in {"count", "count_nok"}:
            return
        by_time = sorted(enumerate(rows), key=lambda pair: pair[1]["resultDate"])
        if self.part_id:
            target = next((r for _, r in by_time if r["identNo"] == self.part_id), None)
            if not target:
                self.notes.append("已查记录中没有匹配的产品编号，未查询单件详情。")
                return
        else:
            ordered = by_time if self.action == "first_nok" else reversed(by_time)
            target = next((r for _, r in ordered if r["resultState"] == "NOK"), None)
            if not target:
                for _, row in by_time:
                    uid = row["locationResultUid"]
                    self.observe("trace", uid, *[e for e in records.evidence if e.subject == uid])
                self.notes.append("仅在已查范围内未找到 NOK 记录。")
                return
        selected = {}
        for i, row in by_time:
            if row["identNo"] == target["identNo"]:
                uid = row["locationResultUid"]
                selected[uid] = row
                self.observe("trace", uid, *[e for e in records.evidence if e.subject == uid])
        (details,) = yield (PartDetails(identNo=target["identNo"]),)
        if not details:
            self.notes.append("单件详情不可用，只保留可见过站记录。")
            return
        by_uid = {row["locationResultUid"]: (i, row) for i, row in enumerate(details.data["processInfos"])}
        for uid, row in selected.items():
            if uid not in by_uid:
                self.gap(f"{uid} 缺少关联工序。")
                continue
            i, process = by_uid[uid]
            if any(
                row[k] != process[k] for k in ("locationId", "resultDate", "processNumber", "resultState")
            ):
                self.gap(f"{uid} 过站与工序信息冲突，未引用检测值。")
                continue
            for j, _ in enumerate(process["results"]):
                path = f"processInfos[{i}].results[{j}]"
                self.observe(
                    "trace", uid, _at(details, path + ".paramName"), _at(details, path + ".resultValue")
                )
        self.notes.append("检测记录未提供可核实的工艺阈值，不据此推断最终质量结论。")

    def trend(self, query: Trend, data: ToolData):
        points = data.data["items"]
        for point in points:
            day = point["workingDay"]
            self.observe("trend", day, *(e for e in data.evidence if e.subject == day))
        if (len(points) >= 2 and points[0]["workingDay"] == query.startDate
                and points[-1]["workingDay"] == query.endDate):
            self.claims.append(derive("trend", "首尾", "part_delta", _at(data, "items[0].partCount"),
                                      _at(data, f"items[{len(points)-1}].partCount")))
        if data.coverage != "complete":
            self.notes.append("工作日不完整，不能确认连续下降或连续上升。")
        elif len(points) > 1:
            changes = [b["partCount"] - a["partCount"] for a, b in zip(points, points[1:])]
            if all(v < 0 for v in changes):
                self.notes.append("已核对全部工作日，产量逐日下降。")
            elif all(v > 0 for v in changes):
                self.notes.append("已核对全部工作日，产量逐日上升。")
            else:
                self.notes.append("已核对全部工作日，产量没有持续单向变化。")

    def batches(self, current: ByDevice | Summary | Records | Alarms | Trend, previous: str | None = None):
        """已指定单机可直查排行。系列减产的后续查询必须先定位到唯一设备。"""
        if isinstance(current, Alarms):
            (alarm,) = yield (current,)
            self.alarms(current.locationId, alarm)
            return
        if isinstance(current, Trend):
            (trend,) = yield (current,)
            if trend:
                self.trend(current, trend)
            return
        if isinstance(current, Records):
            yield from self.trace(current)
            return
        queries = (current,)
        if previous:
            if previous >= current.date:
                raise ValueError("对照工作日必须早于当前工作日")
            queries += (current.model_copy(update={"date": previous}),)
        elif self.action == "with_alarm" and isinstance(current, Summary):
            queries += (Alarms(startDate=current.date, endDate=current.date, shiftId=current.shiftId,
                               locationId=current.locationId),)
        results = yield queries
        result = results[0]
        if result:
            self.production(result)
            if self.action == "with_alarm":
                self.alarms(current.locationId, results[1])
            if previous:
                if result.data["hasData"]:
                    yield from self.compare(result, current, previous, results[1])
                else:
                    self.gap("当期没有匹配记录，无法进行两日比较。")

    def requests(self, current: ByDevice | Summary | Records | Alarms | Trend, previous: str | None = None):
        """S2 和 A 逐条消费，保留当期主查询无数据时的短路行为。"""
        batches = self.batches(current, previous)
        batch = next(batches)
        while True:
            results = []
            for query in batch:
                result = yield query
                results.append(result)
                if previous and len(batch) == 2 and query is current and (not result or not result.data["hasData"]):
                    results.append(None)
                    break
            try:
                batch = batches.send(results)
            except StopIteration:
                return

    def finish(self):
        status = self.terminal or ("partial" if self.incomplete else "completed")
        if self.incomplete and not self.claims and not self.terminal:
            status = "failed"
        return Report(
            run_id=self.run_id,
            status=status,
            claims=self.claims,
            evidence=self.evidence,
            calls=self.calls,
            limitations=list(dict.fromkeys(self.notes)),
        )


async def build_report(
    tools: FactoryToolRegistry,
    current: ByDevice,
    *,
    previous: str | None = None,
    trace: Records | None = None,
) -> Report:
    """对照日必须由上层明确传入。两天均按同一班次和系列查询。"""
    run = ReportBuilder(tools.for_request())
    try:
        for first in (current, trace):
            if first is None:
                continue
            steps = run.requests(first, previous)
            try:
                query = next(steps)
                while True:
                    result = await run.call(query)
                    query = steps.send(result)
            except StopIteration:
                pass
    except _Stop:
        pass
    return run.finish()
