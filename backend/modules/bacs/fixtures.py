"""FM-001 只读回放。复用与 HTTP 相同的响应校验，不加载核算期望文件。"""

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Literal

from pydantic import model_validator

from .queries import Alarms, ByDevice, PartDetails, Query, ReadAccess, Records, Summary, Trend, QUERIES
from .readers import BaCSReadPort
from .responses import ADDITIVE, Devices, Payload, Totals


FOLDER = Path(__file__).resolve().parents[3] / "fixtures" / "FM-001"
SAMPLE_SCOPE = ByDevice(date="2026-06-02", shiftId=1, locationPrefix="DM-")
DEMO_ACCESS = ReadAccess(
    principal="FM-001",
    tools=frozenset(q.tool for q in QUERIES),
    shifts=frozenset({1, 2, 3}),
    all_locations=True,
    full_parts=frozenset({"DEMO-P07"}),
    days=frozenset({"2026-06-01", "2026-06-02", "2026-06-03"}),
)
SINGLE_ACCESS = ReadAccess(
    principal="FM-001-U1",
    tools=frozenset({ByDevice.tool}),
    shifts=frozenset({1}),
    prefixes=frozenset({"DM-"}),
    days=frozenset({"2026-06-02"}),
)


class _Pinned(Payload):
    code: Literal[200]
    data: Devices

    @model_validator(mode="after")
    def verify(self):
        if (
            not self.data.hasData
            or self.data.mismatches()
            or any(getattr(self.data, k) != v for k, v in SAMPLE_SCOPE.model_dump().items())
        ):
            raise ValueError("固定演示合计或范围异常")
        return self


class FixtureReader(BaCSReadPort):
    source = "fixture:FM-001@1.1"

    def __init__(
        self,
        *,
        access: ReadAccess = DEMO_ACCESS,
        current: bytes | None = None,
        fault: Literal["alarm-error", "alarm-timeout", "conflict"] | None = None,
    ):
        super().__init__(access)
        if current is None:
            current = (FOLDER / "production_by_device.json").read_bytes()
        self._pinned = _Pinned.model_validate_json(current).data
        extra = json.loads((FOLDER / "queries.json").read_bytes())
        self.clock = extra["clock"]
        self.calendar = extra["calendar"]
        self._rows = [*self._pinned.items, *(Totals.model_validate(r) for r in extra["otherDevices"])]
        self._totals = {(row["date"], row["shiftId"]): Totals.model_validate(row) for row in extra["totals"]}
        self._alarms = extra["alarms"]
        self._visits = extra["records"]
        self._part = extra["details"]
        self._fault = fault

    def _production(self, day: str, shift: int, *, prefix=None, location=None):
        items = [
            r
            for r in self._rows
            if (r.date, r.shiftId) == (day, shift)
            and (prefix is None or (r.locationId or "").startswith(prefix))
            and (location is None or r.locationId == location)
        ]
        if not items:
            total = Totals(
                date=day,
                shiftId=shift,
                locationId=location,
                hasData=False,
                oeeRate=None,
                cycleTimeSeconds=None,
                **dict.fromkeys(ADDITIVE, 0),
            )
        elif len(items) == 1:
            total = items[0].model_copy(update={"locationId": location})
        elif (day, shift, prefix) == ("2026-06-02", 1, "DM-"):
            total = self._pinned.total
        else:
            total = self._totals[day, shift]
        return total, items

    def _trend(self, query: Trend) -> list[dict]:
        day, end = date.fromisoformat(query.startDate), date.fromisoformat(query.endDate)
        items = []
        while day <= end:
            value, _ = self._production(day.isoformat(), query.shiftId, location=query.locationId)
            if value.hasData:
                items.append(
                    {
                        "workingDay": value.date,
                        **value.model_dump(include={"partCount", "okCount", "nokCount", "oeeRate"}),
                    }
                )
            day += timedelta(days=1)
        return items

    async def _fetch(self, query: Query) -> bytes:
        if isinstance(query, Summary):
            total, _ = self._production(query.date, query.shiftId, location=query.locationId)
            data = total.model_dump()
        elif isinstance(query, ByDevice):
            total, items = self._production(query.date, query.shiftId, prefix=query.locationPrefix)
            data = dict(
                **query.model_dump(),
                dateBasis="working_day",
                hasData=total.hasData,
                total=total.model_dump(),
                items=[r.model_dump() for r in items],
            )
            if self._fault == "conflict" and query == SAMPLE_SCOPE:
                data["total"]["partCount"] -= 1
        elif isinstance(query, Trend):
            data = dict(**query.model_dump(), items=self._trend(query))
        elif isinstance(query, Records):
            matches = [
                row
                for row in self._visits
                if row["locationId"] == query.locationId
                and query.startDate <= row["resultDate"][:10] <= query.endDate
            ]
            data = dict(total=len(matches), rows=matches[query.offset : query.offset + query.limit])
        elif isinstance(query, PartDetails):
            if query.identNo != self._part["partInfo"]["identNo"]:
                return b'{"code":500}'
            data = self._part
        elif isinstance(query, Alarms):
            if self._fault == "alarm-error":
                return b'{"code":500}'
            if self._fault == "alarm-timeout":
                raise TimeoutError
            matches = [
                dict(row)
                for row in self._alarms
                if row["locationId"] == query.locationId
                and row["shiftId"] == query.shiftId
                and query.startDate <= row["workingDay"] <= query.endDate
                and (query.keyword or "").casefold() in row["errorText"].casefold()
            ][: query.limit]
            if matches:
                for row in matches:
                    row["percent"] = row["durationSeconds"] * 100 / matches[0]["durationSeconds"]
            data = dict(**query.model_dump(exclude={"limit", "byDevice"}), items=matches)
        else:
            raise ValueError("未知样例")
        return json.dumps({"code": 200, "data": data}, allow_nan=False).encode()
