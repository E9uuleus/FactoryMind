"""多用户隔离测试：越权访问返回 403/404，密钥与凭证不外泄。"""

import uuid

import pytest
import pytest_asyncio


TEST_PASSWORD = "test-placeholder"
PREFIX = "__iso_test_"


@pytest_asyncio.fixture(scope="module", autouse=True)
async def _prepare_schema():
    # 测试应用不启动上游 lifespan，空库也应能独立运行这组权限用例。
    from backend.database import init_db

    await init_db()


@pytest_asyncio.fixture(autouse=True)
async def _ensure_auth_configured():
    """临时写入管理员密码哈希并开启多用户，测试后还原。"""
    from backend.modules.auth.router import get_stored_credentials, save_credentials
    from backend.modules.auth.utils import hash_password
    from backend.modules.multiuser import settings as mu_settings

    original_username, original_hash = await get_stored_credentials()
    if not original_hash:
        await save_credentials("__iso_admin__", hash_password(TEST_PASSWORD))
    original_enabled = (await mu_settings.load_settings(use_cache=False)).enabled
    await mu_settings.save_settings(enabled=True)
    try:
        yield
    finally:
        await mu_settings.save_settings(enabled=original_enabled)
        if not original_hash:
            await save_credentials(original_username, original_hash)


def _client():
    from fastapi.testclient import TestClient

    from countbot_routes import countbot_test_app
    app = countbot_test_app()

    return TestClient(app)


async def _create_user(role: str = "user", status: str = "active"):
    from backend.database import AsyncSessionLocal
    from backend.models.user import User
    from backend.modules.auth.utils import hash_password

    user_id = str(uuid.uuid4())
    username = f"{PREFIX}{user_id[:8]}"
    async with AsyncSessionLocal() as session:
        session.add(
            User(
                id=user_id,
                username=username,
                password_hash=hash_password(TEST_PASSWORD),
                role=role,
                status=status,
            )
        )
        await session.commit()
    return user_id, username


async def _token(user_id: str, username: str) -> str:
    from backend.modules.auth.utils import create_session

    return create_session(username, user_id=user_id)


async def _cleanup_user(user_id: str, username: str) -> None:
    from backend.database import AsyncSessionLocal
    from backend.models.user import User
    from backend.modules.auth.utils import revoke_all_sessions, revoke_sessions_for_user_id

    async with AsyncSessionLocal() as session:
        user = await session.get(User, user_id)
        if user is not None:
            await session.delete(user)
            await session.commit()
    revoke_sessions_for_user_id(user_id)
    revoke_all_sessions(username)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.asyncio
