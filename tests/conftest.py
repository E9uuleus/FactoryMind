"""隔离测试数据，并在所属生命周期结束时释放 SQLite 连接。"""

import asyncio
import sys

import pytest
import pytest_asyncio


@pytest.fixture(autouse=True)
def isolated_workspace_db(monkeypatch):
    # 普通测试绝不打开本机工作台。持久化用例另传 tmp_path。
    monkeypatch.setenv("FACTORYMIND_DEMO_DB", ":memory:")


@pytest.fixture
def isolated_tool_history(monkeypatch):
    # 合成调用不向个人数据库排入写任务，避免测试的临时事件循环先于 SQLite 连接关闭。
    from backend.modules.tools import conversation_history

    monkeypatch.setattr(conversation_history, "_conversation_history", conversation_history.ToolConversationHistory())


@pytest_asyncio.fixture
async def workflow_journal():
    """在创建测试库的事件循环内关闭 SQLite 工作线程。"""
    from backend.modules.workflow.journal import WorkflowJournal

    journal = WorkflowJournal.memory()
    try:
        await journal.init()
        yield journal
    finally:
        await journal.engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def dispose_loaded_test_database():
    # 旧版接口测试复用应用级引擎，但不运行其 lifespan。只清理已加载的连接池。
    yield
    database = sys.modules.get("backend.database")
    if database is not None:
        asyncio.run(database.engine.dispose())
