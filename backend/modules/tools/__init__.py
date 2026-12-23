"""FactoryMind 工具接口。注册表以服务端授予的读权限为准。"""

from backend.modules.tools.base import Tool
from backend.modules.tools.registry import ToolRegistry

__all__ = ["Tool", "ToolRegistry"]
