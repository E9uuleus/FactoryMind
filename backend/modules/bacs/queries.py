"""六种查询的入参及服务端授权。客户端不能提供数据源、路径或权限。"""

from datetime import date
from typing import Annotated, ClassVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _day(value: str) -> str:
    date.fromisoformat(value)
    return value


Day = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(_day)]
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")]
Prefix = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_]{1,40}-$")]
Shift = Annotated[int, Field(ge=0, le=32767)]
Limit = Annotated[int, Field(ge=1, le=100)]


class Query(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", revalidate_instances="always")
    tool: ClassVar[str]
    path: ClassVar[str]
    date_basis: ClassVar[str] = "working_day"


class Summary(Query):
    tool = "production_summary"
    path = "/shift/totals"
    date: Day
    shiftId: Shift
    locationId: Identifier | None = None


class ByDevice(Query):
    tool = "production_by_device"
    path = "/shift/machines"
    date: Day
    shiftId: Shift
    locationPrefix: Prefix | None = None


class DateRange(Query):
    startDate: Day
    endDate: Day

    @model_validator(mode="after")
    def valid_range(self):
        span = (date.fromisoformat(self.endDate) - date.fromisoformat(self.startDate)).days
        if not 0 <= span < 31:
            raise ValueError("日期范围应为 1 到 31 天")
        return self


class Trend(DateRange):
    tool = "production_trend"
    path = "/shift/series"
    shiftId: Shift
    locationId: Identifier | None = None


class Records(DateRange):
    tool = "production_records"
    path = "/visits"
    date_basis = "result_date"
    locationId: Identifier
    limit: Limit = 10
    offset: int = Field(default=0, ge=0, le=2**31 - 501)


class PartDetails(Query):
    tool = "part_details"
    path = "/units/{identNo}/details"
    date_basis = "result_date"
    identNo: Identifier


class Alarms(DateRange):
    tool = "alarm_summary"
    path = "/alerts/ranking"
    shiftId: Shift
    locationId: Identifier
    keyword: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[^%_\\\x00-\x1f]+$")
    limit: Limit = 10
    byDevice: bool = True

    @model_validator(mode="after")
    def single_device(self):
        if not self.byDevice:
            raise ValueError("单机告警必须按设备分组")
        if self.keyword is not None and self.keyword.strip() != self.keyword:
            raise ValueError("告警关键词首尾不得有空白")
        return self


QUERIES = (Summary, ByDevice, Trend, Records, PartDetails, Alarms)


class ReadAccess(BaseModel):
    """由可信调用方授予。系列、全范围、自然日记录、整件跨站详情各自独立。"""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    principal: str = Field(min_length=1, pattern=r"\S")
    tools: frozenset[str]
    shifts: frozenset[Shift] = frozenset()
    locations: frozenset[Identifier] = frozenset()
    prefixes: frozenset[Prefix] = frozenset()
    all_locations: bool = False
    # 只可放入已确认所有工序均可见的单件。记录中出现过该件不构成授权。
    full_parts: frozenset[Identifier] = frozenset()
    days: frozenset[Day] | None = None

    def enabled(self, query: type[Query]) -> bool:
        return (
            query in QUERIES
            and query.tool in self.tools
            and (query is not PartDetails or bool(self.full_parts))
        )

    def permits_location(self, location: str | None) -> bool:
        return self.all_locations or location in self.locations

    def permits(self, query: Query) -> bool:
        if not self.enabled(type(query)):
            return False
        if isinstance(query, PartDetails):
            return query.identNo in self.full_parts
        if self.days is not None:
            if isinstance(query, DateRange):
                first = date.fromisoformat(query.startDate).toordinal()
                last = date.fromisoformat(query.endDate).toordinal()
                if any(date.fromordinal(i).isoformat() not in self.days for i in range(first, last + 1)):
                    return False
            elif query.date not in self.days:
                return False
        if not isinstance(query, Records) and query.shiftId not in self.shifts:
            return False
        if isinstance(query, ByDevice):
            return self.all_locations or query.locationPrefix in self.prefixes
        return self.permits_location(query.locationId)
