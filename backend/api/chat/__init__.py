"""只在显式访问旧聊天接口时加载桌面路由，避免启动工业查询时导入用户配置。"""

from importlib import import_module

from backend.api.chat.state import get_global_subagent_manager, set_global_subagent_manager


def __dir__():
    return sorted(set(globals()) | set(__all__))


def __getattr__(name):
    # 保留上游的命名导出和私有辅助函数。子模块由 Python 的常规导入机制解析。
    if name in __all__ or name[:1].isupper() or (name.startswith("_") and not name.startswith("__")):
        return getattr(import_module("backend.api.chat._countbot_api"), name)
    raise AttributeError(name)


__all__ = [
    "router",
    "get_agent_loop",
    "send_message",
    "preview_request",
    "list_sessions",
    "create_session",
    "get_session",
    "update_session",
    "delete_session",
    "get_session_messages",
    "get_message_tool_calls",
    "get_tool_call_detail",
    "delete_single_message",
    "clear_session_messages",
    "export_session_context",
    "update_session_summary",
    "delete_session_summary",
    "summarize_session_to_memory",
    "get_session_config",
    "update_session_config",
    "reset_session_config",
    "upload_chat_attachment",
    "download_chat_attachment",
    "download_workspace_file",
    "download_workspace_file_public",
    "set_global_subagent_manager",
    "get_global_subagent_manager",
]
