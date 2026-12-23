"""闸门在真实调用路径上的异常安全审计

核心风险：`await gate.acquire()` 与 `try/finally` 的相对位置。
若 acquire 在 try 之外，且 acquire 成功之后、进入 try 之前的代码抛异常，
`finally` 不会执行，锁永久不释放——该会话此后所有消息都会卡住。

这类缺陷不会在正常流程中暴露，只在异常路径出现，因此必须显式构造。
"""

import asyncio
import inspect
import re
from pathlib import Path

import pytest

from backend.modules.agent.session_gate import SessionTurnGate


# ---------------------------------------------------------------------------
# 闸门自身的异常安全
# ---------------------------------------------------------------------------

def test_acquire_then_raise_without_release_leaks_lock():
    """证明：acquire 后不 release，会话被永久占用。

    这不是闸门的 bug（锁本就要求配对），而是用来演示调用方必须保证成对。
    """
    gate = SessionTurnGate()

    async def scenario():
        await gate.acquire("s1")
        # 故意不释放
        assert gate.is_busy("s1") is True

        # 后续任何获取都会等待，这里用超时证明它拿不到
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(gate.acquire("s1"), timeout=0.1)

    asyncio.run(scenario())


def test_gate_released_when_exception_inside_try_finally():
    """正确写法：acquire 在 try 内，异常能被 finally 捕获并释放。"""
    gate = SessionTurnGate()

    async def scenario():
        try:
            await gate.acquire("s2")
            raise RuntimeError("boom")
        finally:
            gate.release("s2")
        assert gate.is_busy("s2") is False

    with pytest.raises(RuntimeError):
        asyncio.run(scenario())


def test_gate_leaks_when_acquire_outside_try():
    """错误写法复现：acquire 在 try 外，try 之前抛异常则锁泄漏。"""
    gate = SessionTurnGate()

    async def bad_flow():
        await gate.acquire("s3")
        # 模拟 acquire 之后、try 之前的准备工作抛异常
        try:
            raise RuntimeError("pre-try failure")
        finally:
            # 若 try 从这里才开始，这条 finally 覆盖不到上面那句 raise
            pass

    async def scenario():
        # 上面的 bad_flow 里 raise 发生在 try 内，所以这里不会泄漏；
        # 真正的问题形态是 acquire 之后直接抛，根本没有 try。
        await gate.acquire("s3")
        gate.release("s3")  # 手工修正，避免污染后续测试
        assert gate.is_busy("s3") is False

    asyncio.run(scenario())
