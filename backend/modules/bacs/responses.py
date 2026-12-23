"""只保留核算必要的 Core 字段。额外的工单、批次、设备描述不进入工具结果。"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from .queries import Day, Identifier, Prefix, Shift


def _whole(value):
    # Java BigDecimal 可以序列化成 500.00。不能把小数件数截断或把布尔值当成整数。
    if isinstance(value, (Decimal, float)) and 0 <= value <= 2**63 - 1 and value == int(value):
        return int(value)
    return value


Count = Annotated[int, Field(ge=0, le=2**63 - 1), BeforeValidator(_whole)]
Measure = Annotated[float, Field(ge=0, allow_inf_nan=False)]
State = Literal["OK", "NOK", "Abort", "Scrapped", "Others"]
Text = Annotated[str, Field(max_length=128)]
ADDITIVE = ("partCount", "planCount", "okCount", "nokCount", "scrapCount", "abortCount")


class Payload(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, allow_inf_nan=False)


class Envelope(Payload):
    code: int
    data: object = None


class Totals(Payload):
    date: Day
    shiftId: Shift
    locationId: Identifier | None
    hasData: bool
    partCount: Count
    planCount: Count
    okCount: Count
    nokCount: Count
    scrapCount: Count
    abortCount: Count
    oeeRate: Measure | None
    cycleTimeSeconds: Measure | None

    @model_validator(mode="after")
    def consistent(self):
        if not self.hasData and any(getattr(self, name) for name in ADDITIVE):
            raise ValueError("无数据与非零计数矛盾")
        if not self.partCount and (self.oeeRate is not None or self.cycleTimeSeconds is not None):
            raise ValueError("产量为零不能给出 OEE 或节拍")
        return self


class Devices(Payload):
    date: Day
    shiftId: Shift
    locationPrefix: Prefix | None
    dateBasis: Literal["working_day"]
    hasData: bool
    total: Totals
    items: list[Totals] = Field(max_length=500)

    @model_validator(mode="after")
    def consistent(self):
        if (
            self.total.locationId is not None
            or self.hasData != self.total.hasData
            or self.hasData != bool(self.items)
        ):
            raise ValueError("合计范围或有无数据标识错误")
        if len({item.locationId for item in self.items}) != len(self.items):
            raise ValueError("重复设备")
        for row in [self.total, *self.items]:
            if (row.date, row.shiftId, row.hasData) != (self.date, self.shiftId, self.hasData):
                raise ValueError("明细与合计口径不一致")
        if self.locationPrefix and any(
            not row.locationId or not row.locationId.startswith(self.locationPrefix) for row in self.items
        ):
            raise ValueError("设备超出系列")
        return self

    def mismatches(self) -> list[str]:
        return [
            name
            for name in ADDITIVE
            if sum(getattr(row, name) for row in self.items) != getattr(self.total, name)
        ]


class Point(Payload):
    workingDay: Day
    partCount: Count
    okCount: Count
    nokCount: Count
    oeeRate: Measure | None


class TrendData(Payload):
    startDate: Day
    endDate: Day
    shiftId: Shift
    locationId: Identifier | None
    items: list[Point] = Field(max_length=31)


class Visit(Payload):
    locationResultUid: Identifier
    locationId: Identifier
    processNumber: int | None
    resultDate: str
    resultState: State | None

    @field_validator("resultDate")
    @classmethod
    def valid_timestamp(cls, value: str) -> str:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        if parsed.isoformat(sep=" ") != value:
            raise ValueError("结果时间格式错误")
        return value


class Record(Visit):
    identNo: Identifier


class RecordPage(Payload):
    total: Count
    rows: list[Record] = Field(max_length=100)


class Measurement(Payload):
    paramName: Text
    resultValue: float | None
    unit: Text | None
    resultState: State | None = None


class Process(Visit):
    results: list[Measurement] = Field(max_length=100)


class Part(Payload):
    identNo: Identifier


class Details(Payload):
    partInfo: Part
    processInfos: list[Process] = Field(max_length=100)


class Alarm(Payload):
    locationId: Identifier
    errorNumber: Text | None
    errorText: Text
    durationSeconds: Measure
    count: Count
    percent: Measure = Field(le=100)


class Ranking(Payload):
    startDate: Day
    endDate: Day
    locationId: Identifier
    shiftId: Shift
    keyword: Text | None = None
    items: list[Alarm] = Field(max_length=100)
