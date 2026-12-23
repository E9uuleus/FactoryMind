"""对合成端口、HTTP 端口以及隔离 Core 使用相同的 FM-001 断言。"""

import asyncio
import json

import httpx
import pytest

from backend.modules.bacs.core import CoreReader
from backend.modules.bacs.fixtures import DEMO_ACCESS, FixtureReader, SAMPLE_SCOPE
from backend.modules.bacs.queries import ByDevice, PartDetails, ReadAccess, Records, Trend
from backend.modules.bacs.readers import MAX_BYTES, ReadFailure
from backend.modules.manufacturing.evidence import ToolData
from backend.modules.tools.execution import ErrorCategory, ExecutionState, RetrySafety, SideEffectState
from backend.modules.tools.setup import FactoryToolRegistry, sync_disabled_tools
from contracts.s2.verify import CASES, TYPES, check_contract

CURRENT = SAMPLE_SCOPE.model_dump()
ORIGIN = "http://127.0.0.1:12345"
LIMITED = ReadAccess(
    principal="contract",
    tools=DEMO_ACCESS.tools,
    shifts=frozenset({1}),
    locations=frozenset({"DM-02"}),
    days=frozenset({"2026-06-01", "2026-06-02"}),
)


def core(handler, access=DEMO_ACCESS):
    return CoreReader(ORIGIN, access, mode="integration", transport=httpx.MockTransport(handler))


def registry(handler, access=DEMO_ACCESS):
    return FactoryToolRegistry.for_reader(core(handler, access))


def mock_wire(case, seen):
    fixture = FixtureReader()

    async def handler(request):
        args = case["params"].copy()
        if case["tool"] == "production_records":
            args["offset"] += len(seen)
        query = TYPES[case["tool"]].model_validate(args)
        params = {
            k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in args.items() if k != "identNo"
        }
        assert request.method == "GET" and request.url.path == case["path"]
        assert dict(request.url.params) == params and not request.content
        assert request.headers["accept-encoding"] == "identity" and "authorization" not in request.headers
        assert request.extensions["timeout"]["connect"] == 2 and request.extensions["timeout"]["read"] == 4
        seen.append(request.url.path)
        return httpx.Response(
            200, content=await fixture._fetch(query), headers={"Content-Type": "application/json"}
        )

    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=[f"{i}-{c['tool']}" for i, c in enumerate(CASES)])
@pytest.mark.parametrize("source", ["fixture", "core"])
async def test_port_contract(case, source):
    seen = []
    reader = FixtureReader() if source == "fixture" else core(mock_wire(case, seen))
    await check_contract(reader, case)
    if source == "core":
        assert len(seen) == len(case["expected"].get("offsets", [0]))


@pytest.mark.asyncio
async def test_registration_grants_and_request_isolation():
    root = FactoryToolRegistry.for_reader(FixtureReader())
    assert set(root.list_tools()) == set(TYPES)
    assert sync_disabled_tools(root, ["alarm_summary", "part_details"])
    child = root.for_request()
    assert not sync_disabled_tools(child, [])
    assert set(child.list_tools()) == set(TYPES) - {"alarm_summary", "part_details"}
    assert sync_disabled_tools(root, [])
    assert not child.has_tool("part_details")
    assert root.book.run_id != child.book.run_id
    with pytest.raises(PermissionError):
        root.register(child.get_tool("production_records"))
    assert not FactoryToolRegistry.for_reader(FixtureReader(access=LIMITED)).has_tool("part_details")
    results = await asyncio.gather(
        *[child.execute_outcome("production_by_device", CURRENT) for _ in range(2)]
    )
    ids = [{e.id for e in ToolData.model_validate_json(r.output).evidence} for r in results]
    assert ids[0].isdisjoint(ids[1])


