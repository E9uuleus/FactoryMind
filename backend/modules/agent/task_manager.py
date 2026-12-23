"""任务取消令牌"""

from typing import Callable, List

from loguru import logger


class CancellationToken:
    """取消令牌 — 用于协作式任务取消"""

    def __init__(self):
        self._cancelled = False
        self._callbacks: List[Callable] = []

    def cancel(self):
        """标记为已取消并执行回调"""
        if self._cancelled:
            return
        self._cancelled = True
        for cb in self._callbacks:
            try:
                cb()
            except Exception as e:
                logger.error(f"Error in cancellation callback: {e}")

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    def register_callback(self, callback: Callable) -> Callable[[], None]:
        """返回解除订阅的函数，避免已结束的工作流继续持有外层任务。"""
        self._callbacks.append(callback)

        def unregister():
            if callback in self._callbacks:
                self._callbacks.remove(callback)

        return unregister
