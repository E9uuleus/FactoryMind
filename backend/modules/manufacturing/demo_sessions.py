"""演示会话只存在于当前进程的独立 SQLite 库，复用原会话模型和归属检查。"""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import anyio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.models.message import Message
from backend.models.session import Session
from backend.modules.agent.session_gate import SessionTurnGate
from backend.modules.session.manager import SessionManager


class DemoSessions:
    def __init__(self):
        self._turns = SessionTurnGate()
        self._db_lock = asyncio.Lock()

    @asynccontextmanager
    async def open(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                for table in (Session.__table__, Message.__table__):
                    await conn.run_sync(table.create)
            self._db = async_sessionmaker(engine, expire_on_commit=False)
            yield self
        finally:
            await engine.dispose()

    @asynccontextmanager
    async def turn(self, owner: str):
        # 同一访客按序读取与写入。SQLite 内存库共用连接，只在短事务期间持锁。
        await self._turns.acquire(owner)
        try:
            with anyio.CancelScope(shield=True):
                async with self._db_lock, self._db() as db:
                    manager = SessionManager(db, owner_id=owner)
                    sessions = await manager.list_sessions(limit=1)
                    session = sessions[0] if sessions else await manager.create_session("FactoryMind")
                    rows = await manager.get_messages(session.id, limit=64)
                    history = [{"role": row.role, "content": row.content} for row in rows]
            yield session.id, history
        finally:
            self._turns.release(owner)

    async def save(self, owner: str, session_id: str, question: str, answer: str):
        # 一次提交一对消息，避免断流产生孤立回答。
        async with self._db_lock, self._db.begin() as db:
            session = await SessionManager(db, owner_id=owner).get_session(session_id)
            if session is None:
                raise PermissionError("会话已失效")
            for role, content in (("user", question), ("assistant", answer)):
                db.add(Message(session_id=session_id, role=role, content=content))
            session.updated_at = datetime.now(timezone.utc)
