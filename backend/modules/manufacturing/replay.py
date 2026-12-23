"""python -m backend.modules.manufacturing.replay 运行无密钥、无网络的 FM-001 回放。"""

import asyncio
import json
from pathlib import Path

from backend.modules.agent.loop import AgentLoop
from backend.modules.bacs.production import SAMPLE_SCOPE, fixture_reader
from backend.modules.providers.base import StreamChunk, ToolCall
from backend.modules.tools.setup import FactoryToolRegistry

from .evidence import ToolData
from .service import RunService


class ReplayProvider:
    """只按固定脚本请求合成设备数据。数值来自本次 ToolData。"""

    provider_id = "replay"
    default_model = "FM-001"

    async def chat_stream(self, messages, tools, **kwargs):
        if messages[-1]["role"] == "user":
            yield StreamChunk(tool_call=ToolCall("by-device", SAMPLE_SCOPE.tool, SAMPLE_SCOPE.model_dump()))
            yield StreamChunk(finish_reason="tool_calls")
            return
        result = ToolData.model_validate_json(messages[-1]["content"])
        count = next(e for e in result.evidence if e.source_path == "data.total.partCount")
        yield StreamChunk(content=f"{SAMPLE_SCOPE.date} 工作日，班次 {SAMPLE_SCOPE.shiftId}，")
        yield StreamChunk(content=f"{SAMPLE_SCOPE.locationPrefix} 设备合计 {count.value} 件。")
        yield StreamChunk(finish_reason="stop")


async def main():
    registry = FactoryToolRegistry.for_reader(fixture_reader())
    service = RunService(registry)
    try:
        run = service.submit(
            AgentLoop(ReplayProvider(), Path.cwd(), registry, max_iterations=1),
            session_id="replay", message="汇总示例设备产量",
            allowed_tools=frozenset({SAMPLE_SCOPE.tool}),
        )
        await run.wait()
        print(json.dumps(dict(
            state=run.state, reason=run.reason, answer=run.outputs.get("main"),
            model_requests=run.model_requests, logical_calls=run.logical_calls,
            tool_attempts=run.tool_attempts, events=run.events,
        ), ensure_ascii=False, indent=2))
        if run.state != "completed":
            raise SystemExit(1)
    finally:
        await service.aclose()


if __name__ == "__main__":
    asyncio.run(main())
