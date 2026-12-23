"""仅挂载到 demo。客户端不能提供归属、来源、工作流、工具名或模型参数。"""

import hashlib
import re
import secrets
from pathlib import Path

import anyio
from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, model_validator
from starlette.requests import HTTPConnection

from backend.api.bacs_stream import _StrictBody
from backend.modules.manufacturing.journal import Conflict, Missing, RETENTION_DAYS
from backend.modules.manufacturing.workspace import Workspace


BUILD = Path(__file__).resolve().parents[2] / "frontend" / "build"
COOKIE = "fm_workspace"
API = "/api/v1"


class CreateSession(_StrictBody):
    pass


class StartRun(_StrictBody):
    session_id: str = Field(min_length=1, max_length=64)
    client_request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,96}$")
    question: str | None = Field(default=None, min_length=1, max_length=512)
    sample_id: str | None = Field(default=None, min_length=1, max_length=48)
    retry_of: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def one_question(self):
        if bool(self.question) == bool(self.sample_id):
            raise ValueError("需要问题或样例之一")
        if self.question and re.search(r"https?://|Bearer\s|(?:api[_-]?key|password|token)\s*[:=]", self.question, re.I):
            raise ValueError("不接收外部地址或凭据")
        return self


def _same_origin(connection: HTTPConnection):
    origin = connection.headers.getlist("origin")
    scheme = "https" if connection.url.scheme in {"https", "wss"} else "http"
    return not origin or origin == [f"{scheme}://{connection.headers.get('host')}"]


def _visitor(connection: HTTPConnection, response: Response | None = None):
    if not _same_origin(connection):
        raise HTTPException(403, "仅允许同源访问")
    if response is not None:
        response.headers["Cache-Control"] = "private, no-store"
    cookie = connection.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie):
        if response is None:
            raise Missing
        cookie = secrets.token_urlsafe(32)
    if response is not None:
        response.set_cookie(COOKIE, cookie, max_age=RETENTION_DAYS * 86400, httponly=True,
                            samesite="strict", secure=connection.url.scheme == "https")
    return hashlib.sha256(cookie.encode()).hexdigest()


def _workspace(connection: HTTPConnection) -> Workspace:
    return connection.app.state.workspace


async def _stream(socket, owner, rid, seq):
    service = _workspace(socket)
    while True:
        job = service.jobs.get(rid)
        # 先取通知句柄，再读已提交事件，避免在两者之间丢掉唤醒。
        signal = job.changed if job else None
        # 断开订阅可以取消等待和发送，但不能中断共享 SQLite 连接的事务清理。
        with anyio.CancelScope(shield=True):
            batch, done = await service.journal.after(owner, rid, seq)
        if batch is None:
            await socket.send_json({"type": "resync", "run_id": rid})
            return
        for event in batch:
            await socket.send_json({"type": "run", **event})
            seq = event["seq"]
        if done or not signal:
            return
        await signal.wait()


async def run_socket(socket: WebSocket, rid: str, after_seq: int = Query(0, ge=0, le=2**53 - 1)):
    try:
        owner = _visitor(socket)
        await _workspace(socket).journal.snapshot(owner, rid)
    except (Missing, HTTPException):
        await socket.close(code=1008)
        return
    await socket.accept()

    async def watch_close():
        try:
            while (await socket.receive())["type"] != "websocket.disconnect":
                continue
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            subscription.cancel_scope.cancel()

    async with anyio.create_task_group() as subscription:
        subscription.start_soon(watch_close)
        try:
            await _stream(socket, owner, rid, after_seq)
            await socket.close()
        except (Missing, WebSocketDisconnect, OSError):
            pass
        finally:
            subscription.cancel_scope.cancel()


def _index():
    index = BUILD / "index.html"
    if not index.is_file() or 'name="application-name" content="FactoryMind"' not in index.read_text(encoding="utf-8"):
        raise HTTPException(404, "请先在 frontend 构建 FactoryMind")
    return index


def register(app: FastAPI):
    @app.exception_handler(Missing)
    async def missing(request, exc):
        return JSONResponse({"detail": "记录不存在或已过期"}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.get("/")
    async def home():
        return FileResponse(_index(), headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                       "img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        })

    @app.get("/assets/{name}")
    async def asset(name: str):
        _index()
        path = BUILD / "assets" / name
        if not re.fullmatch(r"[\w.-]+\.(js|css|svg|woff2)", name) or not path.is_file() or path.is_symlink():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get(API + "/sessions")
    async def sessions(request: Request, response: Response):
        service = _workspace(request)
        items = await service.journal.sessions(_visitor(request, response))
        return {"sessions": items, **service.info()}

    @app.post(API + "/sessions", status_code=201)
    async def create(request: Request, response: Response, body: CreateSession | None = None):
        service = _workspace(request)
        session = await service.journal.create(_visitor(request, response))
        return {"session": session, **service.info()}

    @app.get(API + "/sessions/{sid}/messages")
    async def messages(request: Request, response: Response, sid: str):
        response.headers["Cache-Control"] = "private, no-store"
        return await _workspace(request).journal.history(_visitor(request), sid)

    @app.delete(API + "/sessions/{sid}", status_code=204)
    async def delete_session(request: Request, sid: str):
        await _workspace(request).journal.remove(_visitor(request), sid)
        return Response(status_code=204)

    @app.post(API + "/runs", status_code=202)
    async def run(request: Request, body: StartRun):
        return await _workspace(request).start(_visitor(request), body)

    @app.get(API + "/runs/{rid}")
    async def snapshot(request: Request, response: Response, rid: str):
        response.headers["Cache-Control"] = "private, no-store"
        return await _workspace(request).journal.snapshot(_visitor(request), rid)

    @app.post(API + "/runs/{rid}/cancel")
    async def cancel(request: Request, rid: str):
        return await _workspace(request).cancel(_visitor(request), rid)

    @app.get(API + "/runs/{rid}/report")
    async def report(request: Request, response: Response, rid: str):
        response.headers["Cache-Control"] = "private, no-store"
        return await _workspace(request).journal.result(_visitor(request), rid)

    @app.get(API + "/runs/{rid}/evidence/{eid}")
    async def fact(request: Request, response: Response, rid: str, eid: str):
        response.headers["Cache-Control"] = "private, no-store"
        return await _workspace(request).journal.result(_visitor(request), rid, eid)

    app.websocket("/ws/v1/runs/{rid}")(run_socket)
