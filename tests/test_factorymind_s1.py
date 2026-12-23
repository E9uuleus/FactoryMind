"""S1 的可达入口、注册表和真实 ASGI 流回归。"""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.api.bacs_stream import CoreRequest
from backend.api.chat.loop_factory import session_tools
from backend.app import create_app
from backend.modules.bacs import production
from backend.modules.bacs.production import ProductionByDevice, SAMPLE_SCOPE
from backend.modules.tools.execution import ErrorCategory, ExecutionState, SideEffectState, ToolResult
from backend.modules.tools.setup import (
    FactoryToolRegistry, register_all_tools, sync_disabled_tools,
)


ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "contracts" / "s1"
CORE = "/sample/chat/stream"
DEMO = "/api/demo/chat/stream"
LOCAL = ("127.0.0.1", 54321)


TOKEN = "A" * 48
S4_CASES = json.loads((ROOT / "contracts/s4/expectations.json").read_text(encoding="utf-8"))["cases"]


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    monkeypatch.setenv("FACTORYMIND_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("FACTORYMIND_CORE_USERS", "101")
    monkeypatch.setenv("FACTORYMIND_MODEL_MODE", "replay")
    monkeypatch.delenv("FACTORYMIND_CORE_URL", raising=False)
    monkeypatch.delenv("FACTORYMIND_CORE_SCOPE", raising=False)


def contract(name):
    return json.loads((CONTRACTS / f"{name}.json").read_text(encoding="utf-8"))


def local_client(app, peer=LOCAL):
    return TestClient(app, base_url="http://127.0.0.1", client=peer, headers={"Authorization": f"Bearer {TOKEN}"})


def consume(lines):
    """按 Core 的行协议读取，同时强制检查终帧，以免把普通 EOF 当作成功。"""
    frames = []
    for line in lines:
        line = line.strip()
        if not line.startswith("data:") or not line[5:].strip():
            continue
        if frames and frames[-1]["type"] in {"done", "error"}:
            raise ValueError("终帧之后还有数据")
        event = json.loads(line[5:])
        assert set(event) == {"type", "data"} and isinstance(event["data"], str)
        assert event["type"] in {"delta", "done", "error"}
        frames.append(event)
    if not frames or frames[-1]["type"] == "delta":
        raise EOFError("提前断流")
    return frames


@pytest.mark.parametrize("mode,route,other", [("demo", DEMO, CORE), ("integration", CORE, DEMO)])
def test_exclusive_routes_and_lifecycle(monkeypatch, mode, route, other):
    monkeypatch.setenv("FACTORYMIND_MODE", mode)
    app = create_app()
    monkeypatch.setenv("FACTORYMIND_MODE", "integration" if mode == "demo" else "demo")
    workspace = {
        "/", "/assets/{name}", "/api/v1/sessions", "/api/v1/sessions/{sid}",
        "/api/v1/sessions/{sid}/messages", "/api/v1/runs", "/api/v1/runs/{rid}",
        "/api/v1/runs/{rid}/cancel", "/api/v1/runs/{rid}/report",
        "/api/v1/runs/{rid}/evidence/{eid}", "/ws/v1/runs/{rid}",
    } if mode == "demo" else set()
    assert {r.path for r in app.routes} == {"/healthz", "/readyz", route} | workspace
    assert local_client(app).get("/readyz").status_code == 503
    with local_client(app) as client:
        root = app.state.factory_tools
        assert set(root.list_tools()) == {
            "production_summary", "production_by_device", "production_trend",
            "production_records", "part_details", "alarm_summary",
        }
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/readyz").status_code == 200
        assert client.post(other, json=contract("u1")).status_code == 404
        for path in ("/api/tools/execute", "/api/chat/send", "/api/settings", "/api/admin/users",
                     "/api/mcp/start", "/api/cron/jobs", "/api/dynamic-workflow/runs", "/ws/chat"):
            assert client.post(path).status_code == 404
        root.get_definitions()
    assert not hasattr(app.state, "factory_tools")
    assert root.list_tools() == [] and root.get_definitions() == []
    assert not sync_disabled_tools(root, [])
    assert not session_tools(app.state, mode=mode).list_tools()


@pytest.mark.parametrize("bad_mode", ["", "all", "Demo", "demo,integration", "countbot"])
def test_invalid_configuration_fails_closed(bad_mode):
    with pytest.raises(ValueError):
        create_app(bad_mode)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["demo", "integration"])
