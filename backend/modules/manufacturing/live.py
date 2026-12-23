"""本机结构化模型。沿用 CountBot 的 OpenAI 流、请求守卫和 ToolCall。"""

from contextlib import aclosing
import json

from backend.modules.providers.base import StreamChunk, ToolCall
from backend.modules.providers.openai_provider import OpenAIProvider


def _schema(tools):
    if tools:
        (tool,) = tools
        fn = tool["function"]
        fields = {"name": {"type": "string", "enum": [fn["name"]]}, "arguments": fn["parameters"]}
    else:
        fields = {"status": {"type": "string", "enum": ["READY", "STOP"]}}
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "analyst_step", "strict": True,
            "schema": {
                "type": "object", "properties": fields, "additionalProperties": False, "required": list(fields),
            },
        },
    }


class LocalAnalystProvider(OpenAIProvider):
    async def chat_stream(self, messages, tools=None, **kwargs):
        # 只在收到完整 stop 后构造 ToolCall。截断、额外原生调用、格式错误一律不执行。
        if kwargs.get("stream_enabled", self.stream_enabled):
            kwargs["stream_options"] = {"include_usage": True}
        stream = super().chat_stream(messages, tools=None, response_format=_schema(tools), **kwargs)
        content = ""
        async with aclosing(stream):
            async for chunk in stream:
                if chunk.error and not content:
                    yield chunk
                    return
                if chunk.tool_call or chunk.error or chunk.native_events:
                    yield StreamChunk(finish_reason="incomplete")
                    return
                content += chunk.content or ""
                if len(content) > 8192:
                    yield StreamChunk(finish_reason="length")
                    return
                if not chunk.finish_reason:
                    continue
                if chunk.finish_reason != "stop":
                    yield StreamChunk(finish_reason="incomplete", usage=chunk.usage)
                    return
                try:
                    step = json.loads(content)
                except ValueError:
                    step = None
                if (tools and isinstance(step, dict) and set(step) == {"name", "arguments"}
                        and isinstance(step["arguments"], dict) and step["name"] == tools[0]["function"]["name"]):
                    number = 1 + sum(m["role"] == "tool" for m in messages)
                    yield StreamChunk(tool_call=ToolCall(f"query-{number}", step["name"], step["arguments"]))
                    yield StreamChunk(finish_reason="tool_calls", usage=chunk.usage)
                elif not tools and step == {"status": "READY"}:
                    yield StreamChunk(content="READY")
                    yield StreamChunk(finish_reason="stop", usage=chunk.usage)
                else:
                    yield StreamChunk(finish_reason="incomplete", usage=chunk.usage)
                return
        yield StreamChunk(finish_reason="incomplete")
