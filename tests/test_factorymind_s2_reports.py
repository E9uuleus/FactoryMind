"""AT-01 ～ AT-05。独立预期与手算量只在测试中读取。"""

import asyncio
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from backend.modules.bacs.core import CoreReader
from backend.modules.bacs.fixtures import DEMO_ACCESS, FixtureReader, SAMPLE_SCOPE
from backend.modules.bacs.queries import PartDetails, Records, Trend
from backend.modules.manufacturing.__main__ import sample
from backend.modules.manufacturing.claims import Report, derive
from backend.modules.manufacturing.evidence import ToolData
from backend.modules.manufacturing.markdown import markdown
from backend.modules.manufacturing.report import build_report
from backend.modules.tools.execution import ToolResult
from backend.modules.tools.setup import FactoryToolRegistry


EXPECTED = json.loads((Path(__file__).resolve().parents[1] / "contracts/s2/expectations.json").read_bytes())[
    "report"
]
DATE = "2026-06-02"
PREVIOUS = "2026-06-01"
TRACE = Records(locationId="DM-02", startDate=DATE, endDate=DATE)


def find(report, subject, metric, section="production"):
    (claim,) = [
        c for c in report.claims if c.section == section and c.subject == subject and c.metric == metric
    ]
    return claim.value


def tools(reader):
    return FactoryToolRegistry.for_reader(reader)


def altered(tool, transform, *, access=DEMO_ACCESS):
    class Modified(FixtureReader):
        async def _fetch(self, query):
            reply = json.loads(await super()._fetch(query))
            if query.tool == tool:
                transform(reply)
            return json.dumps(reply).encode()

    return Modified(access=access)


@pytest.mark.asyncio
async def test_at01_independent_totals_no_double_count_or_weighting_error():
    r = await sample("normal")
    expected = EXPECTED
    assert r.status == "completed"
    for key, field in (
        ("产量", "part_count"),
        ("计划", "plan_count"),
        ("OK", "ok_count"),
        ("NOK", "nok_count"),
    ):
        assert find(r, "合计", field) == sum(expected[key])
    assert (
        find(r, "合计", "plan_gap") == sum(expected["计划"]) - sum(expected["产量"]) == expected["计划缺口"]
    )
    rate = (
        Decimal(sum(expected["加工秒"]))
        / sum(expected["目标秒"])
        * sum(expected["OK"])
        / sum(expected["产量"])
        * 100
    )
    assert (
        find(r, "合计", "oee_rate")
        == float(rate.quantize(Decimal("0.01"), ROUND_HALF_UP))
        == expected["总OEE"]
    )
    assert find(r, "合计", "cycle_time") == sum(expected["加工秒"]) / sum(expected["产量"])
    assert find(r, "合计", "oee_rate") != (85.75 + 67.5) / 2
    assert [x["part_count"] for x in r.chart] == expected["产量"]
    assert r.evidence[0].source_path == "data.total.partCount"
    assert r.evidence[1].source_path == "data.total.oeeRate"
    assert r.evidence[0].scope == {"date_basis": "working_day", **SAMPLE_SCOPE.model_dump()}
    assert all(e.run_id == r.run_id and e.fetched_at.tzinfo for e in r.evidence)
    assert len({c["event"]["operation_id"] for c in r.calls}) == 7
    assert all(c["event"]["correlation_id"] == r.run_id for c in r.calls)
    assert Report.model_validate_json(r.model_dump_json()) == r
    assert markdown(r) == markdown(await sample("normal"))


@pytest.mark.asyncio
async def test_at02_changes_percent_meaning_and_no_unsupported_cause():
    r = await sample("normal")
    for key, metric in [("DM-02", "part_delta"), ("合格占比", "share_delta"), ("单机OEE", "oee_delta")]:
        a, b = EXPECTED[key]
        assert find(r, "DM-02", metric, "comparison") == b - a
    assert find(r, "DM-01", "part_delta", "comparison") == 0
    assert find(r, "合计", "part_delta", "comparison") == -100
    assert find(r, "DM-02", "ok_share") == 90
    assert find(r, "DM-02", "ok_share", "comparison") == 95
    assert [c.value for c in r.claims if c.metric == "duration"] == [600, 300]
    assert [c.value for c in r.claims if c.metric == "relative_duration"] == [100, 50]
    assert all(
        e.scope["byDevice"] and e.scope["locationId"] == "DM-02"
        for e in r.evidence
        if e.tool == "alarm_summary"
    )
    text = markdown(r)
    assert "相对最长项" in text and "排行不足以证明" in text and "可能重叠" in text
    assert "DM-02 减产最多" in text and "900 秒" not in text


