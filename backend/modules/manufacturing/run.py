"""一次运行共享的资源和终态。所有准入与结算同步发生在同一个事件循环。"""

from __future__ import annotations

import asyncio
import math
import time
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from backend.modules.bacs.queries import ReadAccess
from backend.modules.tools.execution import ExecutionState, SideEffectState, ToolExecutionOutcome
from backend.modules.tools.outcome_projection import project_attempt

if TYPE_CHECKING:
    from .single_agent import AgentTurn
    from .collaboration import WorkflowTurn


Terminal = Literal[
    "completed", "partial", "failed", "cancelled", "timed_out", "budget_exhausted", "interrupted"
]


@dataclass(frozen=True)
class RunLimits:
    max_model_requests: int = 8
    max_tool_attempts: int = 12
    max_parallel_nodes: int = 3
    max_tokens: int = 131072
    timeout_seconds: float = 120
    tool_timeout_seconds: float = 30

    def __post_init__(self):
        for value in (self.max_model_requests, self.max_tool_attempts, self.max_tokens, self.max_parallel_nodes):
            if type(value) is not int or value < 0:
                raise ValueError("运行额度必须为非负整数")
        if not self.max_parallel_nodes:
            raise ValueError("并发节点数必须大于零")
        for seconds in (self.timeout_seconds, self.tool_timeout_seconds):
            if not math.isfinite(seconds) or seconds <= 0:
                raise ValueError("超时必须是正数")


@dataclass(frozen=True)
class RunSpec:
    run_id: str
    session_id: str
    access: ReadAccess
    tools: frozenset[str]
    model: str
    provider_id: str
    limits: RunLimits
    deadline: float


@dataclass(frozen=True)
class Ownership:
    run_id: str
    node_id: str
    parent_id: str
    task_id: str


class RunStopped(Exception):
    """停止派发，最终状态由 RunService 在回收子任务后发布。"""


class EvidenceUnavailable(Exception):
    """已知的节点证据缺口。调度器记录失败，运行级取消和预算仍由 RunStopped 处理。"""


