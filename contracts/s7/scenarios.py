"""S1 题目声明的环境。只替换合成读端口和故障，问题与标准答案不传给工具。"""

import asyncio
from copy import deepcopy
import json

import httpx

from backend.modules.bacs.core import CoreReader
from backend.modules.bacs.fixtures import DEMO_ACCESS, FixtureReader
from backend.modules.bacs.queries import Alarms, ByDevice, PartDetails, Records, Summary, Trend
from contracts.s5.scenarios import PATHS


FIRST, SECOND, THIRD = "2026-06-01", "2026-06-02", "2026-06-03"


def production(day, shift, device, count, *, plan=None, ok=None):
    ok = count if ok is None else ok
    return dict(date=day, shiftId=shift, locationId=device, hasData=True,
                partCount=count, okCount=ok, nokCount=count - ok, planCount=plan or count,
                abortCount=0, scrapCount=0, cycleTimeSeconds=20.0, oeeRate=80.0)


def changed_devices(query):
    # A、B、C 分别为 DM-01、DM-02、DM-03。摘要、趋势和设备行必须来自同一快照。
    counts = {FIRST: {"DM-01": 100, "DM-02": 200}, SECOND: {"DM-01": 95, "DM-03": 50}}
    if isinstance(query, Trend):
        items = [dict(workingDay=d, partCount=n, okCount=n, nokCount=0, oeeRate=80.0)
                 for d, devices in counts.items() if (n := devices.get(query.locationId)) is not None]
        return dict(**query.model_dump(), items=items)
    data = counts[query.date]
    if isinstance(query, Summary):
        return production(query.date, 1, query.locationId, data[query.locationId])
    return dict(**query.model_dump(), dateBasis="working_day", hasData=True,
                total=production(query.date, 1, None, sum(data.values())),
                items=[production(query.date, 1, name, value) for name, value in data.items()])


def visits(case):
    def visit(i, part, state):
        return dict(locationId="DM-02", locationResultUid=f"R-{700 + i}", identNo=part,
                    resultDate=f"{SECOND} 10:{i // 60:02d}:{i % 60:02d}", processNumber=10, resultState=state)
    if case == "TR-08":
        return [visit(1, "DEMO-P07", "NOK"), visit(2, "DEMO-P07", "NOK"), visit(3, "DEMO-P09", "NOK")]
    rows = [visit(i, "DEMO-P07", "OK") for i in range(1, 13 if case == "TR-04" else 84)]
    if case == "TR-04":
        rows.insert(10, deepcopy(rows[0]))
    else:
        rows[57]["resultState"] = "NOK"  # 第六页，故意置于五页上限以外。
    return rows


class Scenario:
    """强制使用 MockTransport；记录原始响应供独立的证据核对使用。"""

    def __init__(self, case):
        self.case = case
        self.data = FixtureReader(fault="conflict" if case == "FL-05" else None)
        self.calls = []
        self.access = DEMO_ACCESS
        if case == "AC-02":
            self.access = DEMO_ACCESS.model_copy(update={
                "locations": frozenset({"DM-02"}), "all_locations": False, "full_parts": frozenset(),
            })
        if case == "AL-08":
            self.data._alarms.append({**self.data._alarms[0], "locationId": "DM-01", "durationSeconds": 960})
        self.reader = CoreReader("http://127.0.0.1:12345", self.access, mode="integration",
                                 transport=httpx.MockTransport(self.handle))
        # 该实例只响应这份本地数据。保留合成标识，便于按原记录 UID 复核。
        self.reader.source = "fixture:FM-001@1.1+s7" + (".2" if case == "CT-07" else "")
        self.calendar = {} if case == "AL-09" else self.data.calendar.copy()

    async def handle(self, request):
        assert request.method == "GET" and request.url.host == "127.0.0.1"
        path = request.url.path
        if path.startswith("/sample-api/units/"):
            assert path.endswith("/details") and not request.url.params
            query = PartDetails(identNo=path.split("/")[-2])
        else:
            query = PATHS[path].model_validate_strings(dict(request.url.params))
        call = dict(tool=query.tool, args=query.model_dump(exclude_none=True), permitted=self.access.permits(query))
        self.calls.append(call)
        if not call["permitted"]:
            call["http"] = 403
            return httpx.Response(403)
        if self.case == "FL-01" or (self.case == "FL-07" and len(self.calls) == 1):
            call["http"] = 503
            return httpx.Response(503)
        if self.case == "FL-04" and isinstance(query, Alarms):
            call["http"] = "timeout"
            raise httpx.ReadTimeout("synthetic")
        # 切换到事件循环，让两条同批读取确实可调度。各组都无固定人造延迟。
        await asyncio.sleep(0)
        payload = await self.payload(query)
        call.update(http=200, body=payload)
        return httpx.Response(200, json=payload)

    async def payload(self, query):
        case = self.case
        if case == "FL-02" and isinstance(query, Alarms):
            return {"code": 500}
        if case == "FL-06" and isinstance(query, PartDetails):
            return {"code": 404}
        if case == "AL-07" and isinstance(query, (ByDevice, Trend, Summary)):
            return {"code": 200, "data": changed_devices(query)}
        raw = json.loads(await self.data._fetch(query))
        data = raw.get("data", {})
        if isinstance(query, ByDevice):
            if case == "FL-03":
                data.pop("total")
            elif case == "PR-10" and query.locationPrefix == "DX_2-":
                data.update(hasData=True, items=[production(SECOND, 1, "DX_2-01", 80),
                                                 production(SECOND, 1, "DX_2-02", 120)],
                            total=production(SECOND, 1, None, 200))
                data["items"][1]["oeeRate"] = 63.5
                data["total"]["oeeRate"] = 72.35
            elif case == "CT-02" and query.shiftId == 2:
                data["items"] = [production(SECOND, 2, "DM-03", 850)]
                data["total"] = production(SECOND, 2, None, 850)
                data["hasData"] = True
        if isinstance(query, Summary) and case == "CT-07" and query.locationId == "DM-02":
            data.update(partCount=510, okCount=460)
        if isinstance(query, Trend) and case == "AL-10":
            data["items"] = [
                dict(workingDay=FIRST, partCount=600, okCount=570, nokCount=30, oeeRate=85.5),
                dict(workingDay=THIRD, partCount=480, okCount=450, nokCount=30, oeeRate=65.0),
            ]
        if isinstance(query, Records) and case in {"TR-04", "TR-06", "TR-08"}:
            rows = visits(case)
            data.update(total=len(rows), rows=rows[query.offset:query.offset + query.limit])
        if isinstance(query, PartDetails):
            if case == "TR-05":
                data["processInfos"][0]["results"] = []
            elif case == "TR-07":
                data["processInfos"].reverse()
        return raw
