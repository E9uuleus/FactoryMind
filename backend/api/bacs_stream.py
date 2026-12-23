"""两个 HTTP 入口使用相同的服务端实验组，只有校验后的报告可以进入 SSE。"""

import asyncio
import hashlib
import json
import re
import secrets
from contextlib import AsyncExitStack
from typing import Annotated, Literal

import anyio
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.modules.auth.middleware import is_direct_local_client, is_local_hostname
from backend.modules.manufacturing.chat import ChatRuntime, Delivery
from backend.modules.manufacturing.dialogue import Clarify


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Message(_StrictBody):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=32768)


class CoreRequest(_StrictBody):
    userId: Annotated[int, Field(gt=0, le=2**63 - 1)]
    sessionId: Annotated[int, Field(gt=0, le=2**63 - 1)]
    messages: list[Message] = Field(min_length=1, max_length=65)

    @model_validator(mode="after")
    def user_last(self):
        if self.messages[-1].role != "user":
            raise ValueError("最后一条消息必须是本次提问")
        return self

    def split_turn(self) -> tuple[list[Message], str]:
        # Core 已写入本轮问题。按位置拆分，不能按文本去掉真正重复的历史提问。
        return self.messages[:-1], self.messages[-1].content


class DemoRequest(_StrictBody):
    question: str = Field(min_length=1, max_length=512)
    newSession: bool = False


def _frame(kind: Literal["delta", "error", "done"], data: str) -> str:
    payload = {"type": kind, "data": data}
    return f"data: {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}\n\n"


async def _events(
    runtime: ChatRuntime, delivery: Delivery, *, actor: str, session_id: str,
    question: str, history: list[dict] | None = None,
):
    async with AsyncExitStack() as stack:
        owner = session_id
        try:
            if actor == "demo":
                session_id, history = await stack.enter_async_context(runtime.demo.turn(owner))
            run = await runtime.execute(actor, session_id, history or [], question, delivery)
        except Clarify as exc:
            delivery.state = "clarification"
            yield "error", str(exc)
            return
        except PermissionError:
            delivery.state = "denied"
            yield "error", "当前问题超出授权范围。"
            return
        except asyncio.CancelledError:
            raise
        except Exception:
            delivery.state = "failed"
            yield "error", "查询异常，请稍后重试。"
            return

        if run.state not in {"completed", "partial"} or not run.turn.parts:
            reason = {
                "cancelled": "查询已取消。",
                "timed_out": "查询超时，请重试。",
                "interrupted": "响应中断，未生成完整报告。",
                "budget_exhausted": "本次查询已达到运行限额。",
            }.get(run.state, "未能核验查询结果，请检查条件后重试。")
            yield "error", reason
            return

        for part in run.turn.parts:
            yield "delta", part
        yield "done", ""
        if actor == "demo" and delivery.terminal == "done":
            with anyio.CancelScope(shield=True):
                await runtime.demo.save(owner, session_id, question, run.outputs["main"])


class _EventStream(StreamingResponse):
    """所有 ASGI 版本都监听断连。终帧只有在实际 send 返回后才算发送成功。"""

    def __init__(self, runtime: ChatRuntime, **turn):
        self.delivery = Delivery()
        runtime.deliveries.append(self.delivery)
        super().__init__(
            _events(runtime, self.delivery, **turn), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope, receive, send):
        async with anyio.create_task_group() as group:
            async def stop_on_disconnect():
                await self.listen_for_disconnect(receive)
                group.cancel_scope.cancel()

            group.start_soon(stop_on_disconnect)
            try:
                await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
                async for kind, payload in self.body_iterator:
                    await send({
                        "type": "http.response.body", "body": _frame(kind, payload).encode(),
                        "more_body": kind == "delta",
                    })
                    if kind == "delta":
                        self.delivery.deltas += 1
                    else:
                        self.delivery.terminal = kind
            except OSError:
                return
            finally:
                self.delivery.interrupted = self.delivery.terminal is None
                with anyio.CancelScope(shield=True):
                    await self.body_iterator.aclose()
                group.cancel_scope.cancel()


async def demo_stream(request: Request, body: DemoRequest):
    cookie = request.cookies.get("fm_visitor", "")
    if body.newSession or not re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie):
        cookie = secrets.token_urlsafe(32)
    response = _EventStream(
        request.app.state.chat, actor="demo", session_id=hashlib.sha256(cookie.encode()).hexdigest(),
        question=body.question,
    )
    response.set_cookie("fm_visitor", cookie, httponly=True, samesite="strict", secure=request.url.scheme == "https")
    return response


async def core_stream(request: Request, body: CoreRequest):
    runtime = request.app.state.chat
    if (
        not request.client
        or not is_direct_local_client(request.client.host, request.headers.keys())
        or not is_local_hostname(request.url.hostname)
        or "origin" in request.headers
        or any(h.startswith("x-forwarded-") for h in request.headers)
        or not runtime.authorized(request.headers.getlist("authorization"))
        or str(body.userId) not in runtime.services
    ):
        raise HTTPException(403, "仅允许受信的本机 Core 调用")
    history, question = body.split_turn()
    return _EventStream(
        runtime, actor=str(body.userId), session_id=str(body.sessionId), question=question,
        history=[m.model_dump() for m in history],
    )
