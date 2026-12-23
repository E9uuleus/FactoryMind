"""结论只能引用同一运行中通过核对的证据。公式和单位由代码决定。"""

from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import model_validator

from .evidence import Contract, Evidence, Value


class Claim(Contract):
    section: Literal["production", "comparison", "alarms", "trace", "trend"]
    subject: str
    kind: Literal["observed", "derived"]
    metric: str
    value: Value
    unit: str
    evidence_ids: tuple[str, ...]
    formula: str | None = None
    limitations: tuple[str, ...] = ()


def _pair(left: Evidence, right: Evidence, metrics: tuple[str, str], *, across_days=False):
    if (
        (left.metric, right.metric) != metrics
        or left.unit != right.unit
        or left.subject != right.subject
        or left.tool != right.tool
        or left.source != right.source
    ):
        raise ValueError("指标、单位、设备或来源不可比")
    if across_days:
        first, second = left.scope.copy(), right.scope.copy()
        if first.pop("date") >= second.pop("date") or first != second:
            raise ValueError("对比要求先后两个工作日、相同班次和设备范围")
    elif (
        left.scope != right.scope or left.source_path.rsplit(".", 1)[0] != right.source_path.rsplit(".", 1)[0]
    ):
        raise ValueError("同一指标的分子和分母必须来自同一行")


def _share(ok: Evidence, count: Evidence):
    _pair(ok, count, ("ok_count", "part_count"))
    return Decimal(ok.value) * 100 / count.value if count.value else None


def _round(value: Decimal | None):
    return None if value is None else float(value.quantize(Decimal("0.01"), ROUND_HALF_UP))


def _calculate(metric: str, inputs: list[Evidence]):
    if metric == "plan_gap":
        plan, count = inputs
        _pair(plan, count, ("plan_count", "part_count"))
        return plan.value - count.value, "件", "planCount - partCount"
    if metric in {"part_delta", "oee_delta"}:
        before, after = inputs
        key = "part_count" if metric == "part_delta" else "oee_rate"
        if before.tool == "production_trend":
            if (metric != "part_delta" or before.metric != key or after.metric != key or after.tool != before.tool
                    or after.source != before.source or before.scope != after.scope
                    or before.unit != "件" or before.unit != after.unit or before.subject >= after.subject
                    or before.subject != before.scope["startDate"] or after.subject != before.scope["endDate"]):
                raise ValueError("趋势首尾必须是同一范围内的起止工作日")
        else:
            _pair(before, after, (key, key), across_days=True)
        if metric == "part_delta":
            return after.value - before.value, "件", "current.partCount - previous.partCount"
        change = (
            None
            if None in (before.value, after.value)
            else Decimal(str(after.value)) - Decimal(str(before.value))
        )
        return _round(change), "个百分点", "current.oeeRate - previous.oeeRate"
    if metric == "ok_share":
        return _round(_share(*inputs)), "%", "100 × okCount / partCount"
    if metric == "share_delta":
        old_ok, old_count, new_ok, new_count = inputs
        _pair(old_count, new_count, ("part_count", "part_count"), across_days=True)
        before, after = _share(old_ok, old_count), _share(new_ok, new_count)
        change = None if None in (before, after) else after - before
        return _round(change), "个百分点", "100 × (current.OK/current.count - previous.OK/previous.count)"
    if metric in {"nok_visits", "nok_parts"}:
        key = "record_id" if metric == "nok_visits" else "part_id"
        ids = set()
        base = {k: v for k, v in inputs[0].scope.items() if k != "offset"}
        for identity, state in zip(inputs[::2], inputs[1::2], strict=True):
            if (identity.tool != "production_records" or state.tool != identity.tool
                    or identity.subject != state.subject or identity.scope != state.scope
                    or identity.source_path.rsplit(".", 1)[0] != state.source_path.rsplit(".", 1)[0]
                    or {k: v for k, v in identity.scope.items() if k != "offset"} != base
                    or identity.metric != key or state.metric != "result_state"):
                raise ValueError("NOK 计数需要同一条过站记录的标识和状态")
            if state.value == "NOK":
                ids.add(identity.value)
        return len(ids), "条" if key == "record_id" else "件", f"count(distinct {key} where resultState = NOK)"
    if metric in {"visit_count", "unique_parts"}:
        key = "record_id" if metric == "visit_count" else "part_id"

        def window(e):
            return {k: v for k, v in e.scope.items() if k != "offset"}

        if any(
            e.metric != key or e.tool != "production_records" or window(e) != window(inputs[0])
            for e in inputs
        ):
            raise ValueError("不是同一批次的过站证据")
        return len({e.value for e in inputs}), "条" if key == "record_id" else "件", f"count(distinct {key})"
    raise ValueError("未知公式")


def derive(section, subject, metric, *inputs: Evidence) -> Claim:
    value, unit, formula = _calculate(metric, list(inputs))
    return Claim(
        section=section,
        subject=subject,
        kind="derived",
        metric=metric,
        unit=unit,
        value=value,
        formula=formula,
        evidence_ids=tuple(e.id for e in inputs),
    )


class Report(Contract):
    run_id: str
    status: Literal["completed", "partial", "failed", "unknown", "cancelled"]
    claims: list[Claim]
    evidence: list[Evidence]
    calls: list[dict]
    limitations: list[str]
    chart: list[dict] | None = None

    @model_validator(mode="after")
    def check_claims(self):
        index = {e.id: e for e in self.evidence}
        if len(index) != len(self.evidence) or any(e.run_id != self.run_id for e in self.evidence):
            raise ValueError("证据重复或跨运行")
        for claim in self.claims:
            if not claim.evidence_ids or any(i not in index for i in claim.evidence_ids):
                raise ValueError("证据缺失")
            inputs = [index[i] for i in claim.evidence_ids]
            if claim.section in ("production", "comparison"):
                if any(
                    e.tool not in {"production_by_device", "production_summary"}
                    or (e.subject or "合计") != claim.subject for e in inputs
                ):
                    raise ValueError("产量结论与设备不符")
            if claim.section == "trend":
                endpoint = claim.kind == "derived" and claim.subject == "首尾" and claim.metric == "part_delta"
                if any(e.tool != "production_trend" or (not endpoint and e.subject != claim.subject) for e in inputs):
                    raise ValueError("趋势日期与证据不符")
            if claim.section == "alarms" and any(
                e.tool != "alarm_summary" or e.subject != claim.subject.rsplit(" #", 1)[0] for e in inputs
            ):
                raise ValueError("告警设备不符")
            if claim.kind == "observed":
                (item,) = inputs
                if claim.section == "trace" and item.subject != claim.subject:
                    raise ValueError("过站记录不符")
                expected = (item.metric, item.value, item.unit, None)
            else:
                expected = (claim.metric, *_calculate(claim.metric, inputs))
            if (
                type(claim.value) is not type(expected[1])
                or (claim.metric, claim.value, claim.unit, claim.formula) != expected
            ):
                raise ValueError("数值、公式或单位与证据不符")
        rows = self._chart()
        if self.chart is not None and self.chart != rows:
            raise ValueError("图表与核算结论不符")
        object.__setattr__(self, "chart", rows)
        return self

    def _chart(self) -> list[dict]:
        """仅展示可核对的分项。不把合计当成设备，也不把缺报填零。"""
        rows = {}
        for c in self.claims:
            if c.section == "production" and c.subject != "合计" and c.metric in ("part_count", "plan_count"):
                rows.setdefault(c.subject, {"device": c.subject})[c.metric] = c.value
        return list(rows.values())
