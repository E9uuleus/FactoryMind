"""本机免登录旁路的 Host / Origin 边界回归（issue #158）。"""

import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.modules.auth.middleware import (
    RemoteAuthMiddleware,
    is_local_hostname,
    is_local_websocket_origin,
)

LOOPBACK_PEER = ("127.0.0.1", 54321)
REMOTE_PEER = ("10.0.0.9", 54321)


async def _password_hash() -> str:
    # 已设密码，非本机请求一律要求认证
    return "$2b$12$placeholderhashplaceholderhash"


@pytest.fixture
def single_user_defaults(monkeypatch):
    """单用户默认值：多用户关闭 + 允许本机旁路。"""
    import backend.modules.multiuser.settings as settings

    snapshot = settings.MultiuserSettings(enabled=False, allow_local_admin_bypass=True)
    monkeypatch.setattr(settings, "_cache", snapshot, raising=False)
    return snapshot


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RemoteAuthMiddleware, get_password_hash_fn=_password_hash)

    @app.get("/api/probe")
    async def probe():
        return {"ok": True}

    return app


def _get(client: TestClient, host: str):
    return client.get("/api/probe", headers={"Host": host})


@pytest.mark.parametrize(
    "host",
    ["rebind.attacker.test:8000", "evil.example", "127.0.0.1.evil.test:8000"],
)
def test_loopback_peer_with_foreign_host_is_rejected(single_user_defaults, host):
    client = TestClient(_app(), client=LOOPBACK_PEER)
    assert _get(client, host).status_code == 401


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost:8000", "[::1]:8000"])
def test_loopback_host_still_bypasses_auth(single_user_defaults, host):
    client = TestClient(_app(), client=LOOPBACK_PEER)
    assert _get(client, host).status_code == 200


def test_forwarded_headers_disable_bypass(single_user_defaults):
    client = TestClient(_app(), client=LOOPBACK_PEER)
    response = client.get(
        "/api/probe",
        headers={"Host": "127.0.0.1:8000", "X-Forwarded-For": "203.0.113.9"},
    )
    assert response.status_code == 401


def test_remote_peer_is_rejected(single_user_defaults):
    client = TestClient(_app(), client=REMOTE_PEER)
    assert _get(client, "127.0.0.1:8000").status_code == 401


def test_multiuser_mode_disables_bypass(monkeypatch):
    import backend.modules.multiuser.settings as settings

    monkeypatch.setattr(
        settings,
        "_cache",
        settings.MultiuserSettings(enabled=True, allow_local_admin_bypass=True),
        raising=False,
    )
    client = TestClient(_app(), client=LOOPBACK_PEER)
    assert _get(client, "127.0.0.1:8000").status_code == 401


def test_setup_endpoint_rejects_foreign_host(single_user_defaults, monkeypatch):
    """首次初始化只认本机 Host。"""
    from backend.api.auth import router as auth_router
    import backend.modules.auth.router as auth_module

    async def _no_credentials():
        return "", ""

    monkeypatch.setattr(auth_module, "get_stored_credentials", _no_credentials)

    app = FastAPI()
    app.add_middleware(RemoteAuthMiddleware, get_password_hash_fn=_password_hash)
    app.include_router(auth_router)
    client = TestClient(app, client=LOOPBACK_PEER)

    response = client.post(
        "/api/auth/setup",
        headers={"Host": "rebind.attacker.test:8000"},
        json={"username": "attacker", "password": "Passw0rd!Passw0rd!"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "SETUP_LOCAL_ONLY"


@pytest.mark.parametrize(
    "hostname,expected",
    [
        ("127.0.0.1", True),
        ("localhost", True),
        ("::1", True),
        ("[::1]", True),
        ("evil.example", False),
        ("127.0.0.1.evil.test", False),
        ("", False),
        (None, False),
    ],
)
def test_is_local_hostname(hostname, expected):
    assert is_local_hostname(hostname) is expected


@pytest.mark.parametrize(
    "origin,expected",
    [
        ("http://127.0.0.1:8000", True),
        ("http://localhost:8000", True),
        ("http://[::1]:8000", True),
        (None, True),   # 非浏览器客户端（CLI / 桌面）没有 Origin
        ("", True),
        ("http://evil.example", False),
        ("http://127.0.0.1.evil.test", False),
        ("http://localhost@evil.example", False),
        ("null", False),
        ("file://", False),
    ],
)
def test_is_local_websocket_origin(origin, expected):
    assert is_local_websocket_origin(origin) is expected


@pytest.mark.parametrize("peer,headers", [
    (LOOPBACK_PEER, {"Host": "127.0.0.1:8000", "Origin": "http://evil.example"}),
    (LOOPBACK_PEER, {"Host": "evil.example:8000", "Origin": "http://127.0.0.1:8000"}),
    (LOOPBACK_PEER, {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}),
    (LOOPBACK_PEER, {"Host": "127.0.0.1:8000"}),
    (REMOTE_PEER, {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}),
    (LOOPBACK_PEER, {"Host": "127.0.0.1:8000", "Authorization": "Bearer test"}),
])
def test_factorymind_has_no_desktop_chat_socket(peer, headers, monkeypatch):
    """旧版有本机免登录例外。S1 所有客户端在握手前都必须被拒绝。"""
    from starlette.websockets import WebSocketDisconnect
    from backend.app import create_app

    monkeypatch.setenv("FACTORYMIND_SERVICE_TOKEN", "t" * 48)
    monkeypatch.setenv("FACTORYMIND_CORE_USERS", "101")
    monkeypatch.setenv("FACTORYMIND_MODEL_MODE", "replay")
    monkeypatch.delenv("FACTORYMIND_CORE_URL", raising=False)
    monkeypatch.delenv("FACTORYMIND_CORE_SCOPE", raising=False)
    for mode in ("demo", "integration"):
        with TestClient(create_app(mode), client=peer) as client:
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/ws/chat", headers=headers):
                    pytest.fail("旧版 WebSocket 不应完成握手")