async def test_admin_endpoints_reject_regular_user():
    """普通用户不能触达管理员域接口，且响应不含任何密钥。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    user_id, username = await _create_user()
    try:
        token = await _token(user_id, username)
        client = _client()
        headers = {"Authorization": f"Bearer {token}"}

        for path in (
            "/api/mcp/overview",
            "/api/system/info",
            "/api/queue/stats",
        ):
            response = client.get(path, headers=headers)
            assert response.status_code == 403, f"{path} -> {response.status_code}"
            body = response.text
            assert "sk-" not in body
    finally:
        await _cleanup_user(user_id, username)


@pytest.mark.asyncio
async def test_sessions_are_isolated_between_users():
    """A 的会话对 B 不可见、不可按 ID 访问。"""
    from backend.database import init_db
    from backend.modules.session.manager import SessionManager
    from backend.database import AsyncSessionLocal
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    a_id, a_name = await _create_user()
    b_id, b_name = await _create_user()
    a_session_id = None
    try:
        async with AsyncSessionLocal() as db:
            manager = SessionManager(db, owner_id=a_id)
            session = await manager.create_session("owned-by-a")
            a_session_id = session.id

        b_token = await _token(b_id, b_name)
        client = _client()
        headers = {"Authorization": f"Bearer {b_token}"}

        listing = client.get("/api/chat/sessions", headers=headers)
        assert listing.status_code == 200
        assert all(item["id"] != a_session_id for item in listing.json())

        detail = client.get(f"/api/chat/sessions/{a_session_id}", headers=headers)
        assert detail.status_code == 404

        messages = client.get(f"/api/chat/sessions/{a_session_id}/messages", headers=headers)
        assert messages.status_code == 404
    finally:
        async with AsyncSessionLocal() as db:
            manager = SessionManager(db)
            if a_session_id:
                await manager.delete_session(a_session_id)
        await _cleanup_user(a_id, a_name)
        await _cleanup_user(b_id, b_name)


@pytest.mark.asyncio
async def test_me_models_hides_keys():
    """/api/me/models 只返回别名与可用性，不包含密钥字段。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    user_id, username = await _create_user()
    try:
        token = await _token(user_id, username)
        client = _client()
        response = client.get("/api/me/models", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        payload = response.json()
        assert "shared" in payload and "own" in payload
        text = response.text
        assert "api_key" not in text
        assert "api_base" not in text
    finally:
        await _cleanup_user(user_id, username)




@pytest.mark.asyncio
async def test_registration_closed_by_default():
    """默认不允许注册。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache, load_settings

    await init_db()
    invalidate_cache()
    settings = await load_settings(use_cache=False)
    if settings.registration_allowed:
        pytest.skip("当前库已显式开启注册，跳过默认值断言")

    client = _client()
    response = client.post(
        "/api/auth/register",
        json={"username": f"{PREFIX}reg_{uuid.uuid4().hex[:6]}", "password": TEST_PASSWORD},
    )
    assert response.status_code == 403
    assert response.json().get("code") == "REGISTRATION_CLOSED"


@pytest.mark.asyncio
async def test_regular_user_cannot_read_admin_workspace_file():
    """工作区文件接口按用户解析，普通用户读不到管理员目录。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    user_id, username = await _create_user()
    try:
        token = await _token(user_id, username)
        client = _client()
        response = client.get(
            "/api/chat/workspace/README.md",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code in (403, 404)
    finally:
        await _cleanup_user(user_id, username)


@pytest.mark.asyncio
async def test_persona_partial_update_keeps_other_fields():
    """人设局部更新不得清掉未提交的字段。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    user_id, username = await _create_user()
    try:
        token = await _token(user_id, username)
        headers = {"Authorization": f"Bearer {token}"}
        client = _client()

        first = client.put(
            "/api/me/persona",
            json={"ai_name": "甲", "max_history_messages": 20},
            headers=headers,
        )
        assert first.status_code == 200, first.text

        # 只改语言，其余字段应保持第一次写入的值
        second = client.put(
            "/api/me/persona",
            json={"output_language": "English"},
            headers=headers,
        )
        assert second.status_code == 200, second.text

        payload = client.get("/api/me/persona", headers=headers).json()
        assert payload["ai_name"] == "甲"
        assert payload["max_history_messages"] == 20
        assert payload["output_language"] == "English"
    finally:
        await _cleanup_user(user_id, username)


@pytest.mark.asyncio
async def test_persona_update_accepts_full_form_fields():
    """表单里能编辑的项都必须被接受，否则保存等于没生效。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    user_id, username = await _create_user()
    try:
        token = await _token(user_id, username)
        headers = {"Authorization": f"Bearer {token}"}
        response = _client().put(
            "/api/me/persona",
            json={
                "max_history_messages": 12,
                "enable_short_context_summary": True,
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["max_history_messages"] == 12
        assert payload["enable_short_context_summary"] is True
    finally:
        await _cleanup_user(user_id, username)


async def _create_session(owner_id: str) -> str:
    from backend.database import AsyncSessionLocal
    from backend.models.session import Session

    session_id = f"__iso_sess_{uuid.uuid4().hex[:10]}"
    async with AsyncSessionLocal() as session:
        session.add(Session(id=session_id, name="iso", owner_id=owner_id))
        await session.commit()
    return session_id


async def _drop_session(session_id: str) -> None:
    from backend.database import AsyncSessionLocal
    from backend.models.session import Session

    async with AsyncSessionLocal() as session:
        row = await session.get(Session, session_id)
        if row is not None:
            await session.delete(row)
            await session.commit()


@pytest.mark.asyncio
async def test_queue_cancel_requires_ownership():
    """停止生成对普通用户开放，但只能取消自己的会话。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    a_id, a_name = await _create_user()
    b_id, b_name = await _create_user()
    own_session = await _create_session(a_id)
    other_session = await _create_session(b_id)
    try:
        token = await _token(a_id, a_name)
        headers = {"Authorization": f"Bearer {token}"}
        client = _client()

        own = client.post(
            "/api/queue/cancel", json={"session_id": own_session}, headers=headers
        )
        assert own.status_code == 200, own.text

        other = client.post(
            "/api/queue/cancel", json={"session_id": other_session}, headers=headers
        )
        assert other.status_code == 404, other.text

        # 不存在的会话与「别人的会话」返回一致，避免状态码成为存在性探测口
        missing = client.post(
            "/api/queue/cancel", json={"session_id": "no-such-session"}, headers=headers
        )
        assert missing.status_code == 404, missing.text
    finally:
        await _drop_session(own_session)
        await _drop_session(other_session)
        await _cleanup_user(a_id, a_name)
        await _cleanup_user(b_id, b_name)


@pytest.mark.asyncio
async def test_queue_stats_stays_admin_only():
    """队列统计是全局视角，普通用户仍不可见。"""
    from backend.database import init_db
    from backend.modules.multiuser.settings import invalidate_cache

    await init_db()
    invalidate_cache()
    user_id, username = await _create_user()
    try:
        token = await _token(user_id, username)
        response = _client().get(
            "/api/queue/stats", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 403
    finally:
        await _cleanup_user(user_id, username)






@pytest.mark.asyncio
async def test_regular_user_login_rejected_when_multiuser_disabled():
    """关闭多用户后，普通账号不能再登录或继续使用。"""
    from backend.database import init_db
    from backend.modules.multiuser import settings as mu_settings

    await init_db()
    user_id, username = await _create_user()
    try:
        await mu_settings.save_settings(enabled=False)
        response = _client().post(
            "/api/auth/login",
            json={"username": username, "password": TEST_PASSWORD},
        )
        assert response.status_code == 403
        assert response.json().get("code") == "MULTIUSER_DISABLED"
    finally:
        await mu_settings.save_settings(enabled=True)
        await _cleanup_user(user_id, username)


@pytest.mark.asyncio
async def test_me_reports_chat_mode_policy():
    """/api/me 返回用户可用模式，前端据此隐藏模式切换。"""
    from backend.database import AsyncSessionLocal, init_db
    from backend.models.user import User

    await init_db()
    user_id, username = await _create_user()
    try:
        async with AsyncSessionLocal() as session:
            row = await session.get(User, user_id)
            assert row is not None
            row.chat_mode_policy = "chat"
            await session.commit()

        response = _client().get(
            "/api/me",
            headers={"Authorization": f"Bearer {await _token(user_id, username)}"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["chat_mode_policy"] == "chat"
        assert payload["allowed_chat_modes"] == ["chat"]
    finally:
        await _cleanup_user(user_id, username)


@pytest.mark.asyncio
async def test_agent_teams_are_isolated_per_user():
    """每个用户只能看到、修改和调用自己创建的团队，管理员也看不到用户团队。"""
    from backend.database import AsyncSessionLocal, init_db
    from backend.models.agent_team import AgentTeam

    await init_db()
    user_a, name_a = await _create_user()
    user_b, name_b = await _create_user()
    admin_id, admin_name = await _create_user(role="admin")
    try:
        headers_a = {"Authorization": f"Bearer {await _token(user_a, name_a)}"}
        headers_b = {"Authorization": f"Bearer {await _token(user_b, name_b)}"}
        headers_admin = {"Authorization": f"Bearer {await _token(admin_id, admin_name)}"}
        payload = {"name": "iso-team", "mode": "pipeline", "agents": []}

        created_a = _client().post("/api/agent-teams/", json=payload, headers=headers_a)
        created_b = _client().post("/api/agent-teams/", json=payload, headers=headers_b)
        assert created_a.status_code == 201
        assert created_b.status_code == 201
        team_b_id = created_b.json()["id"]

        # 各自列表只包含自己的同名团队
        list_a = _client().get("/api/agent-teams/", headers=headers_a).json()
        list_b = _client().get("/api/agent-teams/", headers=headers_b).json()
        assert [item["name"] for item in list_a] == ["iso-team"]
        assert [item["name"] for item in list_b] == ["iso-team"]

        # 跨用户读取、修改、删除一律 404
        assert _client().get(f"/api/agent-teams/{team_b_id}", headers=headers_a).status_code == 404
        assert _client().put(
            f"/api/agent-teams/{team_b_id}",
            json={"name": "hijacked"},
            headers=headers_a,
        ).status_code == 404
        assert _client().delete(f"/api/agent-teams/{team_b_id}", headers=headers_a).status_code == 404

        # 管理员列表只含 owner_id 为空的团队，不含普通用户的团队
        admin_teams = _client().get("/api/agent-teams/", headers=headers_admin).json()
        assert all(item["name"] != "iso-team" for item in admin_teams)
    finally:
        from sqlalchemy import delete

        async with AsyncSessionLocal() as session:
            await session.execute(
                delete(AgentTeam).where(AgentTeam.owner_id.in_([user_a, user_b]))
            )
            await session.commit()
        await _cleanup_user(user_a, name_a)
        await _cleanup_user(user_b, name_b)
        await _cleanup_user(admin_id, admin_name)


@pytest.mark.asyncio
async def test_team_model_config_is_admin_only():
    """普通用户的团队沿用当前对话模型，不能单独写入团队模型配置。"""
    from backend.database import AsyncSessionLocal, init_db
    from backend.models.agent_team import AgentTeam
    from sqlalchemy import delete

    await init_db()
    user_id, username = await _create_user()
    try:
        headers = {"Authorization": f"Bearer {await _token(user_id, username)}"}
        created = _client().post(
            "/api/agent-teams/",
            json={"name": "iso-model-team", "mode": "pipeline", "agents": []},
            headers=headers,
        )
        assert created.status_code == 201
        team_id = created.json()["id"]

        response = _client().put(
            f"/api/agent-teams/{team_id}/config",
            json={"provider": "custom_openai", "model": "admin-only-model"},
            headers=headers,
        )
        assert response.status_code == 403

        config = _client().get(f"/api/agent-teams/{team_id}/config", headers=headers)
        assert config.status_code == 200
        assert config.json()["use_custom_model"] is False
        assert config.json()["model_settings"]["api_key"] == ""
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(AgentTeam).where(AgentTeam.owner_id == user_id))
            await session.commit()
        await _cleanup_user(user_id, username)
