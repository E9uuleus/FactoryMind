"""FactoryMind 的工具装配。启动时授予能力，运行时只能在已有范围内开关。"""

from collections.abc import Iterable
from pathlib import Path

from backend.modules.bacs.production import ProductionByDevice, READ_TOOLS, ReadTool
from backend.modules.bacs.readers import BaCSReadPort
from backend.modules.bacs.queries import ReadAccess
from backend.modules.manufacturing.evidence import EvidenceBook
from backend.modules.tools.base import Tool
from backend.modules.tools.registry import ToolRegistry


class FactoryToolRegistry(ToolRegistry):
    """保留 CountBot 的参数校验、OperationLedger、执行和取消语义。"""

    def __init__(self, production: ProductionByDevice | None = None):
        super().__init__()
        self.book = EvidenceBook()
        self.access: ReadAccess | None = None
        self._grants: dict[str, ReadTool] = {}
        if production is not None:
            if type(production) is not ProductionByDevice or production.name != ProductionByDevice.name:
                raise TypeError("仅接受已核验的设备产量工具")
            self._grant(ProductionByDevice, production.reader)

    @classmethod
    def for_reader(cls, reader: BaCSReadPort) -> "FactoryToolRegistry":
        registry = cls()
        registry.access = reader.access
        for tool in READ_TOOLS:
            if reader.access.enabled(tool.query):
                registry._grant(tool, reader)
        return registry

    def _grant(self, tool: type[ReadTool], reader: BaCSReadPort) -> None:
        if tool not in READ_TOOLS or not reader.access.enabled(tool.query):
            raise PermissionError("工具未获授权")
        self.access = reader.access
        instance = tool(reader, self.book)
        self._grants[tool.name] = instance
        super().register(instance)

    def register(self, tool: Tool) -> None:
        raise PermissionError("FactoryMind 不允许动态注册工具")

    def clear(self) -> None:
        self._grants.clear()
        self.access = None
        self.book = EvidenceBook()
        super().clear()
        self._definitions_cache = None

    def for_request(
        self, *, allowed_tools: frozenset[str] | None = None, book: EvidenceBook | None = None,
    ) -> "FactoryToolRegistry":
        # 只共享已授权读端口。操作账本、证据与单件别名按请求隔离。
        child = FactoryToolRegistry()
        child.access = self.access
        if book is not None:
            child.book = book
        for name, tool in self._grants.items():
            if tool.reader.access != self.access:
                raise PermissionError("读端口身份或范围已变更")
            if self.has_tool(name) and (allowed_tools is None or name in allowed_tools):
                child._grant(type(tool), tool.reader)
        return child

    def permits(self, name: str, arguments: dict, access: ReadAccess) -> bool:
        tool = self._grants.get(name)
        if tool is None or tool is not self.get_tool(name) or tool.reader.access != access:
            return False
        try:
            query = self.book.resolve(tool.query.model_validate(arguments))
        except ValueError:
            return True  # 参数错误仍由原 Registry / ReadTool 归类为 VALIDATION。
        return access.permits(query)

    def sync_disabled(self, disabled: Iterable[str] | None) -> bool:
        blocked = {str(item).strip() for item in disabled or ()}
        changed = False
        for name, tool in self._grants.items():
            if name in blocked and self.has_tool(name):
                self.unregister(name)
                changed = True
            elif name not in blocked and not self.has_tool(name):
                super().register(tool)
                changed = True
        return changed


def register_all_tools(workspace: Path, **_legacy_options) -> FactoryToolRegistry:
    """未挂载的上游调用点暂留此签名。工作区、配置和工具名都不构成授权。"""
    return FactoryToolRegistry()


def sync_disabled_tools(registry: ToolRegistry, disabled_tools: Iterable[str] | None) -> bool:
    """兼容长连接的开关更新，绝不依据旧 build_params 重建全量工具。"""
    if not isinstance(registry, FactoryToolRegistry):
        return False
    return registry.sync_disabled(disabled_tools)