async def test_retired_model_and_workspace_factories_stop_before_loading_provider(mode, tmp_path):
    from fastapi import HTTPException
    from backend.api.chat.loop_factory import build_workspace_agent_loop, get_agent_loop

    app = create_app(mode)
    with pytest.raises(HTTPException) as session_error:
        await get_agent_loop(SimpleNamespace(app=app), db=None)
    with pytest.raises(HTTPException) as workspace_error:
        build_workspace_agent_loop(app.state, tmp_path)
    assert session_error.value.status_code == workspace_error.value.status_code == 404
    assert not list(tmp_path.iterdir())


def test_demo_startup_has_no_desktop_or_external_dependencies(tmp_path):
    # 独立解释器，避免 pytest 收集旧模块后缓存的 import 掩盖生产启动行为。
    probe = """
import os, sys
from fastapi.testclient import TestClient
original = os._Environ.__getitem__
def guarded(env, key):
    if str(key).upper() in {'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'BACS_BASE_URL', 'CORE_URL',
                            'FACTORYMIND_CORE_URL', 'FACTORYMIND_SERVICE_TOKEN', 'FACTORYMIND_MODEL_KEY'}:
        raise AssertionError(key)
    return original(env, key)
os._Environ.__getitem__ = guarded
from sqlalchemy import event
from sqlalchemy.engine import Engine
@event.listens_for(Engine, "connect")
def memory_only(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA database_list")
    assert all(not path for _, _, path in cursor.fetchall())
    cursor.close()
from backend.app import app
assert app.state.mode == 'demo'
with TestClient(app) as client:
    response = client.post('/api/demo/chat/stream', json={'question':'昨天一班 DM 系列产量多少？'})
    assert response.status_code == 200 and '1500 件' in response.text
for module in ('backend.modules.config.loader',
               'backend.modules.channels', 'backend.modules.mcp', 'backend.modules.cron',
               'backend.modules.tools.shell', 'backend.modules.tools.filesystem',
               'backend.modules.tools.web', 'backend.modules.external_agents', 'backend.api.chat._countbot_loop', 'backend.api.chat._countbot_api'):
    assert module not in sys.modules, module
"""
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    env.pop("FACTORYMIND_MODE", None)
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", probe],
                   cwd=tmp_path, env=env, check=True, timeout=25)
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("peer,headers", [
    (("203.0.113.1", 9999), {}), (LOCAL, {"X-Forwarded-For": "127.0.0.1"}),
    (LOCAL, {"Forwarded": "for=127.0.0.1"}), (LOCAL, {"X-Real-IP": "127.0.0.1"}),
    (LOCAL, {"X-Forwarded-Host": "localhost"}), (LOCAL, {"Host": "other.invalid"}),
    (LOCAL, {"Origin": "https://example.invalid"}),
])
def test_core_requires_direct_local_caller(peer, headers):
    with local_client(create_app("integration"), peer) as client:
        assert client.post(CORE, json=contract("u1"), headers=headers).status_code == 403


@pytest.mark.parametrize("name", S4_CASES)
def test_core_contract(name, monkeypatch):
    expected = S4_CASES[name]
    calls = []
    original = ProductionByDevice.execute_outcome

    async def record(self, **kwargs):
        calls.append(kwargs)
        return await original(self, **kwargs)

    monkeypatch.setattr(ProductionByDevice, "execute_outcome", record)
    with local_client(create_app("integration")) as client:
        response = client.post(CORE, json=contract(name))
    assert response.status_code == expected["http"]
    assert calls == [
        {"date": day, "shiftId": shift, "locationPrefix": "DM-"}
        for day, shift in expected.get("by_device", [])
    ]
    if expected["http"] != 200:
        assert response.json() == {"detail": "请求格式无效"}
        return
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    assert response.content.endswith(b"\n\n")
    frames = consume(response.iter_lines())
    assert [frame["type"] for frame in frames] == expected["events"]
    if expected.get("contains"):
        text = "".join(frame["data"] for frame in frames if frame["type"] == "delta")
        assert all(fragment in text for fragment in expected["contains"])
        assert "\n## 引用索引" in text and b"\\n" in response.content
        assert frames[-1]["data"] == ""


