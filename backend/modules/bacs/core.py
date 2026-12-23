"""公开 HTTP 测试适配器，只支持本进程的合成响应。"""

import re

import httpx

from backend.modules.tools.execution import ErrorCategory

from .queries import PartDetails, Query, ReadAccess
from .readers import BaCSReadPort, MAX_BYTES, ReadFailure


class CoreReader(BaCSReadPort):
    source = "mock:FM-001@1.1"

    def __init__(
        self, origin: str, access: ReadAccess, *, mode: str, transport: httpx.AsyncBaseTransport | None = None
    ):
        # S2 只对同机隔离 Core 开放。禁止路径、用户信息、重定向及环境代理。
        if mode != "integration":
            raise PermissionError("仅 integration 可读取 Core")
        match = re.fullmatch(r"https?://(?:127\.0\.0\.1|\[::1\]):([1-9][0-9]{0,4})", origin)
        if not match or int(match[1]) > 65535:
            raise ValueError("Core 必须为带端口的本机直连地址")
        if not isinstance(transport, httpx.MockTransport):
            raise PermissionError("公开版仅允许合成 HTTP 测试")
        super().__init__(access)
        self._origin = origin
        self._transport = transport

    async def _fetch(self, query: Query) -> bytes:
        params = query.model_dump(exclude_none=True)
        path = query.path
        if isinstance(query, PartDetails):
            path = path.format(identNo=params.pop("identNo"))
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(4, connect=2),
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as client:
                async with client.stream(
                    "GET", self._origin + "/sample-api" + path, params=params
                ) as response:
                    status = response.status_code
                    if status in (401, 403):
                        raise ReadFailure(ErrorCategory.PERMISSION, "Core 拒绝访问")
                    if status != 200:
                        raise ReadFailure(
                            ErrorCategory.DEPENDENCY,
                            f"Core HTTP {status}",
                            retryable=status in (408, 429, 502, 503, 504),
                        )
                    if (
                        response.headers.get("content-encoding", "identity").lower() != "identity"
                        or response.headers.get("content-type", "").split(";")[0].strip().lower()
                        != "application/json"
                        or int(response.headers.get("content-length", "0")) > MAX_BYTES
                    ):
                        raise ValueError("响应类型或长度异常")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_BYTES:
                            raise ValueError("响应超限")
                        body.extend(chunk)
                    return bytes(body)
        except httpx.TimeoutException as exc:
            raise TimeoutError from exc
        except httpx.HTTPError as exc:
            raise ReadFailure(
                ErrorCategory.DEPENDENCY, "Core 连接失败", retryable=isinstance(exc, httpx.NetworkError)
            ) from exc
