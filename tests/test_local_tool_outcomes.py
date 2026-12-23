"""已迁移本地 Tool producer 的 PR2 确定性覆盖。"""

import asyncio
from pathlib import Path

from backend.modules.tools.execution import (
    ErrorCategory,
    ExecutionState,
    RetrySafety,
    SideEffectState,
)
from backend.modules.tools.memory_tool import MemoryReadTool, MemorySearchTool, MemoryTool, MemoryWriteTool
from backend.modules.tools.registry import ToolRegistry
from backend.modules.wiki.tool import WikiTool


def run(coro):
    return asyncio.run(coro)


def outcome_for(tool, arguments):
    registry = ToolRegistry()
    registry.register(tool)
    return run(registry.execute_outcome(tool.name, arguments))


def test_memory_tools_are_action_aware_and_legacy_subclasses_are_migrated(tmp_path: Path):
    from backend.modules.memory import MemoryService

    memory = MemoryService(tmp_path / "memory")
    write = outcome_for(MemoryTool(memory), {"action": "remember", "value": "remember"})
    search = outcome_for(MemoryTool(memory), {"action": "recall", "query": "remember"})
    read = outcome_for(MemoryTool(memory), {"action": "list"})
    invalid = outcome_for(MemoryTool(memory), {"action": "write", "value": "x"})
    assert write.state is ExecutionState.SUCCEEDED
    assert (write.retry_safety, write.side_effect_state) == (RetrySafety.UNSAFE, SideEffectState.COMMITTED)
    assert (search.retry_safety, search.side_effect_state) == (RetrySafety.SAFE, SideEffectState.NOT_APPLICABLE)
    assert (read.retry_safety, read.side_effect_state) == (RetrySafety.SAFE, SideEffectState.NOT_APPLICABLE)
    assert invalid.state is ExecutionState.FAILED
    assert invalid.error_category is ErrorCategory.VALIDATION
    assert outcome_for(MemoryWriteTool(memory), {"content": "legacy"}).state is ExecutionState.SUCCEEDED
    assert outcome_for(MemorySearchTool(memory), {"keywords": "legacy"}).state is ExecutionState.SUCCEEDED
    assert outcome_for(MemoryReadTool(memory), {}).state is ExecutionState.SUCCEEDED


def test_memory_write_failure_after_boundary_is_unknown_outcome(tmp_path: Path):
    from backend.modules.memory import MemoryService

    memory = MemoryService(tmp_path / "memory")

    def _boom(*args, **kwargs):
        raise OSError("memory persistence uncertain")

    # 写入恰好发生在持久化边界之后：可能已落地，不能声称未尝试
    memory.remember = _boom
    outcome = outcome_for(MemoryTool(memory), {"action": "remember", "value": "remember"})
    assert (outcome.state, outcome.error_category, outcome.side_effect_state) == (
        ExecutionState.UNKNOWN_OUTCOME,
        ErrorCategory.EXECUTION,
        SideEffectState.UNKNOWN,
    )


def test_wiki_read_and_mutation_actions_have_explicit_outcomes(tmp_path: Path):
    tool = WikiTool(tmp_path)
    created = outcome_for(tool, {"action": "create", "title": "Entry", "content": "body"})
    assert (created.state, created.retry_safety, created.side_effect_state) == (ExecutionState.SUCCEEDED, RetrySafety.UNSAFE, SideEffectState.COMMITTED)
    read = outcome_for(tool, {"action": "get", "slug": "entry"})
    assert (read.state, read.retry_safety, read.side_effect_state) == (ExecutionState.SUCCEEDED, RetrySafety.SAFE, SideEffectState.NOT_APPLICABLE)
    updated = outcome_for(tool, {"action": "update", "slug": "entry", "content": "new"})
    deleted = outcome_for(tool, {"action": "delete", "slug": "entry"})
    synced = outcome_for(tool, {"action": "sync"})
    assert updated.state is deleted.state is synced.state is ExecutionState.SUCCEEDED
    missing = outcome_for(tool, {"action": "get", "slug": "entry"})
    assert (missing.state, missing.error_category, missing.retry_safety) == (ExecutionState.FAILED, ErrorCategory.VALIDATION, RetrySafety.SAFE)


def test_wiki_post_mutation_exception_preserves_uncertainty(tmp_path: Path, monkeypatch):
    tool = WikiTool(tmp_path)
    monkeypatch.setattr(tool._service, "add_document", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("index unavailable")))
    outcome = outcome_for(tool, {"action": "create", "title": "Entry", "content": "body"})
    assert (outcome.state, outcome.side_effect_state, outcome.retry_safety) == (ExecutionState.UNKNOWN_OUTCOME, SideEffectState.UNKNOWN, RetrySafety.UNSAFE)
