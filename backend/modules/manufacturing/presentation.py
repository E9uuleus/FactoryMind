"""把 RunContext 的白名单事件和经校验的 Report 投影成独立工作台的数据。"""

from collections import Counter

from .claims import Report
from .dialogue import Plan
from .journal import stopped


TOOL_NAMES = {
    "production_by_device": "按设备核对产量",
    "production_summary": "核对单机产量",
    "production_trend": "核对工作日产量趋势",
    "alarm_summary": "查询告警排行",
    "production_records": "查找过站记录",
    "part_details": "核对工序与检测值",
}
NOTICES = {
    "partial": "部分证据缺失，已保留核验通过的结果。",
    "cancelled": "任务已停止。",
    "timed_out": "运行超时，请重试。",
    "budget_exhausted": "已达到运行限额。",
    "failed": "未能核验结果，请检查查询范围或重试。",
}


def public_report(report: Report):
    # 保留可点击的引用。旧日数值只能取差值公式引用的同口径原字段。
    facts = {e.id: e.model_dump(mode="json") for e in report.evidence}
    result = report.model_dump(mode="json", exclude={"calls", "evidence", "chart"})
    used = set()
    for claim in result["claims"]:
        ids = claim["evidence_ids"]
        used.update(ids)
        if claim["metric"] in {"part_delta", "oee_delta"}:
            claim["values"] = [facts[eid]["value"] for eid in ids]
    return result, [fact for eid, fact in facts.items() if eid in used]


class Progress:
    """同一次执行的工具尝试和模型用量各记一行，不发送内部提示、原始工具响应或异常。"""

    def __init__(self, plan: Plan, trace_id: str):
        self.trace_id = trace_id
        self.scope = dict(date_basis=plan.current.date_basis, **plan.current.model_dump(exclude_none=True))
        self.steps = {}
        self.calls = Counter()
        self.starts = {}
        self.log = []

    def _record(self, event, key, status, tokens=None, duration=None):
        entry = self.starts.pop(key)
        if duration is None:
            duration = max(0, (event["elapsed_ns"] - entry["start"]) // 1_000_000)
        self.log.append(dict(run_id=event["run_id"], seq=event["seq"], body={
            "trace_id": self.trace_id, "run_id": event["run_id"], "node_id": event["node_id"],
            "attempt": entry["ordinal"], "duration_ms": duration, "status": status, "tool": entry["tool"],
            "scope": entry["scope"], "tokens": tokens,
        }))
        if key in self.steps:
            self.steps[key].update(status=status, duration_ms=duration)

    def apply(self, batch, run):
        checks = {c["event"]["attempt_id"]: c for c in run.turn.builder.calls}
        for event in batch:
            kind = event["kind"]
            node = event.get("node_id")
            if kind == "model_dispatch":
                self.calls[node] += 1
                self.starts[node] = dict(start=event["elapsed_ns"], scope=self.scope, tool=None,
                                         ordinal=self.calls[node])
                self.steps.setdefault("plan", {"label": "解析查询范围", "status": "completed"})
            elif kind == "model_request":
                self._record(event, node, "completed" if not run.reason else run.state, event["tokens"])
            elif kind == "tool_dispatch":
                name, scope = event["tool"], event["scope"]
                key = (event["operation_id"], event["ordinal"])
                self.starts[key] = dict(start=event["elapsed_ns"], scope=scope, tool=name, ordinal=event["ordinal"])
                self.steps[key] = dict(label=TOOL_NAMES[name], tool=name, status="running", scope=scope,
                                       attempt=event["ordinal"])
            elif kind == "tool_attempt":
                attempt = event["attempt"]
                key = (attempt["operation_id"], attempt["attempt_ordinal"])
                check = checks.get(attempt["attempt_id"], {})
                if attempt["state"] == "CANCELLED":
                    status = "cancelled"
                elif (attempt["state"] != "SUCCEEDED" or check.get("status") == "error"
                      or check.get("coverage") in {"conflict", "unknown"}):
                    status = "failed"
                else:
                    status = "completed"
                self._record(event, key, status, duration=attempt["duration_ms"])
            elif kind == "node_completed" and node == "locate":
                self.steps[node] = {"label": "定位减产设备", "status": "completed"}
            elif kind == "report_ready":
                self.steps["report"] = {"label": "核验证据与结论", "status": event["status"]}

    def update(self, snapshot, run, terminal):
        result = {**snapshot, "steps": list(self.steps.values())}
        if not terminal:
            return {**result, "status": "running"}
        status = run.state
        if status in {"completed", "partial"} and run.turn.parts and run.turn.report:
            return {**result, "status": status, "has_report": True, "notice": NOTICES.get(status, "")}
        notice = NOTICES.get(status, NOTICES["failed"])
        if status == "failed" and any(c["coverage"] == "conflict" for c in run.turn.builder.calls):
            notice = "设备明细与合计冲突，未发布报告。"
        elif status == "failed" and any(
            (c.get("error") or {}).get("code") == "RESULT_CONTRACT" for c in run.turn.builder.calls
        ):
            notice = "数据响应契约错误，字段缺失或范围不匹配，未发布报告。"
        return stopped(result, status, notice)
