"""从同一份可复算的结论生成 Markdown 表格。图表数据由 Report.chart 提供。"""

from collections import defaultdict
from html import escape

from .claims import Report


def _cell(value):
    text = escape(str(value)).replace("\r", " ").replace("\n", " ")
    # 外部参数名、计量单位和告警标识只作文字展示，不能插入链接或图表块。
    return text.translate({ord(c): f"&#{ord(c)};" for c in "|[]`\\"})


def _number(value, *, signed=False, precision=2):
    if value is None:
        return "不可计算"
    signed = signed and value != 0
    if isinstance(value, int):
        return format(value, "+d" if signed else "d")
    return format(value, ("+" if signed else "") + f".{precision}f")


def markdown(report: Report) -> str:
    grouped = defaultdict(lambda: defaultdict(dict))
    evidence = {e.id: e for e in report.evidence}
    for claim in report.claims:
        grouped[claim.section][claim.subject][claim.metric] = claim

    def refs(*claims):
        return " ".join(f"[{ref}]" for ref in dict.fromkeys(i for c in claims for i in c.evidence_ids))

    def values(claim):
        return [evidence[i].value for i in claim.evidence_ids]

    source = report.evidence[0].source if report.evidence else "无可引用数据"
    lines = ["# FactoryMind 生产核算", "", f"状态 **{report.status}** · 来源 `{source}`", ""]
    production = grouped["production"]
    if production:
        # 并行读取可能先收到对照日。表头必须绑定当期结论引用的证据。
        total = production.get("合计") or next(iter(production.values()))
        scope = evidence[total["has_data"].evidence_ids[0]].scope
        lines += [
            f"## 班次对账 · {scope['date']} · 班次 {scope['shiftId']} · "
            f"{scope.get('locationId') or scope.get('locationPrefix') or '全部设备'}",
            "",
            "按 working_day 核算，合计取服务端汇总。",
            "",
        ]
        if not total["has_data"].value:
            lines += [f"没有匹配记录。{refs(total['has_data'])}", ""]
        else:
            plan, actual = total["plan_count"], total["part_count"]
            gap, oee = total["plan_gap"], total["oee_rate"]
            difference = (
                "达到计划"
                if not gap.value
                else f"比计划{'少' if gap.value > 0 else '多'} {abs(gap.value)} 件"
            )
            rate = "不可计算" if oee.value is None else f"{oee.value:.2f}%"
            lines += [
                f"计划 {plan.value} 件，实际 **{actual.value} 件**，{difference}。"
                f"总 OEE **{rate}**。{refs(plan, actual, oee)}",
                "",
                "| 设备 | 计划（件） | 产量（件） | 计划差额（件） | OK | NOK | OEE（%） | 节拍（秒/件） | 依据 |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
            for subject, row in production.items():
                fields = [
                    row[m]
                    for m in (
                        "plan_count",
                        "part_count",
                        "plan_gap",
                        "ok_count",
                        "nok_count",
                        "oee_rate",
                        "cycle_time",
                    )
                ]
                cells = " | ".join(_number(c.value) for c in fields)
                lines.append(f"| {_cell(subject)} | {cells} | {refs(*fields)} |")
            lines += ["", "计划差额按计划减产量计算。OEE 已是百分数，不能对设备百分数取平均。", ""]

    comparison = grouped["comparison"]
    if comparison:
        base = (comparison.get("合计") or next(iter(comparison.values())))["part_delta"]
        days = [evidence[i].scope["date"] for i in base.evidence_ids]
        lines += [
            f"## 同班对比 · {days[0]} → {days[1]}",
            "",
            "| 设备 | 产量（件） | 变化（件） | 合格占比（%） | 占比变化（百分点） | OEE 变化（百分点） | 依据 |",
            "| --- | --- | ---: | --- | ---: | ---: | --- |",
        ]
        for subject, row in comparison.items():
            delta = row["part_delta"]
            first, last = values(delta)
            a, b = row["ok_share"].value, production[subject]["ok_share"].value
            lines.append(
                f"| {_cell(subject)} | {first} → {last} | {_number(delta.value, signed=True)} "
                f"| {_number(a)} → {_number(b)} | {_number(row['share_delta'].value, signed=True)} "
                f"| {_number(row['oee_delta'].value, signed=True)} | {refs(*row.values())} |"
            )
        lines += ["", "合格占比按 OK 数除以产量计算，变化量在舍入前求差。", ""]
        comparable = [
            row["part_delta"]
            for label, row in comparison.items()
            if label not in ("合计", "未归属设备") and row["part_delta"].value < 0
        ]
        if comparable:
            drop = min(c.value for c in comparable)
            largest = [c for c in comparable if c.value == drop]
            names = "、".join(_cell(c.subject) for c in largest)
            lines += [f"可比设备中，{names} 减产最多，减少 {-drop} 件。{refs(*largest)}", ""]
            for leader in largest:
                oee = comparison[leader.subject]["oee_delta"]
                if oee.value is not None and oee.value != 0:
                    direction = "下降" if oee.value < 0 else "上升"
                    lines += [
                        f"{_cell(leader.subject)} 的 OEE {direction} {abs(oee.value):g} 个百分点。{refs(oee)}", ""
                    ]

    if grouped["trend"]:
        endpoints = grouped["trend"].pop("首尾", None)
        if endpoints:
            delta = endpoints["part_delta"]
            lines += [f"首尾产量变化 {_number(delta.value, signed=True)} 件。{refs(delta)}", ""]
        lines += [
            "## 工作日产量趋势", "",
            "| 工作日 | 产量（件） | OK | NOK | OEE（%） | 依据 |",
            "| --- | ---: | ---: | ---: | ---: | --- |",
        ]
        for day, row in grouped["trend"].items():
            cells = " | ".join(_number(row[k].value) for k in ("part_count", "ok_count", "nok_count", "oee_rate"))
            lines.append(f"| {_cell(day)} | {cells} | {refs(*row.values())} |")
        lines.append("")

    if grouped["alarms"]:
        lines += [
            "## 告警排行",
            "",
            "| 设备及名次 | 编号 | 累计秒数 | 次数 | 相对最长项（%） | 依据 |",
            "| --- | --- | ---: | ---: | ---: | --- |",
        ]
        for label, row in grouped["alarms"].items():
            lines.append(
                f"| {_cell(label)} | {_cell(row['alarm_id'].value or '未提供')} "
                f"| {row['duration'].value:g} | {row['alarm_count'].value} "
                f"| {row['relative_duration'].value:g} | {refs(*row.values())} |"
            )
        lines.append("")

    trace = grouped["trace"]
    if trace:
        counts = trace.pop("已查范围")
        scope = next(e.scope for e in report.evidence if e.tool == "production_records")
        if "record_total" in counts:
            summary = "已查范围没有匹配的过站记录。"
        else:
            summary = f"已查 {counts['visit_count'].value} 条过站记录，涉及 {counts['unique_parts'].value} 件产品。"
        if "nok_visits" in counts:
            summary += f"其中 NOK {counts['nok_visits'].value} 条，涉及 {counts['nok_parts'].value} 件产品。"
        lines += [
            f"## 单件追溯 · {scope['locationId']} · {scope['startDate']} 至 {scope['endDate']}",
            "",
            summary + refs(*counts.values()),
            "",
        ]
        for uid, row in trace.items():
            tests = [
                c
                for c in report.claims
                if c.section == "trace" and c.subject == uid and c.metric in ("parameter", "measurement")
            ]
            parts = []
            for param, value in zip(tests[::2], tests[1::2], strict=True):
                display = f"{value.value} {value.unit}" if value.value is not None else "缺失"
                parts.append(f"{_cell(param.value)} {_cell(display)}")
            lines.append(
                f"- {_cell(row['part_id'].value)} · {_cell(uid)} · "
                f"工序 {_cell(row['process_number'].value) if row['process_number'].value is not None else '未知'} · "
                f"{row['result_date'].value} · "
                f"{_cell(row['result_state'].value or '状态未知')} · {'，'.join(parts) or '检测值缺失'} "
                f"{refs(*row.values(), *tests)}"
            )
        lines.append("")

    if report.limitations:
        lines += ["## 证据限制", "", *(f"- {_cell(note)}" for note in report.limitations), ""]
    cited = {i for c in report.claims for i in c.evidence_ids}
    if cited:
        lines += ["## 引用索引", ""]
        for e in report.evidence:
            if e.id in cited:
                span = e.scope.get("date") or e.scope.get("startDate") or e.scope.get("identNo")
                page = f" · offset={e.scope['offset']}" if "offset" in e.scope else ""
                lines.append(f"- [{e.id}] {e.tool} · {span}{page} · {e.source_path}")
    return "\n".join(lines).rstrip() + "\n"
