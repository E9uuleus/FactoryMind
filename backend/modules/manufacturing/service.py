"""进程内运行入口。服务端传入模型模板和授权工具，外部请求不能指定 Provider。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from .run import EvidenceUnavailable, RunContext, RunLimits, RunSpec, RunStopped

if TYPE_CHECKING:
    from .single_agent import AgentTurn
    from .collaboration import WorkflowTurn
    from backend.modules.agent.loop import AgentLoop
    from backend.modules.agent.subagent import SubagentManager
    from backend.modules.tools.setup import FactoryToolRegistry


@dataclass(frozen=True)
class Node:
    node_id: str
    message: str
    allowed_tools: frozenset[str] | None = None


class RunService:
    """拥有调度任务和运行终态。完成后释放执行对象，调用方可继续读取返回的上下文。"""

    def __init__(self, registry: FactoryToolRegistry, *, manager: SubagentManager | None = None):
        self.registry = registry
        self.manager = manager
        self._gate = None
        self._active: dict[str, tuple[RunContext, asyncio.Task]] = {}
        self._closed = False

    def submit(self, template: AgentLoop, *, session_id: str, message: str,
               allowed_tools: frozenset[str] | None = None, limits: RunLimits = RunLimits(),
               on_delta: Callable[[str, str], None] | None = None,
               turn: AgentTurn | WorkflowTurn | None = None, run_id: str | None = None) -> RunContext:
        return self.submit_nodes(template, session_id=session_id, nodes=(Node("main", message),),
                                 allowed_tools=allowed_tools, limits=limits, on_delta=on_delta, turn=turn, run_id=run_id)

    def submit_nodes(self, template: AgentLoop, *, session_id: str, nodes: tuple[Node, ...],
                     allowed_tools: frozenset[str] | None = None, limits: RunLimits = RunLimits(),
                     on_delta: Callable[[str, str], None] | None = None,
                     turn: AgentTurn | WorkflowTurn | None = None, run_id: str | None = None) -> RunContext:
        """只接受服务端节点。一次性冻结所有节点，排队期间修改模板不影响在途运行。"""
        from .collaboration import WorkflowTurn
        from backend.modules.agent.runtime_resolution import snapshot_loop
        from backend.modules.agent.session_gate import SessionTurnGate
        from backend.modules.agent.subagent import SubagentManager

        if self._closed:
            raise RuntimeError("运行服务已关闭")
        if (not session_id or not nodes or any(not node.node_id for node in nodes)
                or len({node.node_id for node in nodes}) != len(nodes)):
            raise ValueError("需要会话和不重复的节点 ID")
        root = self.registry.for_request(allowed_tools=allowed_tools)
        if run_id is not None:
            # Demo 先提交排队记录。沿用服务端分配的运行 ID，证据和事件不再二次编号。
            if not run_id or run_id in self._active:
                raise ValueError("运行 ID 无效或重复")
            root.book.run_id = run_id
        if root.access is None:
            raise PermissionError("未绑定读端口身份")
        if self._gate is None:
            self._gate = SessionTurnGate()
        if self.manager is None:
            self.manager = SubagentManager(None, template.workspace, "", factory_tools=self.registry)
        spec = RunSpec(
            root.book.run_id, session_id, root.access, frozenset(root.tool_names),
            template.model or getattr(template.provider, "default_model", "") or "",
            getattr(template.provider, "provider_id", "") or "",
            limits, asyncio.get_running_loop().time() + limits.timeout_seconds,
        )
        if turn:
            if len(nodes) != 1 or nodes[0].node_id != "main" or on_delta:
                raise ValueError("分析入口仅接受当轮问题，模型原文不能输出到聊天")
            turn.start(root)
            if isinstance(turn, WorkflowTurn):
                nodes = tuple(
                    Node(step.node_id, nodes[0].message, frozenset(step.meta["tools"]))
                    for step in turn.spec.nodes if step.meta["tools"]
                )
        run = RunContext(spec, turn)
        prepared = {
            node.node_id: (node, snapshot_loop(template, root.for_request(
                allowed_tools=node.allowed_tools, book=root.book,
            ))) for node in nodes
        }
        task = asyncio.create_task(self._drive(run, root.book, prepared, on_delta), name=f"factorymind:{run.run_id}")
        self._active[run.run_id] = run, task
        # 即使在协程首次获得执行权前取消，也要发布唯一终态。
        task.add_done_callback(lambda done: self._finish(run, done))
        return run

    def _finish(self, run, task):
        self._active.pop(run.run_id, None)
        if task.cancelled():
            run.stop("cancelled", "cancelled")
        elif task.exception() is not None:
            run.stop("failed", "runtime_error")
        run.finish()

    async def _drive(self, run: RunContext, book, prepared, on_delta):
        from .collaboration import WorkflowTurn

        # SessionTurnGate 会记录排队超时，用稳定的匿名键隔离同名会话。
        identity = json.dumps((run.spec.access.principal, run.spec.session_id))
        session = hashlib.sha256(identity.encode()).hexdigest()
        acquired = False
        workers = set()
        owned = set()

        async def dispatch(node_id):
            run.check()
            node, loop = prepared[node_id]
            task_id = self.manager.create_task(
                node.node_id, node.message, session_id=run.spec.session_id,
                run_context=run, node_loop=loop, event_callback=on_delta,
            )
            owned.add(task_id)
            run.attach(node.node_id, task_id)
            await self.manager.execute_task(task_id)
            worker = self.manager.running_tasks[task_id]
            workers.add(worker)
            return worker

        try:
            async with asyncio.timeout_at(run.spec.deadline):
                await self._gate.acquire(session)
                acquired = True
                run.check()
                if isinstance(run.turn, WorkflowTurn):
                    await self._workflow(run, dispatch)
                else:
                    for node_id in prepared:
                        await dispatch(node_id)
                    # asyncio.wait 不会把父任务取消广播给共享管理器。收尾统一走归属集合。
                    pending = workers
                    while pending:
                        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                        run.check()
                    if len(run.outputs) != len(prepared):
                        raise run.stop("failed", "incomplete_nodes")
                run.check()
                if run.turn and run.turn.parts:
                    run.emit("report_ready", status=run.turn.report.status)
                if run.turn and run.turn.report.status == "partial":
                    run.stop("partial", "evidence_gap")
                elif book.has_gap and not (run.turn and run.turn.builder.answered_with_gap):
                    if not book.has_evidence:
                        run.outputs.clear()
                    run.stop("partial" if book.has_evidence else "failed", "evidence_gap")
        except RunStopped:
            pass
        except TimeoutError:
            run.stop("timed_out", "deadline")
        except asyncio.CancelledError:
            run.stop("cancelled", "cancelled")
        except Exception:
            run.stop("failed", "runtime_error")
        finally:
            try:
                if run.is_cancelled:
                    await self.manager.cancel_tasks(owned & self.manager.running_tasks.keys())
                    await asyncio.gather(*workers, return_exceptions=True)
            finally:
                for task_id in owned:
                    self.manager.tasks.pop(task_id, None)
                if acquired:
                    self._gate.release(session)

    async def _workflow(self, run: RunContext, dispatch):
        from backend.modules.agent.workflow import WorkflowEngine

        turn = run.turn
        owner = asyncio.current_task()
        engine = WorkflowEngine(self.manager, run.spec.session_id, cancel_token=run)

        async def execute(node):
            key = node.node_id
            try:
                run.check()
                run.emit("node_dispatch", node_id=key, role=node.meta["role"])
                if key == "locate":
                    output = turn.route()
                    run.emit("node_completed", node_id=key)
                    return output
                turn.bind(node)
                worker = await dispatch(key)
                # 取消由外层 finally 精确回收本轮已派发的任务。
                await asyncio.shield(worker)
                run.check()
                if key not in run.outputs:
                    raise EvidenceUnavailable(turn.for_node(key).failure)
                return turn.route() if key == "records" else run.outputs[key]
            except EvidenceUnavailable:
                raise
            except RunStopped:
                # gather 默认等待整批完成。预算或权限中止必须立刻唤醒调度者。
                owner.cancel()
                raise asyncio.CancelledError from None
            except Exception:
                run.stop("failed", "workflow_error")
                owner.cancel()
                raise asyncio.CancelledError from None

        workflow = await engine.run_spec(
            turn.spec, max_parallel_nodes=run.spec.limits.max_parallel_nodes, execute_node=execute,
        )
        run.check()
        for node in workflow.order:
            result = workflow.nodes[node.node_id]
            run.emit("node_state", node_id=node.node_id, state=result.state.value,
                     required=node.meta["required"], blocked=result.error == "Blocked by upstream failure")
        text = turn.finalize(workflow)
        if not text:
            raise run.stop("failed", "evidence_gap")
        run.outputs["main"] = text

    async def cancel(self, run_id: str) -> bool:
        entry = self._active.get(run_id)
        if entry is None:
            return False
        run, task = entry
        requested = not run.is_cancelled and not task.done()
        if requested:
            run.stop("cancelled", "cancelled")
            task.cancel()
        await run.wait()
        return requested

    async def aclose(self):
        self._closed = True
        await asyncio.gather(*(self.cancel(key) for key in tuple(self._active)))
