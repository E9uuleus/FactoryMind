"""为 FactoryMind 装配单轮会话。此模块不初始化上游配置、模型或用户工作区。"""

from importlib import import_module
from typing import Literal

from backend.modules.tools.setup import FactoryToolRegistry


Mode = Literal["demo", "integration"]


def session_tools(app_state, *, mode: Mode) -> FactoryToolRegistry:
    """在入口和会话两处检查运行模式，禁止跨模式借用工具。"""
    if mode not in ("demo", "integration") or getattr(app_state, "mode", None) != mode:
        return FactoryToolRegistry()
    root = getattr(app_state, "factory_tools", None)
    if not isinstance(root, FactoryToolRegistry):
        return FactoryToolRegistry()
    return root.for_request()


def __getattr__(name):
    # 原有路由仍可独立回归。只有显式请求这些旧工厂时才导入其重依赖。
    if name in {"get_agent_loop", "get_user_agent_loop", "build_workspace_agent_loop"}:
        return getattr(import_module("backend.api.chat._countbot_loop"), name)
    raise AttributeError(name)