@pytest.mark.parametrize(
    "url",
    [
        "https://example.invalid:8080",
        "http://127.0.0.1:80/path",
        "http://127.0.0.1:8080?x",
        "http://127.0.0.1:8080@localhost",
        "http://localhost:8000",
        "http://127.0.0.1:65536",
    ],
)
def test_origin_is_server_controlled(url):
    with pytest.raises(ValueError):
        CoreReader(url, DEMO_ACCESS, mode="integration")
    with pytest.raises(PermissionError):
        CoreReader(ORIGIN, DEMO_ACCESS, mode="demo")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "index,changes",
    [
        (0, {"locationId": "DM-01"}),
        (0, {"locationId": None}),
        (0, {"shiftId": 3}),
        (1, {}),
        (1, {"locationPrefix": None}),
        (1, {"locationPrefix": "DM-01"}),
        (1, {"locationPrefix": "D%-"}),
        (1, {"locationPrefix": "a" * 41 + "-"}),
        (1, {"date": "2026-02-30"}),
        (1, {"date": "2026-6-1"}),
        (1, {"shiftId": True}),
        (1, {"locationId": "DM-02"}),
        (1, {"url": "https://example.invalid"}),
        (1, {"tool": "exec"}),
        (2, {"startDate": "2026-06-03"}),
        (2, {"locationPrefix": "DM-"}),
        (2, {"endDate": "2026-06-03"}),
        (3, {"startDate": None}),
        (3, {"locationId": ""}),
        (3, {"shiftId": 1}),
        (3, {"resultState": "NOK"}),
        (3, {"offset": -1}),
        (3, {"limit": 101}),
        (3, {"limit": True}),
        (5, {"byDevice": False}),
        (5, {"byDevice": 1}),
        (5, {"keyword": "%"}),
        (5, {"limit": 101}),
    ],
)
async def test_reject_before_io(index, changes):
    seen = []
    case = CASES[index]
    tools = registry(seen.append, LIMITED)
    result = await tools.execute_outcome(case["tool"], {**case["params"], **changes})
    assert result.state is ExecutionState.FAILED and result.output is None
    assert result.error_category in {ErrorCategory.VALIDATION, ErrorCategory.PERMISSION}
    assert not seen and not result.retryable