@pytest.mark.asyncio
async def test_at03_empty_zero_unassigned_night_and_nullable_values():
    missing, zero, all_sites, night = [await sample(case) for case in ("no-data", "zero", "all", "night")]
    assert missing.status == "completed" and missing.chart == []
    assert [c.metric for c in missing.claims] == ["has_data"]
    assert "没有匹配记录" in markdown(missing)
    assert find(zero, "合计", "part_count") == 0 and zero.chart[0]["part_count"] == 0
    assert find(zero, "合计", "oee_rate") is None and find(zero, "合计", "ok_share") is None
    assert "不可计算" in markdown(zero) and "没有匹配记录" not in markdown(zero)
    assert find(all_sites, "合计", "part_count") == 1507
    assert find(all_sites, "未归属设备", "part_count") == 7
    assert find(night, "合计", "part_count") == 310
    assert night.evidence[0].scope["shiftId"] == 3
    assert night.evidence[0].scope["date_basis"] == "working_day"
    reader = FixtureReader()
    row = await reader.read(Records(locationId="DM-02", startDate="2026-06-03", endDate="2026-06-03"))
    assert row.data.rows[0].resultDate == "2026-06-03 00:14:00"
    assert "R-703" not in markdown(night)


@pytest.mark.asyncio
async def test_at04_two_visits_one_part_page_coordinates_and_uid_join():
    reader = altered("part_details", lambda r: r["data"]["processInfos"].reverse())
    report = await build_report(tools(reader), SAMPLE_SCOPE, trace=TRACE.model_copy(update={"limit": 1}))
    assert find(report, "已查范围", "visit_count", "trace") == EXPECTED["过站条数"]
    assert find(report, "已查范围", "unique_parts", "trace") == EXPECTED["唯一件数"]
    assert [c.value for c in report.claims if c.metric == "measurement"] == EXPECTED["检测值mm"]
    visits = [e for e in report.evidence if e.metric == "record_id" and e.tool == "production_records"]
    assert [(e.value, e.scope["offset"]) for e in visits] == [("R-702", 0), ("R-701", 1)]
    assert all(e.source_path == "data.rows[0].locationResultUid" and "shiftId" not in e.scope for e in visits)
    text = markdown(report)
    assert text.index("R-701") < text.index("R-702")
    assert "10:12:00 · NOK · 参数 A 10.4 mm" in text and "10:26:00 · OK · 参数 A 10.0 mm" in text
    assert "不支持按班次" in text and "阈值" in text and "整件放行" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault,code,retry",
    [
        ("alarm-error", "DEPENDENCY", False),
        ("alarm-timeout", "TIMEOUT", True),
    ],
)
async def test_at05_alarm_failure_is_not_zero(fault, code, retry):
    r = await sample(fault)
    assert r.status == "partial" and find(r, "DM-02", "part_count") == 500
    assert find(r, "DM-02", "part_delta", "comparison") == -100
    assert not any(e.tool == "alarm_summary" for e in r.evidence)
    (call,) = [c for c in r.calls if c["event"]["tool_name"] == "alarm_summary"]
    assert call["status"] == "error" and call["coverage"] == "unknown"
    assert call["error"]["code"] == code and call["error"]["retryable"] is retry
    event = call["event"]
    assert event["state"] == "FAILED" and event["attempt_ordinal"] == 1
    assert event["operation_id"] and event["attempt_id"] and event["error_category"] == code
    assert not set(event) & {"output", "arguments", "display_text"}
    assert event["retry_safety"] == ("SAFE" if retry else "UNKNOWN")
    text = markdown(r)
    assert "告警证据不可用" in text and "没有匹配的告警" not in text
    assert ("code=500" in text) == (fault == "alarm-error")


