"""工业工作流只从服务端 Plan 生成，模型和 HTTP 均不能提交图或提示。"""

from dataclasses import dataclass
from types import MappingProxyType

from backend.modules.agent.workflow_spec import ChildOutcomeError, WorkflowNode, WorkflowSpec
from backend.modules.bacs.queries import Alarms, ByDevice, PartDetails, Records, Summary, Trend

from .dialogue import Plan
from .report import supports_trend


VERSION = "BC.1"
ROLES = MappingProxyType({
    "production": frozenset({Summary.tool, ByDevice.tool, Trend.tool}),
    "alarm": frozenset({Alarms.tool}),
    "trace": frozenset({Records.tool, PartDetails.tool}),
    "locate": frozenset(),  # 确定性对账，不调用模型或外部工具。
})
PROMPTS = MappingProxyType({
    "production": "你是生产分析员。只核对指定工作日、班次和设备范围。",
    "alarm": "你是告警分析员。只查定位后的同机同班排行，不能据此推断因果。",
    "trace": "你是追溯分析员。按结果自然日查过站，仅查询本轮授权的单件。",
})


@dataclass(frozen=True)
class Step:
    node_id: str
    role: str
    tool: str | None
    needs: tuple[str, ...] = ()
    required: bool = True


def template(plan: Plan) -> tuple[Step, ...]:
    current = plan.current
    if plan.intent == "U3" and isinstance(current, Records) and not plan.previous:
        if plan.action in {"count", "count_nok"}:
            return (Step("records", "trace", Records.tool),)
        return (
            Step("records", "trace", Records.tool),
            Step("details", "trace", PartDetails.tool, ("records",), required=False),
        )
    if plan.intent == "U2" and not plan.previous:
        if isinstance(current, Alarms):
            return (Step("alarm", "alarm", Alarms.tool),)
        if isinstance(current, Trend) and current.locationId:
            return (Step("trend", "production", Trend.tool),)
        if plan.action == "with_alarm" and isinstance(current, Summary) and current.locationId:
            return (Step("current", "production", Summary.tool), Step("alarm", "alarm", Alarms.tool, required=False))
    if not isinstance(current, (ByDevice, Summary)) or isinstance(current, Summary) and not current.locationId:
        raise ValueError("生产任务需要设备范围")
    first = Step("current", "production", current.tool)
    if plan.intent == "U1" and not plan.previous:
        return (first,)
    if plan.intent != "U2" or not plan.previous or plan.previous >= current.date:
        raise ValueError("需要可比较的两个工作日")
    if plan.action == "metrics":
        return (first, Step("previous", "production", current.tool))
    steps = [
        first,
        Step("previous", "production", current.tool),
        Step("locate", "locate", None, ("current", "previous")),
    ]
    if isinstance(current, ByDevice):
        steps.append(Step("summary", "production", Summary.tool, ("locate",), required=False))
        if supports_trend(plan.previous, current.date):
            steps.append(Step("trend", "production", Trend.tool, ("locate",), required=False))
    steps.append(Step("alarm", "alarm", Alarms.tool, ("locate",), required=False))
    return tuple(steps)


def _prompt(ctx):
    return ctx.node.system_prompt or ""


def compile_template(plan: Plan, steps: tuple[Step, ...] | None = None) -> WorkflowSpec:
    """先于上游的重复 ID 折叠校验，再复用其未知依赖与环检测。"""
    expected = template(plan)
    steps = expected if steps is None else steps
    if not steps or len({s.node_id for s in steps}) != len(steps):
        raise ValueError("工业模板需要唯一节点 ID")
    nodes = []
    for step in steps:
        tools = (step.tool,) if step.tool is not None else ()
        if (step.role not in ROLES or not set(tools) <= ROLES[step.role] & plan.allowed_tools
                or (step.tool is None) != (step.role == "locate")):
            raise PermissionError("节点工具超出角色或本轮任务范围")
        # 条件只读取核算器产生的固定布尔标记，不匹配模型文本。
        condition = None
        if not step.required and step.needs:
            condition = {"type": "output_contains", "node": step.needs[0], "text": '"has_followup":true'}
        nodes.append(WorkflowNode(
            node_id=step.node_id, label=step.node_id, needs=step.needs, condition=condition,
            prompt=_prompt, system_prompt=PROMPTS.get(step.role),
            meta={"role": step.role, "tools": tools, "required": step.required},
        ))
    spec = WorkflowSpec(goal=plan.intent, nodes=nodes, render=lambda run: "", preset="manufacturing")
    try:
        spec.validate()
    except ChildOutcomeError as exc:
        raise ValueError("工业模板包含无效 ID、未知依赖或环") from exc
    if steps != expected:
        raise ValueError("只允许服务端固定的节点、依赖和角色")
    return spec