def test_core_history_keeps_earlier_identical_question_and_uses_last_only():
    request = contract("u2")
    first = request["messages"][0].copy()
    request["messages"].append({"role": "assistant", "content": "请补充条件"})
    request["messages"].append(first)
    parsed = CoreRequest.model_validate(request)
    history, question = parsed.split_turn()
    assert [m.model_dump() for m in history] == request["messages"][:-1]
    assert question == first["content"] and len(parsed.messages) == 5
    with local_client(create_app("integration")) as client:
        frames = consume(client.post(CORE, json=request).iter_lines())
        assert [event["type"] for event in frames] == ["delta", "delta", "delta", "done"]


def test_mock_consumer_separates_eof_error_and_success():
    delta = 'data: {"type":"delta","data":"一班\\n中文"}'
    done = 'data: {"type":"done","data":""}'
    error = 'data: {"type":"error","data":"上游失败"}'
    assert consume(["", ": keepalive", "data: ", delta, "", done])[0]["data"] == "一班\n中文"
    assert consume([error])[-1]["type"] == "error"
    with pytest.raises(EOFError):
        consume([delta, ""])
    for stream in ([done, done], [error, done], [done, delta]):
        with pytest.raises(ValueError):
            consume(stream)


@pytest.mark.parametrize("patch", [
    {"url": "https://example.invalid"}, {"tool": "exec"}, {"sessionId": 12},
    {"mode": "integration"}, {"provider": "other"}, {"shiftId": 2},
])
def test_demo_rejects_client_configuration(patch):
    with local_client(create_app("demo")) as client:
        response = client.post(DEMO, json={**contract("demo"), **patch})
        assert response.status_code == 422
        assert "example.invalid" not in response.text


@pytest.mark.asyncio
async def test_no_tool_expansion_through_other_paths_or_long_connections(tmp_path):
    from backend.modules.agent.subagent import SubagentManager

    root = FactoryToolRegistry(ProductionByDevice.from_fixture())
    state = SimpleNamespace(factory_tools=root, mode="demo")
    session = session_tools(state, mode="demo")
    assert not session_tools(state, mode="integration")
    manager = SubagentManager(None, tmp_path, "offline", factory_tools=session)
    child = manager._build_child_tool_registry()
    for registry in (root, session, child):
        assert registry.list_tools() == ["production_by_device"]
        assert [d["function"]["name"] for d in registry.get_definitions()] == registry.list_tools()
        registry.build_params = {"workspace": tmp_path, "disabled_tools": ["exec"]}
        sync_disabled_tools(registry, [])
        with pytest.raises(PermissionError):
            registry.register(ProductionByDevice.from_fixture())
        for bad_name in ("read_file", "write_file", "exec", "web_fetch", "spawn", "screenshot",
                         "external_coding_agent", "dynamic_workflow_run", "mcp_external"):
            outcome = await registry.execute_outcome(bad_name, {})
            assert outcome.state is ExecutionState.FAILED
            assert outcome.side_effect_state is SideEffectState.NOT_ATTEMPTED
            assert "read_file" not in outcome.display_text and "exec" not in outcome.display_text
    assert not register_all_tools(tmp_path, subagent_manager=manager, memory_store=object())
    assert not SubagentManager(None, tmp_path, "offline")._build_child_tool_registry()
    assert not session_tools(SimpleNamespace(), mode="demo")
    assert root is not session and session is not child
    with pytest.raises(TypeError):
        FactoryToolRegistry(SimpleNamespace(name="production_by_device"))
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [
    {"date": "2026-06-01"}, {"shiftId": 2}, {"shiftId": True},
    {"locationPrefix": "XX-"}, {"url": "https://example.invalid"}, {"locationId": "DM-02"},
])
async def test_query_scope_cannot_be_widened(override):
    registry = FactoryToolRegistry(ProductionByDevice.from_fixture())
    result = await registry.execute_outcome("production_by_device", {**SAMPLE_SCOPE.model_dump(), **override})
    assert result.state is ExecutionState.FAILED
    assert result.error_category in {ErrorCategory.PERMISSION, ErrorCategory.VALIDATION}
    assert result.output is None


