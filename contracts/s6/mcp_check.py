"""FM-604 只在内存中验证 MCP 与原生契约。没有可配置目标、额外监听端口或生产注册。"""

import asyncio
import json

from mcp import types
from mcp.server.lowlevel import Server
from mcp.shared.memory import create_connected_server_and_client_session

from backend.modules.bacs.fixtures import FixtureReader
from backend.modules.manufacturing.evidence import ToolData
from backend.modules.tools.execution import ExecutionState
from backend.modules.tools.setup import FactoryToolRegistry
from contracts.s2.verify import CASES


async def invoke(registry, name, arguments):
    tools = registry.for_request()
    if not tools.permits(name, arguments, tools.access):
        raise PermissionError
    outcome = await tools.execute_outcome(name, arguments)
    if outcome.state is not ExecutionState.SUCCEEDED:
        raise ValueError
    return ToolData.model_validate_json(outcome.output)


def fixture_server():
    registry = FactoryToolRegistry.for_reader(FixtureReader())
    server = Server("factorymind-fixture", version="1.1")

    @server.list_tools()
    async def list_tools():
        return [types.Tool(name=name, description=registry.get_tool(name).description,
                           inputSchema=registry.get_tool(name).parameters,
                           annotations=types.ToolAnnotations(readOnlyHint=True, openWorldHint=False))
                for name in sorted(registry.list_tools())]

    @server.call_tool()
    async def call_tool(name, arguments):
        try:
            data = await invoke(registry, name, arguments)
        except (ValueError, PermissionError):
            return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text="查询未获准")])
        return types.CallToolResult(content=[types.TextContent(type="text", text=data.model_dump_json())])

    return server


def comparable(result):
    # 先按各自的 run_id 校验证据，再排除不同运行的时间和标识。
    return result.model_dump(mode="json", exclude={"run_id": True, "evidence": {
        "__all__": {"run_id", "fetched_at"},
    }})


async def verify():
    native = FactoryToolRegistry.for_reader(FixtureReader())
    async with create_connected_server_and_client_session(fixture_server()) as session:
        offered = {t.name: t for t in (await session.list_tools()).tools}
        assert set(offered) == set(native.list_tools()) == {case["tool"] for case in CASES}
        for name, tool in offered.items():
            assert tool.inputSchema == native.get_tool(name).parameters and tool.annotations.readOnlyHint
        for case in CASES:
            name, args = case["tool"], case["params"]
            expected = await invoke(native, name, args)
            reply = await session.call_tool(name, args)
            assert not reply.isError and len(reply.content) == 1
            actual = ToolData.model_validate_json(reply.content[0].text)
            assert comparable(actual) == comparable(expected), name
        invalid = [
            ("part_details", {"identNo": "DEMO-P08"}),
            ("production_by_device", {**CASES[1]["params"], "url": "external"}),
        ]
        for name, args in invalid:
            try:
                await invoke(native, name, args)
            except (ValueError, PermissionError):
                pass
            else:
                raise AssertionError("原生端未拒绝无效请求")
            assert (await session.call_tool(name, args)).isError
        return {"tools": sorted(offered), "matches": len(CASES), "rejected": len(invalid)}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(verify()), ensure_ascii=False))