@pytest.mark.asyncio
async def test_days_prefix_and_whole_part_require_independent_grants():
    seen = []
    reader = core(seen.append, LIMITED)
    for query in (SAMPLE_SCOPE, PartDetails(identNo="DEMO-P07")):
        with pytest.raises(ReadFailure) as denied:
            await reader.read(query)
        assert denied.value.category is ErrorCategory.PERMISSION
    allowed = registry(seen.append)
    for ident in ("DEMO-P08", "../other", "p?q", "x%2Fy", ".."):
        result = await allowed.execute_outcome("part_details", {"identNo": ident})
        assert result.error_category in {ErrorCategory.PERMISSION, ErrorCategory.VALIDATION}
    with pytest.raises(ValueError):
        Trend(startDate="2026-06-01", endDate="2026-07-02", locationId="DM-02", shiftId=1)
    assert Trend(startDate="2026-06-01", endDate="2026-07-01", shiftId=1).endDate == "2026-07-01"
    assert ByDevice(**{**CURRENT, "locationPrefix": "AX_1-"}).locationPrefix == "AX_1-"
    assert not seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault,category,retry",
    [
        ("business", "DEPENDENCY", False),
        ("redirect", "DEPENDENCY", False),
        ("bad-http", "DEPENDENCY", False),
        ("unavailable", "DEPENDENCY", True),
        ("timeout", "TIMEOUT", True),
        ("denied", "PERMISSION", False),
        ("malformed", "RESULT_CONTRACT", False),
        ("string-code", "RESULT_CONTRACT", False),
        ("empty", "RESULT_CONTRACT", False),
        ("wrong-type", "RESULT_CONTRACT", False),
        ("compressed", "RESULT_CONTRACT", False),
        ("large", "RESULT_CONTRACT", False),
        ("stream", "RESULT_CONTRACT", False),
        ("headers", "RESULT_CONTRACT", False),
    ],
)
async def test_failure_layers_no_fallback_or_transport_retry(fault, category, retry):
    class Chunked(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b" " * MAX_BYTES
            yield b"{}"

    seen = []

    def handler(request):
        seen.append(request)
        if fault == "timeout":
            raise httpx.ReadTimeout("sensitive-error")
        return {
            "business": httpx.Response(200, json={"code": 500, "msg": "sensitive-error", "data": []}),
            "bad-http": httpx.Response(400, json={"code": 200, "data": {}}),
            "redirect": httpx.Response(302, headers={"Location": "https://example.invalid"}),
            "unavailable": httpx.Response(503),
            "denied": httpx.Response(403),
            "malformed": httpx.Response(200, headers={"Content-Type": "application/json"}, content=b"{"),
            "string-code": httpx.Response(200, json={"code": "200", "data": {}}),
            "empty": httpx.Response(200, json={"code": 200}),
            "wrong-type": httpx.Response(200, text="sensitive-error"),
            "compressed": httpx.Response(
                200, headers={"Content-Encoding": "br", "Content-Type": "application/json"}
            ),
            "large": httpx.Response(200, json={"code": 200, "data": {"pad": "a" * MAX_BYTES}}),
            "stream": httpx.Response(200, headers={"Content-Type": "application/json"}, stream=Chunked()),
            "headers": httpx.Response(
                200, headers={"Content-Length": str(MAX_BYTES + 1)}, json={"code": 200}
            ),
        }[fault]

    out = await registry(handler).execute_outcome("production_by_device", CURRENT)
    assert len(seen) == 1 and out.output is None and "sensitive" not in out.display_text
    assert out.state is ExecutionState.FAILED and out.error_category.value == category
    assert out.retryable is retry
    if retry:
        assert (
            out.retry_safety is RetrySafety.SAFE and out.side_effect_state is SideEffectState.NOT_APPLICABLE
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "index,path,value",
    [
        (0, "locationId", "DM-01"),
        (0, "partCount", True),
        (0, "partCount", 1.2),
        (1, "total", None),
        (1, "items.0.shiftId", 2),
        (1, "items.0.locationId", "ZZ-01"),
        (1, "items.0.locationId", "DM-02"),
        (1, "items.0.locationId", None),
        (1, "dateBasis", "result_date"),
        (2, "items.0.workingDay", "2026-05-31"),
        (2, "items.0.workingDay", "2026-06-02"),
        (3, "rows.0.resultDate", "2026-06-03 00:00:00"),
        (3, "rows.0.locationId", "MX-02"),
        (4, "partInfo.identNo", "DEMO-P08"),
        (4, "processInfos.1.locationResultUid", "R-701"),
        (5, "items.1.percent", 33.33),
        (5, "items.0.locationId", "DM-01"),
        (5, "items.1.durationSeconds", 777),
    ],
)
async def test_success_envelope_does_not_override_contract(index, path, value):
    case = CASES[index]
    query = TYPES[case["tool"]].model_validate(case["params"])
    payload = json.loads(await FixtureReader()._fetch(query))
    node = payload["data"]
    *keys, field = path.split(".")
    for key in keys:
        node = node[int(key)] if key.isdigit() else node[key]
    node[field] = value
    tools = registry(lambda _: httpx.Response(200, json=payload))
    out = await tools.execute_outcome(query.tool, query.model_dump())
    assert out.error_category is ErrorCategory.RESULT_CONTRACT and out.output is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sizes,totals,duplicate,offsets,coverage",
    [
        ([10, 3], [13, 13], True, [0, 10], "partial"),
        ([2, 3, 1], [5, 6, 6], False, [0, 2, 5], "partial"),
        ([2, 0], [7, 7], False, [0, 2], "partial"),
        ([10] * 5, [83] * 5, False, [0, 10, 20, 30, 40], "partial"),
        ([2, 1], [3, 3], False, [0, 2], "complete"),
    ],
)
async def test_paging_uses_received_size(sizes, totals, duplicate, offsets, coverage):
    seen = []
    query = Records(startDate="2026-06-02", endDate="2026-06-02", locationId="DM-02")

    def handler(request):
        i = len(seen)
        start = int(request.url.params["offset"])
        seen.append(start)
        assert request.url.params["limit"] == "10"
        rows = [
            dict(
                locationId="DM-02",
                locationResultUid=f"R-{n}",
                identNo="P",
                processNumber=1,
                resultDate="2026-06-02 11:00:00",
                resultState="OK",
            )
            for n in range(start, start + sizes[i])
        ]
        if duplicate and i == 1:
            rows[0]["locationResultUid"] = "R-9"
        return httpx.Response(200, json={"code": 200, "data": {"total": totals[i], "rows": rows}})

    result = await core(handler).read(query)
    data = result.data
    assert seen == offsets == data.offsets and result.coverage == coverage
    assert data.received == sum(sizes) and len(data.rows) == sum(sizes) - int(duplicate)
    assert data.duplicates == int(duplicate)
    assert data.total_changed == (len(set(totals)) > 1)
    assert data.truncated == (totals[-1] > sum(sizes))
