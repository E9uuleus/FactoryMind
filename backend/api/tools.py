"""未挂载的上游执行结果适配器。保留投影和拒绝间接执行的调用契约。"""

from typing import Optional

from fastapi import HTTPException, status
from loguru import logger
from pydantic import BaseModel, Field

from backend.modules.tools.registry import ToolRegistry
from backend.modules.tools.execution import ExecutionState, ToolExecutionInProgress, ToolExecutionRejected
from backend.modules.tools.file_audit_logger import file_audit_logger


class ExecuteToolRequest(BaseModel):
    """执行工具请求"""
    
    tool: str = Field(..., description="工具名称")
    arguments: dict = Field(default_factory=dict, description="工具参数")


class ExecuteToolResponse(BaseModel):
    """执行工具响应"""
    
    result: str = Field(..., description="执行结果")
    success: bool = Field(..., description="是否成功")
    error: Optional[str] = Field(None, description="错误信息")


INDIRECT_EXECUTOR_TOOLS = frozenset({
    "spawn",
    "workflow_run",
    "dynamic_workflow_run",
    "external_coding_agent",
})


def get_tool_registry() -> ToolRegistry:
    return ToolRegistry()



async def execute_tool(request: ExecuteToolRequest) -> ExecuteToolResponse:
    """执行工具。"""
    try:
        # 隐藏的工具列表（禁止前端直接调用）
        hidden_tools = {'read_file', 'write_file', 'edit_file', 'list_dir', 'exec', 'todo'}
        
        # 安全检查：禁止调用隐藏的工具
        if request.tool in hidden_tools:
            logger.warning(f"Blocked attempt to execute hidden tool: {request.tool}")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Tool '{request.tool}' is not available for direct execution"
            )

        # 间接执行器会绕过上面的隐藏名单拿到执行能力
        if request.tool in INDIRECT_EXECUTOR_TOOLS:
            logger.warning(f"Blocked attempt to execute indirect executor: {request.tool}")
            return ExecuteToolResponse(
                result="",
                success=False,
                error=(
                    f"Tool '{request.tool}' cannot be invoked directly; "
                    "use the chat interface so the run stays auditable."
                ),
            )
        
        tools = get_tool_registry()
        
        # Registry 返回权威结构化结果；此处只映射到现有 success/result/error 响应。
        outcome = await tools.execute_outcome(
            tool_name=request.tool,
            arguments=request.arguments,
        )
        if isinstance(outcome, (ToolExecutionInProgress, ToolExecutionRejected)):
            # 进行中是 operation 准入状态，不是成功或失败的物理尝试。
            return ExecuteToolResponse(
                result="",
                success=False,
                error=outcome.display_text,
            )
        # Direct API 只投影 Registry 终态；响应文案不参与状态判断。
        file_audit_logger.record_outcome(outcome, source="direct_api")
        if outcome.state is not ExecutionState.SUCCEEDED:
            error_text = outcome.display_text
            if outcome.state is ExecutionState.UNKNOWN_OUTCOME:
                error_text = "Tool outcome is unknown; side effects may have occurred. " + error_text
            return ExecuteToolResponse(
                result="",
                success=False,
                error=error_text,
            )
        return ExecuteToolResponse(
            result=outcome.display_text,
            success=True,
        )
        
    except HTTPException:
        # 重新抛出 HTTP 异常
        raise
    except ValueError as e:
        # 工具不存在或参数错误
        logger.warning(f"Tool execution failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    except Exception as e:
        # 执行错误
        logger.exception(f"Tool execution error: {e}")
        return ExecuteToolResponse(
            result="",
            success=False,
            error=str(e),
        )