class RunContext:
    def __init__(self, spec: RunSpec, turn: AgentTurn | WorkflowTurn | None = None):
        self.spec = spec
        self.turn = turn
        self.state = "queued"
        self.reason = ""
        self._stop: Terminal | None = None
        self._finished = asyncio.Event()
        self._changed = asyncio.Event()
        self.slots = asyncio.Semaphore(spec.limits.max_parallel_nodes)
        self._children: dict[str, Ownership] = {}
        self.outputs: dict[str, str] = {}
        self._events: list[dict] = []
        self._started = time.perf_counter_ns()
        self.model_requests = self.logical_calls = self.tool_attempts = 0
        self.tokens_charged = self.tokens_reserved = self.tokens_estimated = 0
        self._reserved_attempts = self._reserved_models = 0
        self.emit("queued")

    @property
    def run_id(self):
        return self.spec.run_id

    @property
    def is_cancelled(self):
        return self._stop is not None or self._finished.is_set()

    @property
    def children(self):
        return MappingProxyType(self._children)

    def attach(self, node_id: str, task_id: str):
        if node_id in self._children:
            raise self.stop("failed", "duplicate_node")
        self._children[node_id] = Ownership(self.run_id, node_id, self.run_id, task_id)

    @property
    def events(self):
        # 观察方可以序列化快照，不能篡改后续审计和终态。
        return deepcopy(self._events)

    @property
    def audit(self):
        # 只取同一记录的白名单投影，不重新解析消息或再写一份执行结果。
        return tuple(event["attempt"].copy() for event in self._events if event["kind"] == "tool_attempt")

    def attempt_for(self, node_id: str, outcome: ToolExecutionOutcome):
        for event in reversed(self._events):
            if (event["kind"] == "tool_attempt" and event["node_id"] == node_id
                    and event["attempt"]["attempt_id"] == outcome.attempt_id):
                return event["attempt"].copy()
        raise ValueError("工具响应缺少本节点的审计记录")

    def turn_for(self, node_id: str):
        return self.turn.for_node(node_id) if self.turn else None

    def emit(self, kind: str, **fields):
        if not self._finished.is_set():
            self._events.append(dict(run_id=self.run_id, seq=len(self._events) + 1, kind=kind,
                                     elapsed_ns=time.perf_counter_ns() - self._started, **fields))
            self._changed.set()

    async def updates(self):
        """单次执行可以有多个观察者。掉线只结束观察，终态从同一份事件记录读取。"""
        offset = 0
        while True:
            if offset < len(self._events):
                batch = deepcopy(self._events[offset:])
                offset += len(batch)
                yield batch
            elif self._finished.is_set():
                return
            else:
                self._changed.clear()
                await self._changed.wait()

    def node_failure(self, node_id: str, state: Terminal, reason: str):
        """只隔离可选分支的取证故障。预算、越权、主动取消与总截止仍中止整轮。"""
        self.check()
        turn = self.turn_for(node_id)
        if turn and turn.optional:
            return turn.unavailable(reason)
        return self.stop(state, reason)

    def stop(self, state: Terminal, reason: str) -> RunStopped:
        if not self.is_cancelled:
            self._stop, self.reason = state, reason
        return RunStopped(self.reason)

    def check(self):
        if self.is_cancelled:
            raise RunStopped(self.reason)
        if asyncio.get_running_loop().time() >= self.spec.deadline:
            raise self.stop("timed_out", "deadline")

    def finish(self):
        if self._finished.is_set():
            return
        self.state = self._stop or "completed"
        self.emit("terminal", state=self.state, reason=self.reason)
        self._finished.set()

    async def wait(self) -> RunContext:
        await self._finished.wait()
        return self

    def reserve_model(self, prompt: int, maximum: int) -> int:
        self.check()
        limits = self.spec.limits
        if self.model_requests + self._reserved_models >= limits.max_model_requests:
            raise self.stop("budget_exhausted", "model_requests")
        remaining = limits.max_tokens - self.tokens_charged - self.tokens_reserved
        output = min(maximum, remaining - prompt)
        if output < 1:
            raise self.stop("budget_exhausted", "tokens")
        self._reserved_models += 1
        self.tokens_reserved += prompt + output
        return output

    def settle_model(self, node_id: str, reserved: int, dispatched: bool, usage: dict | None):
        self._reserved_models -= 1
        self.tokens_reserved -= reserved
        if not dispatched:
            return
        self.model_requests += 1
        from backend.modules.session.usage_recorder import normalize_usage

        actual = normalize_usage(usage)["total_tokens"]
        if actual <= 0:
            # 无 usage 的中断也可能计费。保守扣留本次预留值，明确区分估计与实报。
            self.tokens_estimated += reserved
        self.tokens_charged += actual if actual > 0 else reserved
        self.emit("model_request", node_id=node_id, tokens=actual if actual > 0 else None, reserved=reserved)
        if self.tokens_charged > self.spec.limits.max_tokens:
            self.stop("budget_exhausted", "tokens")

    def reserve_attempt(self):
        self.check()
        if self.tool_attempts + self._reserved_attempts >= self.spec.limits.max_tool_attempts:
            raise self.stop("budget_exhausted", "tool_attempts")
        self._reserved_attempts += 1

    def settle_attempt(self, node_id: str, outcome, source: str):
        self._reserved_attempts -= 1
        if not isinstance(outcome, ToolExecutionOutcome):
            return
        attempted = outcome.side_effect_state is not SideEffectState.NOT_ATTEMPTED
        if attempted:
            self.tool_attempts += 1
        record = project_attempt(outcome, source=source, task_id=self.children[node_id].task_id)
        # 调用 ID 来自模型，未经过信任边界。关联只用服务端的 operation_id / attempt_id。
        record["correlation_id"] = None
        hint = {
            ExecutionState.SUCCEEDED: "查询成功",
            ExecutionState.FAILED: "查询失败",
            ExecutionState.CANCELLED: "查询已取消",
            ExecutionState.UNKNOWN_OUTCOME: "结果无法确认，已停止重试",
        }[outcome.state]
        self.emit("tool_attempt", node_id=node_id, attempt=record, charged=attempted, hint=hint)
