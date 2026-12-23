"""独立 Demo 的 SQLite 日志。只建原会话、消息和本工作台的五张表。"""

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import (
    JSON, Column, ForeignKey, Integer, MetaData, String, Table, UniqueConstraint,
    URL, delete, event, insert, select, update,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.models.message import Message
from backend.models.session import Session
from backend.modules.session.manager import SessionManager


ACTIVE = ("queued", "running", "stopping")
RETAIN_EVENTS = 32
RETENTION_DAYS = 7
_SCHEMA = MetaData()
_APP_ID = 0x464D3031
runs = Table(
    "runs", _SCHEMA,
    Column("id", String, primary_key=True),
    Column("owner", String, nullable=False),
    Column("session_id", ForeignKey(Session.id, ondelete="CASCADE"), nullable=False),
    Column("request_key", String, nullable=False),
    Column("fingerprint", String, nullable=False),
    Column("config", JSON, nullable=False),
    Column("resolved", String, nullable=False),
    Column("status", String, nullable=False),
    Column("snapshot", JSON, nullable=False),
    Column("created_at", String, nullable=False),
    UniqueConstraint("session_id", "request_key"),
)


def _run_key():
    return Column("run_id", ForeignKey(runs.c.id, ondelete="CASCADE"), primary_key=True)


events = Table("events", _SCHEMA, _run_key(), Column("seq", Integer, primary_key=True),
               Column("body", JSON, nullable=False))
attempts = Table("node_runs", _SCHEMA, _run_key(), Column("seq", Integer, primary_key=True),
                 Column("body", JSON, nullable=False))
reports = Table("reports", _SCHEMA, _run_key(), Column("version", Integer, nullable=False),
                Column("body", JSON, nullable=False))
evidence = Table("evidence", _SCHEMA, _run_key(), Column("eid", String, primary_key=True),
                 Column("body", JSON, nullable=False))


class Missing(Exception):
    """不存在与不属于本访客使用相同的响应。"""


class Conflict(Exception):
    """业务冲突。只接受可以展示给访客的提示。"""


def utcnow():
    return datetime.now(timezone.utc)


def session_view(row):
    return {"id": row.id, "name": row.name, "updated_at": row.updated_at.replace(tzinfo=timezone.utc).isoformat()}


async def require_session(db, owner, sid):
    if not owner:
        raise Missing
    session = await SessionManager(db, owner_id=owner).get_session(sid)
    if session is None:
        raise Missing
    return session


async def require_run(db, owner, rid):
    result = await db.execute(select(runs).where(runs.c.id == rid, runs.c.owner == owner))
    row = result.first()
    if row is None:
        raise Missing
    return row


def stopped(snapshot, status, notice):
    steps = [{**step, "status": status} if step["status"] == "running" else step
             for step in snapshot["steps"]]
    return {**snapshot, "status": status, "notice": notice, "steps": steps, "has_report": False}


async def append(db, snapshot):
    """事务内更新快照和连续事件。客户端可以从任一保留的游标恢复。"""
    seq = snapshot["seq"] + 1
    rid = snapshot["run_id"]
    current = {**snapshot, "seq": seq}
    await db.execute(update(runs).where(runs.c.id == rid).values(status=current["status"], snapshot=current))
    await db.execute(insert(events).values(run_id=rid, seq=seq, body=current))
    if seq > RETAIN_EVENTS:
        await db.execute(delete(events).where(events.c.run_id == rid, events.c.seq <= seq - RETAIN_EVENTS))
    return current


async def _remove(db, ids):
    # 上游 messages 没有数据库级联，其余五表统一由 SQLite 外键删除。
    await db.execute(delete(Message).where(Message.session_id.in_(ids)))
    await db.execute(delete(Session).where(Session.id.in_(ids)))


def _bootstrap(conn):
    identity = conn.exec_driver_sql("PRAGMA application_id").scalar_one()
    if identity != _APP_ID:
        if identity or conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").first():
            raise ValueError("请为 FACTORYMIND_DEMO_DB 指定独立的工作台数据库")
        conn.exec_driver_sql(f"PRAGMA application_id={_APP_ID}")
    for table in (Session.__table__, Message.__table__):
        table.create(conn, checkfirst=True)
    _SCHEMA.create_all(conn)


class Journal:
    def __init__(self):
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def open(self):
        filename = os.getenv("FACTORYMIND_DEMO_DB") or str(Path.home() / ".factorymind" / "demo-v1.sqlite3")
        if filename != ":memory:":
            Path(filename).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        engine = create_async_engine(URL.create("sqlite+aiosqlite", database=filename))

        @event.listens_for(engine.sync_engine, "connect")
        def enable_cascade(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        try:
            async with engine.begin() as conn:
                await conn.run_sync(_bootstrap)
            self._db = async_sessionmaker(engine, expire_on_commit=False)
            async with self.transaction() as db:
                orphans = await db.scalars(select(runs.c.snapshot).where(runs.c.status.in_(ACTIVE)))
                for snapshot in orphans.all():
                    await append(db, stopped(snapshot, "interrupted", "服务曾中断。可以重试，原任务不会自动执行。"))
            await self.purge()
            yield self
        finally:
            await engine.dispose()

    @asynccontextmanager
    async def transaction(self):
        # 单进程，锁只覆盖短事务。任何模型、工具和网络等待都在锁外。
        async with self._lock, self._db.begin() as db:
            yield db

    async def ready(self):
        async with self.transaction() as db:
            await db.execute(select(runs.c.id).limit(1))

    async def purge(self):
        async with self.transaction() as db:
            active = select(runs.c.session_id).where(runs.c.status.in_(ACTIVE))
            expired = select(Session.id).where(
                Session.updated_at < utcnow() - timedelta(days=RETENTION_DAYS), Session.id.not_in(active)
            )
            await _remove(db, expired)

    async def sessions(self, owner):
        if not owner:
            return []
        async with self.transaction() as db:
            items = await SessionManager(db, owner_id=owner).list_sessions()
            return [session_view(item) for item in items]

    async def create(self, owner):
        if not owner:
            raise Missing
        # create_session 在内部提交，不能套另一层 begin。
        async with self._lock, self._db() as db:
            return session_view(await SessionManager(db, owner_id=owner).create_session("新会话"))

    async def remove(self, owner, sid):
        async with self.transaction() as db:
            await require_session(db, owner, sid)
            if await db.scalar(select(runs.c.id).where(runs.c.session_id == sid, runs.c.status.in_(ACTIVE))):
                raise Conflict("请先停止当前任务，再删除会话。")
            await _remove(db, [sid])

    async def history(self, owner, sid):
        async with self.transaction() as db:
            session = await require_session(db, owner, sid)
            rows = await db.scalars(select(runs.c.snapshot).where(runs.c.session_id == sid)
                                    .order_by(runs.c.created_at, runs.c.id))
            return {"session": session_view(session), "messages": rows.all()}

    async def snapshot(self, owner, rid):
        async with self.transaction() as db:
            return (await require_run(db, owner, rid)).snapshot

    async def result(self, owner, rid, eid=None):
        async with self.transaction() as db:
            await require_run(db, owner, rid)
            query = (select(reports.c.body).where(reports.c.run_id == rid) if eid is None else
                     select(evidence.c.body).where(evidence.c.run_id == rid, evidence.c.eid == eid))
            value = await db.scalar(query)
            if value is None:
                raise Missing
            return value

    async def after(self, owner, rid, seq):
        async with self.transaction() as db:
            current = (await require_run(db, owner, rid)).snapshot
            if seq > current["seq"] or current["seq"] - seq > RETAIN_EVENTS:
                return None, True
            query = select(events.c.body).where(events.c.run_id == rid, events.c.seq > seq).order_by(events.c.seq)
            return (await db.scalars(query)).all(), current["status"] not in ACTIVE
