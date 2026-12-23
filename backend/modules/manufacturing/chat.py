"""服务端固定实验组。回放固定使用 FM-001 的工作日历，Core 访问范围由服务端提供。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime

from backend.modules.bacs.core import CoreReader
from backend.modules.bacs.production import fixture_reader
from backend.modules.bacs.queries import ReadAccess
from backend.modules.tools.setup import FactoryToolRegistry

from .dialogue import prepare_turn
from .service import RunService
from .single_agent import BENCHMARK_MODEL, Analyst, ModelBudget, ScriptedAnalyst


@dataclass
class Delivery:
    run_id: str | None = None
    state: str = "queued"
    model_requests: int = 0
    tool_attempts: int = 0
    terminal: str | None = None
    deltas: int = 0
    interrupted: bool = False


async def _analyst(stack: AsyncExitStack) -> Analyst:
    mode = os.getenv("FACTORYMIND_MODEL_MODE", "replay")
    variant = os.getenv("FACTORYMIND_VARIANT")
    if mode == "replay":
        return Analyst(ScriptedAnalyst(), variant=variant or "A")
    if mode != "live":
        raise ValueError("模型模式必须为 replay 或 live")
    # 仅在显式启用的本机兼容服务上做实验，不读取个人或云服务的密钥。
    origin = os.getenv("FACTORYMIND_MODEL_BASE", "")
    model = os.getenv("FACTORYMIND_MODEL_NAME", "").strip()
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1", origin)
    if not model or not match or int(match[1]) > 65535:
        raise ValueError("live 需要本机模型名和 http://127.0.0.1:端口/v1")
    import httpx
    from .live import LocalAnalystProvider

    client = await stack.enter_async_context(
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=30)
    )

    return Analyst(LocalAnalystProvider(
        api_key=os.getenv("FACTORYMIND_MODEL_KEY") or "local",
        api_base=origin, default_model=model, provider_id="factorymind-local",
        max_retries=1, timeout=30, http_client=client, explicit_temperature=True,
    ), mode="live", budget=ModelBudget(), variant=variant or ("auto" if model == BENCHMARK_MODEL else "A"))


def _integration():
    token = os.getenv("FACTORYMIND_SERVICE_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", token):
        raise ValueError("integration 需要服务端提供至少 32 位的 FACTORYMIND_SERVICE_TOKEN")
    origin = os.getenv("FACTORYMIND_CORE_URL", "")
    scope = os.getenv("FACTORYMIND_CORE_SCOPE", "")
    if origin:
        # 身份和范围显式绑定，绝不把演示端的全设备权限带到隔离 Core。
        try:
            users = json.loads(scope)
            if not isinstance(users, dict) or not users:
                raise ValueError
            grants = {uid: ReadAccess.model_validate_json(json.dumps(access)) for uid, access in users.items()}
        except (ValueError, TypeError):
            raise ValueError("隔离 Core 需要按用户配置 FACTORYMIND_CORE_SCOPE") from None
    else:
        if scope:
            raise ValueError("配置 Core 授权时必须指定隔离 Core 地址")
        grants = {uid.strip(): None for uid in os.getenv("FACTORYMIND_CORE_USERS", "").split(",")}
    if any(not re.fullmatch(r"[1-9]\d{0,18}", uid) or int(uid) >= 2**63 for uid in grants):
        raise ValueError("integration 需要配置非空的用户授权名单")
    return token, origin, grants


class ChatRuntime:
    """每次应用启动固定模型与读端口。按用户划分 Core 授权，只有 Demo 持有聊天库。"""

    def __init__(self):
        self.services: dict[str, RunService] = {}
        self.deliveries: deque[Delivery] = deque(maxlen=128)
        self.demo = None
        self._token = ""

    @asynccontextmanager
    async def open(self, mode: str):
        async with AsyncExitStack() as stack:
            fixture = fixture_reader()
            self.today = datetime.fromisoformat(fixture.clock).date()
            self.calendar = dict(fixture.calendar)
            self.analyst = await _analyst(stack)
            if mode == "integration":
                self._token, origin, grants = _integration()
                readers = {
                    uid: CoreReader(origin, access, mode=mode) if origin else fixture
                    for uid, access in grants.items()
                }
            else:
                from .demo_sessions import DemoSessions

                self.demo = await stack.enter_async_context(DemoSessions().open())
                readers = {"demo": fixture}
            for uid, reader in readers.items():
                registry = FactoryToolRegistry.for_reader(reader)
                stack.callback(registry.clear)
                service = RunService(registry)
                stack.push_async_callback(service.aclose)
                self.services[uid] = service
            try:
                yield self
            finally:
                self._token = ""

    def authorized(self, credentials: list[str]) -> bool:
        return bool(self._token and len(credentials) == 1 and credentials[0].isascii()
                    and hmac.compare_digest(credentials[0], "Bearer " + self._token))

    async def execute(self, actor: str, session_id: str, history: list[dict], question: str, delivery: Delivery):
        import anyio

        service = self.services[actor]
        key = hashlib.sha256(f"{actor}:{session_id}".encode()).hexdigest()
        plan, context = prepare_turn(history, question, today=self.today, calendar=self.calendar)
        run = self.analyst.submit(service, key, question, plan, context)
        delivery.run_id = run.run_id
        try:
            await run.wait()
        finally:
            # SSE 断开时仍需等待本次请求的任务树退出，不能取消其他用户的任务。
            with anyio.CancelScope(shield=True):
                await service.cancel(run.run_id)
            delivery.state = run.state
            delivery.model_requests = run.model_requests
            delivery.tool_attempts = run.tool_attempts
        return run