@pytest.mark.parametrize("change", ["missing", "scope", "duplicate", "code", "total", "no_data"])
def test_invalid_fixture_blocks_startup(monkeypatch, tmp_path, change):
    source = json.loads(production._FIXTURE.read_text(encoding="utf-8"))
    data = source["data"]
    if change == "missing":
        data.pop("total")
    elif change == "scope":
        data["items"][0]["shiftId"] = 2
    elif change == "duplicate":
        data["items"][0]["locationId"] = data["items"][1]["locationId"]
    elif change == "code":
        source["code"] = 500
    elif change == "total":
        data["total"]["partCount"] = 1499
    else:
        data["hasData"] = False
    bad = tmp_path / "invalid.json"
    bad.write_text(json.dumps(source), encoding="utf-8")
    monkeypatch.setattr(production, "_FIXTURE", bad)
    with pytest.raises(ValidationError):
        with local_client(create_app("demo")):
            pytest.fail("数据未核对就进入可用状态")


def test_valid_zero_is_not_missing_and_response_uses_tool_value(monkeypatch, tmp_path):
    source = json.loads(production._FIXTURE.read_text(encoding="utf-8"))
    for row in [*source["data"]["items"], source["data"]["total"]]:
        row.update(partCount=0, okCount=0, nokCount=0, oeeRate=None, cycleTimeSeconds=None)
    fixture = tmp_path / "zero.json"
    fixture.write_text(json.dumps(source), encoding="utf-8")
    monkeypatch.setattr(production, "_FIXTURE", fixture)
    with local_client(create_app("demo")) as client:
        fixture.write_text("{}", encoding="utf-8")
        response = client.post(DEMO, json=contract("demo"))
        assert "产量 0 件" in response.text and "1500" not in response.text


@pytest.mark.parametrize("failure", ["business", "cancelled", "exception", "malformed", "wrong_scope"])
def test_failed_tool_only_sends_one_safe_error(monkeypatch, failure):
    original = ProductionByDevice.execute_outcome

    async def broken(self, **kwargs):
        if failure == "business":
            return ToolResult.failure(ErrorCategory.DEPENDENCY, "sensitive-error")
        if failure == "cancelled":
            return ToolResult.cancelled("sensitive-error")
        if failure == "exception":
            raise RuntimeError("sensitive-error")
        if failure == "malformed":
            return ToolResult.success("sensitive-error")
        evidence = json.loads((await original(self, **kwargs)).output)
        evidence["scope"]["locationPrefix"] = "XX-"
        return ToolResult.success(json.dumps(evidence))

    monkeypatch.setattr(ProductionByDevice, "execute_outcome", broken)
    with local_client(create_app("integration")) as client:
        response = client.post(CORE, json=contract("u1"))
        assert [e["type"] for e in consume(response.iter_lines())] == ["error"]
        if failure == "cancelled":
            assert "已取消" in response.text
        assert "sensitive-error" not in response.text and "1500" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", ["2.3", "2.4"])
@pytest.mark.parametrize("when", ["during_query", "after_delta"])
async def test_disconnect_cancels_in_flight_work_without_false_terminal(monkeypatch, spec, when):
    """直接发送 http.disconnect，避免 TestClient 把整段 SSE 缓冲到完成。"""
    app = create_app("integration")
    original = ProductionByDevice.execute_outcome
    disconnect = asyncio.Event()
    stopped = asyncio.Event()
    sent = []
    consumed = False

    async def query(self, **kwargs):
        if when == "during_query":
            disconnect.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        return await original(self, **kwargs)

    async def receive():
        nonlocal consumed
        if not consumed:
            consumed = True
            return {"type": "http.request", "body": json.dumps(contract("u1")).encode()}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message["body"]:
            sent.append(message["body"])
            if when == "after_delta":
                disconnect.set()
                await asyncio.Event().wait()

    monkeypatch.setattr(ProductionByDevice, "execute_outcome", query)
    scope = {
        "type": "http", "method": "POST", "path": CORE, "raw_path": CORE.encode(),
        "http_version": "1.1", "asgi": {"version": "3.0", "spec_version": spec},
        "client": LOCAL, "server": ("127.0.0.1", 8000), "scheme": "http", "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8000"), (b"content-type", b"application/json"),
                    (b"authorization", f"Bearer {TOKEN}".encode())],
    }
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(app(scope, receive, send), timeout=3)
    assert disconnect.is_set()
    if when == "during_query":
        assert stopped.is_set() and not sent
    else:
        assert len(sent) == 1 and b'"delta"' in sent[0]
    assert not any(b'"done"' in frame or b'"error"' in frame for frame in sent)