@pytest.mark.asyncio
async def test_live_200_code500_partial_and_opaque_identifiers():
    fixture = FixtureReader()
    seen = []

    async def route(request):
        from backend.modules.bacs.queries import QUERIES

        path = request.url.path.removeprefix("/sample-api")
        seen.append(path)
        if path == "/alerts/ranking":
            return httpx.Response(200, json={"code": 500, "msg": "sensitive-error"})
        if path == "/units/DEMO-P07/details":
            query = PartDetails(identNo="DEMO-P07")
        else:
            cls = next(c for c in QUERIES if c.path == path)
            args = {
                k: int(v) if k in {"shiftId", "offset", "limit"} else v for k, v in request.url.params.items()
            }
            query = cls.model_validate(args)
        return httpx.Response(200, json=json.loads(await fixture._fetch(query)))

    reader = CoreReader(
        "http://127.0.0.1:7777", DEMO_ACCESS, mode="integration", transport=httpx.MockTransport(route)
    )
    r = await build_report(tools(reader), SAMPLE_SCOPE, previous=PREVIOUS, trace=TRACE)
    assert r.status == "partial" and "code=500" in markdown(r)
    assert seen.count("/alerts/ranking") == 1 and "/units/DEMO-P07/details" in seen
    assert not any(
        value in r.model_dump_json() for value in ("sensitive-error", "DEMO-P07", "R-701", "R-702")
    )
    assert [c.value for c in r.claims if c.metric == "measurement"] == [10.4, 10.0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metric", ["partCount", "planCount", "okCount", "nokCount", "scrapCount", "abortCount"]
)
async def test_any_additive_conflict_withholds_figures(metric):
    def corrupt(reply):
        reply["data"]["total"][metric] += 1

    reader = altered("production_by_device", corrupt)
    report = await build_report(tools(reader), SAMPLE_SCOPE, previous=PREVIOUS)
    assert report.calls[0]["event"]["state"] == "SUCCEEDED"
    assert report.calls[0]["coverage"] == "conflict"
    assert report.status == "failed" and not report.evidence and not report.chart
    assert metric in markdown(report) and "冲突" in markdown(report)
    assert "1500" not in markdown(report) and len(report.calls) == 1


@pytest.mark.asyncio
async def test_missing_denominator_null_and_ok_plus_nok_need_not_equal_count():
    def change(reply):
        data = reply["data"]
        data["items"][0].update(nokCount=2, oeeRate=None)
        data["total"].update(nokCount=52, oeeRate=81.27)

    r = await build_report(tools(altered("production_by_device", change)), SAMPLE_SCOPE)
    assert find(r, "合计", "oee_rate") == 81.27
    assert find(r, "DM-01", "oee_rate") is None
    assert find(r, "DM-01", "ok_share") == 98.0


@pytest.mark.asyncio
async def test_gaps_and_noncomparable_devices_are_not_counted_as_zero():
    def gap(reply):
        items = reply["data"]["items"]
        items.pop(1)

    result = await altered("production_trend", gap).read(
        Trend(startDate=PREVIOUS, endDate=DATE, shiftId=1, locationId="DM-02")
    )
    assert result.coverage == "partial" and DATE in result.limitations[0]
    assert [p.partCount for p in result.data.items] == [600]

    def new_device(reply):
        if reply["data"]["date"] == DATE:
            reply["data"]["items"][1]["locationId"] = "DM-03"

    r = await build_report(
        tools(altered("production_by_device", new_device)), SAMPLE_SCOPE, previous=PREVIOUS
    )
    assert r.status == "partial" and "DM-03 仅在当期" in markdown(r) and "DM-02 仅在前期" in markdown(r)
    assert not any(c.metric == "part_delta" and c.subject == "DM-03" for c in r.claims)
    assert len(r.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["denied", "business", "missing", "conflict", "unseen-station"])
