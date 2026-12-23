"""用户运行时：按用户构建并缓存独立的 Provider、工作区、记忆与 AgentLoop。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict

from loguru import logger

from backend.modules.agent.loop import AgentLoop
from backend.modules.agent.memory import MemoryStore
from backend.modules.agent.context import ContextBuilder
from backend.modules.config.loader import config_loader
from backend.modules.multiuser.effective import (
    build_provider,
    resolve_model_for_user,
    resolve_persona_for_user,
    resolved_stream_enabled,
)
from backend.modules.workspace import (
    resolve_user_workspace,
    seed_bundled_workspace_resources,
)


@dataclass
class UserRuntime:
    """一个用户的独立运行时。"""

    user_id: str
    workspace: Path
    provider: object
    memory: MemoryStore
    context_builder: ContextBuilder
    tools: object
    subagent_manager: object
    agent_loop: AgentLoop
    model_name: str
    model_source: str
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class UserRuntimeManager:
    """按用户构建与回收运行时。"""

    def __init__(self) -> None:
        self._runtimes: Dict[str, UserRuntime] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------

    async def _build_runtime(self, user) -> UserRuntime:
        from backend.api.chat import state as chat_state
        from backend.database import get_db_session_factory
        from backend.modules.agent.subagent import SubagentManager
        from backend.modules.tools.setup import FactoryToolRegistry

        workspace = resolve_user_workspace(user)
        workspace.mkdir(parents=True, exist_ok=True)
        seed_bundled_workspace_resources(workspace)

        memory_dir = workspace / "memory"
        memory_dir.mkdir(parents=True, exist_ok=True)
        memory = MemoryStore(memory_dir)

        resolved = await resolve_model_for_user(user)
        provider = build_provider(resolved)
        persona = await resolve_persona_for_user(user)
        config = config_loader.config

        context_builder = ContextBuilder(
            workspace=workspace,
            memory=memory,
            persona_config=persona,
            injection_config=config.injection,
            owner_id=user.owner_id,
        )

        tools = FactoryToolRegistry()
        subagent_manager = SubagentManager(
            factory_tools=tools,
            provider=provider,
            workspace=workspace,
            model=resolved.model_id,
            temperature=config.model.temperature,
            max_tokens=config.model.max_tokens,
            db_session_factory=get_db_session_factory(),
            config_loader=config_loader,
        )

        agent_loop = AgentLoop(
            provider=provider,
            workspace=workspace,
            tools=tools,
            context_builder=context_builder,
            subagent_manager=subagent_manager,
            model=resolved.model_id,
            max_iterations=config.model.max_iterations,
            max_retries=3,
            retry_delay=1.0,
            temperature=config.model.temperature,
            max_tokens=config.model.max_tokens,
            thinking_enabled=config.model.thinking_enabled,
            stream_enabled=resolved_stream_enabled(
                resolved, fallback=config.model.stream_enabled
            ),
            reasoning_level=config.model.reasoning_level,
        )

        # 让任务 API 能找到这个用户的 SubagentManager
        chat_state.register_user_subagent_manager(user.owner_id, subagent_manager)

        logger.info(
            f"Built runtime for user {user.username} "
            f"(model={resolved.source}:{resolved.provider_id}/{resolved.model_id}, "
            f"workspace={workspace})"
        )

        return UserRuntime(
            user_id=user.owner_id or "",
            workspace=workspace,
            provider=provider,
            memory=memory,
            context_builder=context_builder,
            tools=tools,
            subagent_manager=subagent_manager,
            agent_loop=agent_loop,
            model_name=resolved.model_id,
            model_source=resolved.source,
        )

    # ------------------------------------------------------------------
    # 获取 / 失效
    # ------------------------------------------------------------------

    async def get(self, user) -> UserRuntime:
        """获取（必要时构建）用户运行时。管理员不走这里。"""
        if getattr(user, "is_admin", False) or not getattr(user, "owner_id", None):
            raise RuntimeError("admin runtime must use app.state.shared")

        user_id = user.owner_id
        cached = self._runtimes.get(user_id)
        if cached is not None:
            return cached

        async with self._lock:
            cached = self._runtimes.get(user_id)
            if cached is not None:
                return cached
            runtime = await self._build_runtime(user)
            self._runtimes[user_id] = runtime
            return runtime

    async def get_agent_loop(self, user) -> AgentLoop:
        return (await self.get(user)).agent_loop

    async def get_subagent_manager(self, user):
        return (await self.get(user)).subagent_manager

    async def get_workspace(self, user) -> Path:
        return (await self.get(user)).workspace

    def invalidate(self, user_id: str) -> None:
        """丢弃缓存，下次请求重建（改配置、改模型、禁用后调用）。"""
        if not user_id:
            return
        try:
            from backend.modules.multiuser.user_mcp import user_mcp_manager

            user_mcp_manager.schedule_disconnect(user_id)
        except Exception as exc:
            logger.debug(f"User MCP cleanup skipped: {exc}")
        runtime = self._runtimes.pop(user_id, None)
        if runtime is not None:
            from backend.api.chat import state as chat_state

            chat_state.unregister_user_subagent_manager(user_id)
            logger.info(f"Invalidated runtime for user {user_id}")

    def invalidate_all(self) -> None:
        for user_id in list(self._runtimes.keys()):
            self.invalidate(user_id)

    async def shutdown(self, user_id: str) -> None:
        self.invalidate(user_id)


# 全局单例
user_runtime_manager = UserRuntimeManager()
