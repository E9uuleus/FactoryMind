"""运行期 provider 与模型参数解析。"""

import asyncio
from contextlib import asynccontextmanager
from copy import copy
from dataclasses import dataclass
from typing import Any, Dict, Optional

from loguru import logger

from backend.modules.manufacturing.run import EvidenceUnavailable, RunContext, RunStopped


@dataclass
class AgentRuntimeBases:
    """AgentLoop 的基线运行配置（未应用 model_override 前）。"""

    provider: Any
    model: Optional[str]
    temperature: float
    max_tokens: int
    max_iterations: int
    thinking_enabled: bool
    stream_enabled: bool
    reasoning_level: Optional[str]
    max_retries: int


def resolve_execution_runtime(
    bases: AgentRuntimeBases,
    model_override: Optional[Dict[str, Any]] = None,
) -> tuple[Any, Optional[str], float, int, int, bool, bool, Optional[str]]:
    """解析当前消息执行应使用的 provider 和模型参数。"""
    base_provider = bases.provider
    base_model = bases.model
    base_temperature = bases.temperature
    base_max_tokens = bases.max_tokens
    base_max_iterations = bases.max_iterations
    base_thinking_enabled = bases.thinking_enabled
    base_stream_enabled = bases.stream_enabled
    base_reasoning_level = bases.reasoning_level
    base_api_mode = getattr(base_provider, "api_mode", "chat_completions")

    if not model_override:
        return (
            base_provider,
            base_model,
            base_temperature,
            base_max_tokens,
            base_max_iterations,
            base_thinking_enabled,
            base_stream_enabled,
            base_reasoning_level,
        )

    candidate_provider = base_provider
    candidate_model = model_override.get("model", base_model)
    candidate_temperature = model_override.get("temperature", base_temperature)
    candidate_max_tokens = model_override.get("max_tokens", base_max_tokens)
    candidate_max_iterations = model_override.get(
        "max_iterations",
        base_max_iterations,
    )
    candidate_api_mode = model_override.get("api_mode", base_api_mode)
    candidate_thinking_enabled = model_override.get(
        "thinking_enabled",
        base_thinking_enabled,
    )
    candidate_stream_enabled = model_override.get("stream_enabled")
    if candidate_stream_enabled is None:
        candidate_stream_enabled = base_stream_enabled
    candidate_reasoning_level = model_override.get(
        "reasoning_level",
        base_reasoning_level,
    )

    override_provider = model_override.get("provider")
    override_api_key = model_override.get("api_key") or None
    override_api_base = model_override.get("api_base") or None
    # 调用方已按身份解析好 provider 实例（如普通用户的自有模型），直接使用
    override_provider_instance = model_override.get("provider_instance")

    if override_provider_instance is not None:
        candidate_provider = override_provider_instance
    elif override_provider or override_api_key or override_api_base:
        try:
            from backend.modules.providers import create_provider
            from backend.modules.config.loader import config_loader
            from backend.modules.providers.runtime import (
                build_provider_unavailable_message,
                get_provider_runtime_state,
            )

            provider_id = override_provider or config_loader.config.model.provider
            runtime_state = get_provider_runtime_state(
                config_loader.config,
                provider_id,
                api_key_override=override_api_key,
                api_base_override=override_api_base,
            )
            if not runtime_state.selectable:
                raise ValueError(
                    build_provider_unavailable_message(
                        provider_id,
                        runtime_state.reason,
                    )
                )

            candidate_provider = create_provider(
                api_key=runtime_state.api_key or None,
                api_keys=runtime_state.api_keys or None,
                api_base=runtime_state.api_base,
                default_model=candidate_model,
                api_mode=candidate_api_mode,
                timeout=getattr(base_provider, "timeout", 120.0),
                max_retries=getattr(
                    base_provider, "max_retries", bases.max_retries
                ),
                provider_id=provider_id,
                api_type=runtime_state.api_type,
                stream_enabled=candidate_stream_enabled,
            )
        except Exception as exc:
            logger.warning(
                "Failed to create runtime provider override, falling back to base runtime config: "
                f"{exc}"
            )
            return (
                base_provider,
                base_model,
                base_temperature,
                base_max_tokens,
                base_max_iterations,
                base_thinking_enabled,
                base_stream_enabled,
                base_reasoning_level,
            )

    return (
        candidate_provider,
        candidate_model,
        candidate_temperature,
        candidate_max_tokens,
        candidate_max_iterations,
        candidate_thinking_enabled,
        candidate_stream_enabled,
        candidate_reasoning_level,
    )


