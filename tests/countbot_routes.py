"""仅为未挂载的上游 HTTP 路由保留权限回归，不能用来启动 FactoryMind。"""

from functools import lru_cache

from fastapi import FastAPI


@lru_cache(maxsize=1)
def countbot_test_app() -> FastAPI:
    # 不加载原 lifespan、共享 Provider、桌面静态文件、WS 或后台服务。
    from backend.api import (
        agent_teams, auth, chat, mcp, me,
        queue, system,
    )
    from backend.modules.auth.middleware import RemoteAuthMiddleware
    from backend.modules.auth.router import get_password_hash

    app = FastAPI()
    app.add_middleware(RemoteAuthMiddleware, get_password_hash_fn=get_password_hash)
    for module in (
        agent_teams, auth, chat, mcp, me,
        queue, system,
    ):
        app.include_router(module.router)
    # 裁掉管理后台后仍经真实中间件验证身份与权限。该探针只存在于测试应用。
    from fastapi import Depends
    from backend.modules.multiuser.permissions import require_admin

    @app.get("/api/test/admin")
    async def admin_probe(user=Depends(require_admin)):
        return {"username": user.username}

    return app
