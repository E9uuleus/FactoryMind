"""只把通过 Report 校验的数值、表格和完整 ECharts JSON 发给用户。"""

import json

from .claims import Report
from .dialogue import Plan
from .markdown import markdown


def chart_option(report: Report) -> dict | None:
    """分类轴和各系列共用一个设备顺序，缺测保留 null。"""
    if not report.chart:
        return None
    devices = [row["device"] for row in report.chart]
    if not all(devices) or len(set(devices)) != len(devices):
        raise ValueError("设备标签缺失或重复")
    evidence = {e.id: e for e in report.evidence}
    prior, oee = {}, {}
    for claim in report.claims:
        if claim.metric == "part_delta":
            prior[claim.subject] = evidence[claim.evidence_ids[0]].value
        if claim.section == "production" and claim.metric == "oee_rate":
            oee[claim.subject] = claim.value
    series = [
        {"name": "计划", "type": "bar", "data": [r["plan_count"] for r in report.chart]},
        {"name": "产量", "type": "bar", "data": [r["part_count"] for r in report.chart]},
    ]
    if prior:
        series.append({"name": "对照日产量", "type": "bar", "data": [prior.get(d) for d in devices]})
    series.append({
        "name": "OEE", "type": "line", "yAxisIndex": 1,
        "connectNulls": False, "data": [oee[d] for d in devices],
    })
    if any(len(s["data"]) != len(devices) for s in series):
        raise ValueError("图表长度与设备标签不符")
    return {
        "tooltip": {"trigger": "axis", "renderMode": "richText"},
        "legend": {"data": [s["name"] for s in series]},
        "xAxis": {"type": "category", "data": devices},
        "yAxis": [{"type": "value", "name": "件"}, {"type": "value", "name": "OEE（%）"}],
        "series": series,
    }


def answer(report: Report, plan: Plan, *, source: str, mode: str) -> tuple[str, ...]:
    report = Report.model_validate(report.model_dump())
    if report.status not in {"completed", "partial"} or any(e.source != source for e in report.evidence):
        raise ValueError("报告未完成或证据不属于当前数据源")
    label = "合成数据" if source.startswith("fixture:") else "隔离 Core 合成数据"
    heading = f"【{label} · {'模型回放' if mode == 'replay' else '真实模型'}】{plan.summary()}"
    if plan.intent == "U1":
        subject = getattr(plan.current, "locationId", None) or "合计"
        count = next((c for c in report.claims if c.section == "production" and
                      c.subject == subject and c.metric == "part_count"), None)
        if count:
            heading += f"产量 {count.value} 件。[{count.evidence_ids[0]}]"
    elif plan.intent == "U2" and plan.previous:
        heading += "仅凭产量对比和告警排行，无法证明减产由报警导致。"
    elif plan.intent == "U3":
        heading += "过站按结果时间核对，无法据此单独筛选夜班。"
    body = "\n\n" + markdown(report).strip()
    parts = [heading, body]
    try:
        option = chart_option(report)
        if option:
            data = json.dumps(option, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            parts.append("\n\n```echarts\n" + data + "\n```")
    except (KeyError, ValueError, TypeError):
        parts.append("\n\n图表生成失败，请以核验表格为准。")
    return tuple(parts)
