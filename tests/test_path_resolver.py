"""保留 Registry 和 Wiki 仍在使用的工作区路径解析。"""
from pathlib import Path

import pytest

from backend.modules.tools._path_resolver import resolve_path
from backend.modules.workspace import manager as workspace_manager_module


@pytest.fixture
def workspace(tmp_path):
    """把全局工作空间指向临时目录，测试结束后恢复原值。"""
    manager = workspace_manager_module.workspace_manager
    original = manager._workspace_path
    ws = tmp_path / "ws"
    ws.mkdir()
    manager._workspace_path = ws
    try:
        yield ws
    finally:
        manager._workspace_path = original


def test_absolute_path_returned_as_is(workspace):
    """绝对路径原样返回（不拼接工作空间）。"""
    target = workspace / "sub" / "file.txt"
    assert resolve_path(str(target)) == target.resolve()


def test_relative_path_resolved_against_workspace(workspace):
    """相对路径按当前工作空间解析，而不是进程 CWD。"""
    resolved = resolve_path("screenshots/desktop_20260917_120000.png")
    assert resolved == (workspace / "screenshots" / "desktop_20260917_120000.png").resolve()


def test_workspace_hot_switch_is_followed(workspace, tmp_path):
    """工作空间热切换后，解析立即跟随新路径，无需重建工具实例。"""
    assert resolve_path("a.txt") == (workspace / "a.txt").resolve()

    new_ws = tmp_path / "ws2"
    new_ws.mkdir()
    workspace_manager_module.workspace_manager._workspace_path = new_ws

    assert resolve_path("a.txt") == (new_ws / "a.txt").resolve()


def test_fallback_to_cwd_when_workspace_unavailable(workspace, monkeypatch):
    """工作空间单例不可用时兜底进程 CWD，不抛异常。"""

    class _BrokenWorkspaceManager:
        @property
        def workspace_path(self):
            raise RuntimeError("workspace not ready")

    # resolve_path 从包级导入 workspace_manager，需补丁包属性
    import backend.modules.workspace as workspace_package

    monkeypatch.setattr(workspace_package, "workspace_manager", _BrokenWorkspaceManager())
    assert resolve_path("a.txt") == (Path.cwd() / "a.txt").resolve()