async def test_partial_trace_never_invents_measurements_or_grants_other_stations(fault):
    seen = []
    access = DEMO_ACCESS.model_copy(
        update={
            "full_parts": frozenset() if fault == "denied" else DEMO_ACCESS.full_parts,
            "locations": frozenset({"DM-02"}),
            "all_locations": False,
            "prefixes": frozenset({"DM-"}),
        }
    )

    def change(reply):
        seen.append(1)
        process = reply["data"]["processInfos"][0]
        if fault == "business":
            reply["code"] = 500
        elif fault == "missing":
            process["results"] = []
        elif fault == "conflict":
            process["resultState"] = "OK"
        elif fault == "unseen-station":
            process["locationId"] = "MX-99"

    r = await build_report(tools(altered("part_details", change, access=access)), SAMPLE_SCOPE, trace=TRACE)
    assert r.status == "partial" and find(r, "R-701", "result_state", "trace") == "NOK"
    assert "10.4 mm" not in markdown(r) and "MX-99" not in r.model_dump_json()
    assert seen == ([] if fault == "denied" else [1])
    if fault == "unseen-station":
        assert r.calls[-1]["error"]["code"] == "PERMISSION"


@pytest.mark.asyncio
async def test_truncated_search_cannot_rule_out_nok_and_duplicate_uid_cannot_change_content():
    reader = FixtureReader()
    reader._visits = [
        dict(
            locationId="DM-02",
            locationResultUid=f"R-{n}",
            identNo=f"P-{n}",
            processNumber=1,
            resultDate="2026-06-02 10:00:00",
            resultState="OK" if n < 50 else "NOK",
        )
        for n in range(83)
    ]
    r = await build_report(tools(reader), SAMPLE_SCOPE, trace=TRACE)
    assert r.status == "partial" and len(r.calls) == 2
    assert "仅检查了 50 条记录" in markdown(r) and "已查范围内未找到 NOK" in markdown(r)
    assert find(r, "已查范围", "visit_count", "trace") == 50

    def duplicate(reply):
        reply["data"]["rows"][1]["locationResultUid"] = "R-702"

    result = await altered("production_records", duplicate).read(TRACE)
    assert result.coverage == "conflict"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["unknown", "cancelled"])
async def test_unknown_and_cancelled_stop_followups_and_never_project_payload(monkeypatch, state):
    from backend.modules.bacs.production import ProductionByDevice

    async def failed(self, **args):
        if state == "unknown":
            raise asyncio.CancelledError
        return ToolResult.cancelled("sensitive-error")

    monkeypatch.setattr(ProductionByDevice, "execute_outcome", failed)
    r = await sample("normal")
    assert r.status == state and len(r.calls) == 1 and not r.claims
    assert r.calls[0]["event"]["state"] == ("UNKNOWN_OUTCOME" if state == "unknown" else "CANCELLED")
    assert "sensitive" not in r.model_dump_json()


@pytest.mark.asyncio
async def test_evidence_formula_unit_chart_and_scope_validation():
    result = await sample("normal")
    raw = result.model_dump()
    index = next(i for i, c in enumerate(result.claims) if c.metric == "plan_gap")
    for field, value in (
        ("value", 42),
        ("unit", "%"),
        ("subject", "合计"),
        ("formula", "sum"),
        ("evidence_ids", ("missing",)),
    ):
        claims = list(raw["claims"])
        claims[index] = {**claims[index], field: value}
        with pytest.raises(ValidationError):
            Report.model_validate({**raw, "claims": claims})
    with pytest.raises(ValidationError):
        Report.model_validate({**raw, "chart": []})
    by_id = {e.id: e for e in result.evidence}
    delta = next(c for c in result.claims if c.metric == "part_delta")
    a, b = [by_id[i] for i in delta.evidence_ids]
    for change in ({"shiftId": 3}, {"locationPrefix": "XX-"}, {"date": PREVIOUS}):
        with pytest.raises(ValueError):
            derive(
                "comparison", "合计", "part_delta", a, b.model_copy(update={"scope": {**b.scope, **change}})
            )
    out = await tools(FixtureReader()).execute_outcome("production_by_device", SAMPLE_SCOPE.model_dump())
    evidence = json.loads(out.output)
    evidence["evidence"][0]["value"] = 1499
    with pytest.raises(ValidationError):
        ToolData.model_validate_json(json.dumps(evidence))
