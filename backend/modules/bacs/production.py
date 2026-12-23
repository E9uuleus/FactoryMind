"""六个只读工具保留 CountBot 的执行状态，只有成功才返回证据 JSON。"""

from pydantic import ValidationError

from backend.modules.manufacturing.evidence import EvidenceBook
from backend.modules.tools.base import Tool
from backend.modules.tools.execution import ErrorCategory, RetrySafety, SideEffectState, ToolResult

from .fixtures import FOLDER, FixtureReader, SAMPLE_SCOPE as SAMPLE_SCOPE, SINGLE_ACCESS
from .queries import Alarms, ByDevice, PartDetails, Query, Records, Summary, Trend
from .readers import BaCSReadPort, ReadFailure


_FIXTURE = FOLDER / "production_by_device.json"
MAX_OUTPUT_BYTES = 2 * 1024 * 1024


def fixture_reader() -> FixtureReader:
    return FixtureReader(current=_FIXTURE.read_bytes())


class ReadTool(Tool):
    query: type[Query]

    def __init__(self, reader: BaCSReadPort, book: EvidenceBook):
        self.reader = reader
        self.book = book

    @property
    def parameters(self):
        return self.query.model_json_schema()

    async def execute_outcome(self, **arguments) -> ToolResult:
        try:
            query = self.book.resolve(self.query.model_validate(arguments))
        except ValidationError:
            return ToolResult.failure(
                ErrorCategory.VALIDATION, "查询条件无效", side_effect_state=SideEffectState.NOT_ATTEMPTED
            )
        try:
            checked = await self.reader.read(query)
            result = self.book.bind(self.reader.source, query, checked)
            output = result.model_dump_json()
            if len(output.encode()) > MAX_OUTPUT_BYTES:
                raise ReadFailure(ErrorCategory.RESULT_CONTRACT, "结果过大，请缩小查询范围")
            return ToolResult.success(output=output, retry_safety=RetrySafety.SAFE)
        except ReadFailure as exc:
            return ToolResult.failure(
                exc.category,
                str(exc),
                retryable=exc.retryable,
                retry_safety=RetrySafety.SAFE if exc.retryable else RetrySafety.UNKNOWN,
            )
        except Exception:
            # 对未知异常保留不确定状态，禁止泄露原始响应、地址、标识或异常正文。
            return ToolResult.unknown_outcome(ErrorCategory.INTERNAL, "查询结果无法确认")


class ProductionSummary(ReadTool):
    query = Summary
    name = query.tool
    description = "按工作日、班次和设备查生产摘要。省略设备需全范围授权。"


class ProductionByDevice(ReadTool):
    query = ByDevice
    name = query.tool
    description = "按工作日、班次和系列前缀核对各设备与合计。省略系列需全范围授权。"

    @classmethod
    def from_fixture(cls) -> "ProductionByDevice":
        """兼容仅获准查询 S1 固定口径的调用方。"""
        return cls(FixtureReader(current=_FIXTURE.read_bytes(), access=SINGLE_ACCESS), EvidenceBook())


class ProductionTrend(ReadTool):
    query = Trend
    name = query.tool
    description = "查询同班工作日趋势。缺报日不能按零补齐。"


class ProductionRecords(ReadTool):
    query = Records
    name = query.tool
    description = "按自然日和设备查询过站记录，最多五页，不能筛选班次或结果状态。"


class PartDetailsTool(ReadTool):
    query = PartDetails
    name = query.tool
    description = "只读已授权整件的工序和检测值。按过站记录 ID 关联。"


class AlarmSummary(ReadTool):
    query = Alarms
    name = query.tool
    description = "按设备、工作日和班次查询告警排行。百分比相对最大时长。"


READ_TOOLS = (
    ProductionSummary,
    ProductionByDevice,
    ProductionTrend,
    ProductionRecords,
    PartDetailsTool,
    AlarmSummary,
)
