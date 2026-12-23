"""统一读取路径。访问检查在首个请求之前，响应检查在生成证据之前。"""

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Literal

from pydantic import Field

from backend.modules.tools.execution import ErrorCategory

from .queries import Alarms, ByDevice, Query, ReadAccess, Records, Summary, Trend, QUERIES
from .responses import (
    Details,
    Devices,
    Envelope,
    Payload,
    Ranking,
    Record,
    RecordPage,
    Totals,
    TrendData,
)


MAX_BYTES = 512 * 1024
MAX_PAGES = 5
Coverage = Literal["complete", "partial", "unknown", "conflict"]


class ReadFailure(Exception):
    def __init__(self, category: ErrorCategory, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.category = category
        self.retryable = retryable


class RecordSet(Payload):
    total: int
    rows: list[Record] = Field(max_length=MAX_PAGES * 100)
    offsets: list[int]
    row_origins: list[tuple[int, int]]
    totals: list[int]
    received: int
    duplicates: int
    truncated: bool
    total_changed: bool


@dataclass(frozen=True)
class Checked:
    data: Payload
    coverage: Coverage = "complete"
    limitations: tuple[str, ...] = ()


def _check_echo(data: Payload, query: Query, *fields: str) -> None:
    if any(getattr(data, key) != getattr(query, key) for key in fields):
        raise ValueError("返回范围与请求不一致")


def _check_trend(data: TrendData, query: Trend) -> Checked:
    _check_echo(data, query, "startDate", "endDate", "locationId", "shiftId")
    actual = [row.workingDay for row in data.items]
    start, end = date.fromisoformat(query.startDate), date.fromisoformat(query.endDate)
    expected = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    if actual != sorted(set(actual)) or not set(actual).issubset(expected):
        raise ValueError("趋势日期重复、无序或越界")
    gaps = [day for day in expected if day not in actual]
    if gaps:
        return Checked(data, "partial", ("趋势缺报 " + "、".join(gaps) + "，不能按零补齐。",))
    return Checked(data)


def _check_alarms(data: Ranking, query: Alarms) -> Checked:
    _check_echo(data, query, "startDate", "endDate", "locationId", "shiftId", "keyword")
    if len(data.items) > query.limit or any(row.locationId != query.locationId for row in data.items):
        raise ValueError("告警设备或条数不符")
    durations = [Decimal(str(row.durationSeconds)) for row in data.items]
    if durations != sorted(durations, reverse=True):
        raise ValueError("告警排行顺序不符")
    for row, duration in zip(data.items, durations):
        percent = (
            (duration * 100 / durations[0]).quantize(Decimal("0.01"), ROUND_HALF_UP) if durations[0] else 0
        )
        if Decimal(str(row.percent)) != percent:
            raise ValueError("告警百分比口径不符")
    if len(data.items) == query.limit:
        return Checked(data, "partial", ("排行达到条数上限，可能还有其他告警。",))
    return Checked(data)


class BaCSReadPort(ABC):
    """一个实例只代表一个已授权主体。端口没有任意 URL 或 HTTP 方法参数。"""

    source: str

    def __init__(self, access: ReadAccess):
        self.access = access

    @abstractmethod
    async def _fetch(self, query: Query) -> bytes:
        """只取一次响应，重试由 CountBot 调用层负责。"""

    async def _data(self, query: Query) -> dict:
        content = await self._fetch(query)
        if len(content) > MAX_BYTES:
            raise ValueError("响应超限")
        reply = Envelope.model_validate(json.loads(content, parse_float=Decimal))
        if reply.code != 200:
            # 不能回传 Core 的 msg 或把业务错误归为“没有匹配记录”。
            code = reply.code if 100 <= reply.code <= 999 else "INVALID"
            raise ReadFailure(ErrorCategory.DEPENDENCY, f"Core 业务失败（code={code}）")
        if not isinstance(reply.data, dict):
            raise ValueError("缺少有效数据")
        return reply.data

    async def read(self, query: Query) -> Checked:
        if type(query) not in QUERIES:
            raise ReadFailure(ErrorCategory.VALIDATION, "不支持的查询")
        query = type(query).model_validate(query)
        if not self.access.permits(query):
            raise ReadFailure(ErrorCategory.PERMISSION, "查询超出授权范围")
        try:
            async with asyncio.timeout(10):
                return await self._read_checked(query)
        except TimeoutError as exc:
            raise ReadFailure(ErrorCategory.TIMEOUT, "读取超时", retryable=True) from exc
        except (ValueError, ArithmeticError, RecursionError) as exc:
            raise ReadFailure(ErrorCategory.RESULT_CONTRACT, "响应结构、范围或指标异常") from exc

    async def _read_checked(self, query: Query) -> Checked:
        if isinstance(query, Records):
            return await self._records(query)
        raw = await self._data(query)
        if isinstance(query, Summary):
            data = Totals.model_validate(raw)
            _check_echo(data, query, "date", "locationId", "shiftId")
            return Checked(data)
        if isinstance(query, ByDevice):
            data = Devices.model_validate(raw)
            _check_echo(data, query, "date", "locationPrefix", "shiftId")
            if fields := data.mismatches():
                return Checked(data, "conflict", ("设备分项与合计冲突，暂停引用 " + "、".join(fields),))
            return Checked(data)
        if isinstance(query, Trend):
            return _check_trend(TrendData.model_validate(raw), query)
        if isinstance(query, Alarms):
            return _check_alarms(Ranking.model_validate(raw), query)
        details = Details.model_validate(raw)
        _check_echo(details.partInfo, query, "identNo")
        rows = details.processInfos
        if any(not self.access.permits_location(row.locationId) for row in rows):
            raise ReadFailure(ErrorCategory.PERMISSION, "工序超出授权范围")
        if len({row.locationResultUid for row in rows}) != len(rows):
            raise ValueError("重复工序记录")
        if not rows or any(
            not row.results or any(m.resultValue is None for m in row.results) for row in rows
        ):
            return Checked(details, "partial", ("部分工序或检测值缺失。",))
        return Checked(details)

    async def _records(self, query: Records) -> Checked:
        seen: dict[str, Record] = {}
        totals, offsets, origins = [], [], []
        offset = query.offset
        conflict = False
        for _ in range(MAX_PAGES):
            page_query = query.model_copy(update={"offset": offset})
            page = RecordPage.model_validate(await self._data(page_query))
            if len(page.rows) > query.limit:
                raise ValueError("分页响应超限")
            offsets.append(offset)
            totals.append(page.total)
            for index, row in enumerate(page.rows):
                if (
                    row.locationId != query.locationId
                    or not query.startDate <= row.resultDate[:10] <= query.endDate
                ):
                    raise ValueError("记录范围不符")
                uid = row.locationResultUid
                if uid not in seen:
                    seen[uid] = row
                    origins.append((offset, index))
                elif seen[uid] != row:
                    conflict = True
            offset += len(page.rows)
            if not page.rows or offset >= page.total:
                break
        received = offset - query.offset
        data = RecordSet(
            total=totals[-1],
            rows=list(seen.values()),
            offsets=offsets,
            totals=totals,
            row_origins=origins,
            received=received,
            duplicates=received - len(seen),
            total_changed=len(set(totals)) > 1,
            truncated=query.offset > 0 or offset < totals[-1],
        )
        if conflict:
            return Checked(data, "conflict", ("同一记录 ID 出现不同内容。",))
        notes = []
        if data.duplicates:
            notes.append(f"按记录 ID 去除 {data.duplicates} 条重复记录。")
        if data.total_changed or (received and offset > data.total):
            notes.append("分页总数变化或与返回行数不符。")
        if data.truncated:
            notes.append(f"分页未覆盖全部结果，仅检查了 {received} 条记录。")
        return Checked(data, "partial" if notes else "complete", tuple(notes))