def snapshot_loop(template, tools):
    """节点只复用服务端选定的配置。工具、Key、循环计数、会话写入按运行隔离。"""
    loop = copy(template)
    loop.provider = copy(template.provider)
    if getattr(loop.provider, "api_keys", None):
        loop.provider.api_keys = list(loop.provider.api_keys)
    loop.model = loop.model or getattr(loop.provider, "default_model", None)
    loop.tools = tools
    loop.context_builder = loop.session_manager = loop.subagent_manager = None
    loop.max_retries = min(2, max(1, template.max_retries))
    loop._key_rotation_count = 0
    loop._frozen_runtime = True
    return loop


class _RequestMeter:
    """一次模型流可包含多次 SDK / HTTP 派发。先预留，实际发出才扣请求次数。"""

    def __init__(self, run: RunContext, node_id: str, kwargs: dict):
        from backend.modules.compression.tokens import estimate_request_tokens

        self.run, self.node_id = run, node_id
        self.prompt = estimate_request_tokens(kwargs["messages"], tools=kwargs["tools"])
        self.maximum = kwargs["max_tokens"] or 4096
        self.emitted = False
        self.reserved = 0
        self.reserve()
        kwargs["max_tokens"] = self.reserved - self.prompt

    def reserve(self):
        self.dispatched = False
        self.usage = None
        self.reserved = self.prompt + self.run.reserve_model(self.prompt, self.maximum)

    def dispatch(self, params: dict):
        try:
            self.run.check()
            if self.emitted:
                raise self.run.stop("interrupted", "stream_replay")
            if self.dispatched:
                self.close()
                self.reserve()
            for key in ("max_tokens", "max_output_tokens", "max_completion_tokens"):
                if key in params:
                    params[key] = min(params[key], self.reserved - self.prompt)
            turn = self.run.turn
            if turn and turn.budget is not None and not turn.budget.take():
                raise self.run.stop("budget_exhausted", "live_requests")
            self.dispatched = True
            self.run.emit("model_dispatch", node_id=self.node_id)
        except RunStopped as exc:
            # 供应商适配层会捕获 Exception 并重试。控制信号必须穿过这些处理器。
            raise asyncio.CancelledError from exc

    def observe(self, chunk):
        self.run.check()
        if chunk.usage:
            self.usage = chunk.usage
        if chunk.content or chunk.tool_call or chunk.reasoning_content or chunk.native_events:
            self.emitted = True

    def close(self):
        if self.reserved:
            self.run.settle_model(self.node_id, self.reserved, self.dispatched, self.usage)
            self.reserved = 0


@asynccontextmanager
async def model_stream(provider, run, node_id, **kwargs):
    """内建模型在真实请求点计数。回放 Provider 一次 chat_stream 对应一次请求。"""
    meter = _RequestMeter(run, node_id, kwargs) if run else None
    try:
        if meter:
            if hasattr(type(provider), "request_guard"):
                provider = copy(provider)
                provider.request_guard = meter.dispatch
            else:
                meter.dispatch(kwargs)
        stream = provider.chat_stream(**kwargs)
        try:
            yield stream, meter
        finally:
            if hasattr(stream, "aclose"):
                await stream.aclose()
    except asyncio.CancelledError:
        if run and run.is_cancelled:
            raise RunStopped(run.reason) from None
        raise
    except (EvidenceUnavailable, RunStopped):
        raise
    except Exception as exc:
        if meter:
            if meter.emitted:
                raise run.stop("interrupted", "model_error") from exc
            raise run.node_failure(node_id, "failed", "model_error") from exc
        raise
    finally:
        if meter:
            meter.close()
