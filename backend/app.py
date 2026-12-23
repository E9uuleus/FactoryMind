"""FactoryMind FastAPI 入口。进程只挂载所选模式的路由。"""

import os
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from backend.api.bacs_stream import core_stream, demo_stream
from backend.modules.manufacturing.chat import ChatRuntime
from backend.version import APP_VERSION


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with AsyncExitStack() as stack:
        chat = await stack.enter_async_context(ChatRuntime().open(app.state.mode))
        if app.state.mode == "demo":
            from backend.modules.manufacturing.workspace import Workspace
            app.state.workspace = await stack.enter_async_context(Workspace(chat).open())
        app.state.chat = chat
        # 兼容内部探针。HTTP 请求按受信调用者选择自己的服务。
        app.state.run_service = next(iter(chat.services.values()))
        app.state.factory_tools = app.state.run_service.registry
        try:
            yield
        finally:
            del app.state.run_service
            del app.state.factory_tools
            del app.state.chat
            if app.state.mode == "demo":
                del app.state.workspace


def create_app(mode: str | None = None) -> FastAPI:
    mode = os.getenv("FACTORYMIND_MODE", "demo") if mode is None else mode
    if mode not in {"demo", "integration"}:
        raise ValueError("FACTORYMIND_MODE 必须是 demo 或 integration")

    app = FastAPI(
        title="FactoryMind",
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )
    app.state.mode = mode

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # 默认 422 会回显原始输入，不能把聊天记录或误传的凭据写回错误正文。
        return JSONResponse({"detail": "请求格式无效"}, status_code=422)

    @app.get("/healthz")
    async def health_check():
        return {"status": "ok"}

    @app.get("/readyz")
    async def ready_check():
        chat = getattr(app.state, "chat", None)
        if chat is None or not all(service.registry.list_tools() for service in chat.services.values()):
            return JSONResponse({"status": "unavailable"}, status_code=503)
        if mode == "demo":
            try:
                await app.state.workspace.journal.ready()
            except Exception:
                return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ready"}

    if mode == "demo":
        from backend.api.workbench import register
        register(app)
        app.post("/api/demo/chat/stream")(demo_stream)
    else:
        app.post("/sample/chat/stream")(core_stream)
    return app


app = create_app()


def get_tool_registry():
    """保留上游的只读访问点，服务未启动或已关闭时返回 None。"""
    return getattr(app.state, "factory_tools", None)


def get_shared_provider():
    """返回全局共享 LLM provider，供 Wiki 的 ask/compile 调用；启动前返回 None。"""
    try:
        return app.state.shared.get("provider")
    except AttributeError:
        return None


def _build_dynamic_driver_factory(dynamic_factory, shared):
    """保留上游身份校验供工作流回归，S1 未挂载动态工作流。"""

    async def dynamic_driver_factory(**kwargs):
        # 普通用户必须使用自己的 runtime，不能回落到管理员共享 Provider。
        actual_user = kwargs.get("user")
        if actual_user is None:
            from backend.modules.multiuser.identity import anonymous_admin
            actual_user = anonymous_admin()
        actual_runtime = kwargs.get("runtime")
        if actual_runtime is None:
            if not actual_user.is_admin:
                raise PermissionError(
                    "Regular user Dynamic Workflow requires the user's runtime."
                )
            actual_runtime = shared
        return await dynamic_factory.build_dynamic_driver(
            run_id=kwargs["run_id"],
            program=kwargs["program"],
            journal=kwargs.get("journal"),
            lineage=kwargs.get("lineage", ()),
            user=actual_user,
            runtime=actual_runtime,
        )

    return dynamic_driver_factory
