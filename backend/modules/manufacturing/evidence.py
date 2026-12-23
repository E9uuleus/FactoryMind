"""把已校验的数据映射成可复核的原始证据。派生结论另存公式和输入 ID。"""

from datetime import datetime, timezone
from itertools import count
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, model_validator

from backend.modules.bacs.queries import PartDetails, Query
from backend.modules.bacs.readers import Checked, Coverage


Value = str | int | float | bool | None
METRICS = {
    "partCount": ("part_count", "件"),
    "oeeRate": ("oee_rate", "%"),
    "planCount": ("plan_count", "件"),
    "okCount": ("ok_count", "件"),
    "nokCount": ("nok_count", "件"),
    "scrapCount": ("scrap_count", "件"),
    "abortCount": ("abort_count", "件"),
    "cycleTimeSeconds": ("cycle_time", "秒/件"),
    "hasData": ("has_data", ""),
    "durationSeconds": ("duration", "秒"),
    "count": ("alarm_count", "次"),
    "percent": ("relative_duration", "%"),
    "resultState": ("result_state", ""),
    "processNumber": ("process_number", ""),
    "resultDate": ("result_date", ""),
    "identNo": ("part_id", ""),
    "locationResultUid": ("record_id", ""),
    "errorNumber": ("alarm_id", ""),
    "paramName": ("parameter", ""),
    "total": ("record_total", "条"),
}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class Evidence(Contract):
    id: str
    run_id: str
    source: str
    fetched_at: datetime
    tool: str
    scope: dict[str, Value]
    source_path: str
    subject: str | None
    metric: str
    value: Value
    unit: str
    basis: Literal["source_aggregate", "source_record"]


def _row(path: str, row: dict, subject: str | None = None):
    for field, (metric, unit) in METRICS.items():
        if field not in row or (row.get("hasData") is False and field != "hasData"):
            continue
        yield f"{path}.{field}", subject, metric, row[field], unit
    if "resultValue" in row:
        yield f"{path}.resultValue", subject, "measurement", row["resultValue"], row.get("unit") or ""


def _facts(tool: str, data: dict):
    if tool == "production_by_device":
        yield from _row("data.total", data["total"])
    elif tool == "production_summary":
        yield from _row("data", data, data["locationId"])
    elif tool == "production_records":
        yield from _row("data", data, "已查范围")
        for row, (_, index) in zip(data["rows"], data["row_origins"], strict=True):
            yield from _row(f"data.rows[{index}]", row, row["locationResultUid"])
    elif tool == "part_details":
        yield from _row("data.partInfo", data["partInfo"])
        for i, process in enumerate(data["processInfos"]):
            path = f"data.processInfos[{i}]"
            uid = process["locationResultUid"]
            yield from _row(path, process, uid)
            for j, result in enumerate(process["results"]):
                yield from _row(f"{path}.results[{j}]", result, uid)
    for i, item in enumerate(data.get("items", [])):
        subject = item.get("workingDay") or item.get("locationId") or "未归属设备"
        yield from _row(f"data.items[{i}]", item, subject)


def _origins(tool: str, data: dict) -> dict[str | None, int]:
    if tool != "production_records":
        return {}
    origins = {
        row["locationResultUid"]: pos[0] for row, pos in zip(data["rows"], data["row_origins"], strict=True)
    }
    # RecordSet.total 取最后一次 count，不能使用第一页的 offset。
    origins[None] = data["offsets"][-1]
    return origins


class ToolData(Contract):
    status: Literal["ok"] = "ok"
    coverage: Coverage
    run_id: str
    source: str
    tool: str
    scope: dict[str, Value]
    data: dict
    evidence: list[Evidence]
    limitations: tuple[str, ...]
    error: None = None

    @property
    def basis(self):
        return "source_record" if self.tool in {"production_records", "part_details"} else "source_aggregate"

    @model_validator(mode="after")
    def verify(self):
        if self.coverage == "conflict":
            if self.data or self.evidence:
                raise ValueError("冲突的数值不能作为证据")
            return self
        if len({e.id for e in self.evidence}) != len(self.evidence):
            raise ValueError("重复证据 ID")
        offsets = _origins(self.tool, self.data)
        for evidence, fact in zip(self.evidence, _facts(self.tool, self.data), strict=True):
            scope = {**self.scope, "offset": offsets[fact[1]]} if fact[1] in offsets else self.scope
            if (
                evidence.run_id != self.run_id
                or evidence.source != self.source
                or evidence.tool != self.tool
                or evidence.scope != scope
                or evidence.basis != self.basis
                or type(evidence.value) is not type(fact[3])
                or (evidence.source_path, evidence.subject, evidence.metric, evidence.value, evidence.unit)
                != fact
            ):
                raise ValueError("证据与结果不符")
        return self


class EvidenceBook:
    """同一轮的六个工具共享证据序号和记录别名，下一轮重新分配。"""

    def __init__(self):
        self.run_id = uuid4().hex
        self.has_evidence = False
        self.has_gap = False
        self._ids = count(1)
        self._aliases: dict[tuple[str, str], str] = {}
        self._parts: dict[str, str] = {}

    def resolve(self, query: Query) -> Query:
        if isinstance(query, PartDetails) and query.identNo in self._parts:
            return PartDetails(identNo=self._parts[query.identNo])
        return query

    def _mask(self, row: dict):
        for key, prefix in (("identNo", "part"), ("locationResultUid", "record")):
            if key in row:
                raw = row[key]
                alias = self._aliases.setdefault((key, raw), f"{prefix}-{len(self._aliases) + 1}")
                row[key] = alias
                if key == "identNo":
                    self._parts[alias] = raw

    def bind(self, source: str, query: Query, checked: Checked) -> ToolData:
        scope = {"date_basis": query.date_basis, **query.model_dump(exclude_none=True)}
        data = checked.data.model_dump() if checked.coverage != "conflict" else {}
        if not source.startswith("fixture:"):
            self._mask(scope)
            self._mask(data.get("partInfo", {}))
            for row in [*data.get("rows", []), *data.get("processInfos", [])]:
                self._mask(row)
        fetched_at = datetime.now(timezone.utc)
        shared = dict(run_id=self.run_id, source=source, tool=query.tool, scope=scope)
        basis = "source_record" if query.date_basis == "result_date" else "source_aggregate"
        evidence = []
        if data:
            offsets = _origins(query.tool, data)
            for path, subject, metric, value, unit in _facts(query.tool, data):
                origin = (
                    {**shared, "scope": {**scope, "offset": offsets[subject]}}
                    if subject in offsets
                    else shared
                )
                evidence.append(
                    Evidence(
                        **origin,
                        id=f"ev-{next(self._ids):03d}",
                        fetched_at=fetched_at,
                        source_path=path,
                        subject=subject,
                        metric=metric,
                        value=value,
                        unit=unit,
                        basis=basis,
                    )
                )
        result = ToolData(
            **shared, coverage=checked.coverage, data=data, evidence=evidence, limitations=checked.limitations
        )
        # 子节点共享本次证据簿。只统计通过 ToolData 校验的观测，不把模型文字当作证据。
        self.has_gap |= result.coverage != "complete"
        self.has_evidence |= bool(result.evidence) and result.coverage in {"complete", "partial"}
        return result
