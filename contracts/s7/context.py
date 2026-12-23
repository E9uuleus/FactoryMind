"""同一份授权历史、同一范围。对照实验只改变送给模型的消息数。"""

from copy import deepcopy
from datetime import date
import hashlib
import json

from backend.modules.compression.boundaries import align_backward, classify_tool_pairs, sanitize_tool_pairs
from backend.modules.manufacturing.dialogue import prepare_turn
from backend.modules.manufacturing.single_agent import ScriptedAnalyst


class CaptureHistory(ScriptedAnalyst):
    def __init__(self):
        # 上游按运行浅拷贝 provider，同一准备轮共用接收列表，与其他题隔离。
        self.messages = []

    async def chat_stream(self, messages, tools, **kwargs):
        self.messages[:] = deepcopy(messages)
        async for chunk in super().chat_stream(messages, tools, **kwargs):
            yield chunk

    def compact(self):
        # 故意把切点落在最后一个真实 tool 消息上。向前对齐，保留它的 assistant。
        raw = self.messages
        if not raw or raw[-1]["role"] != "tool":
            raise RuntimeError("没有捕获到上一轮的工具返回")
        boundary = align_backward(raw, len(raw) - 1)
        self.messages = sanitize_tool_pairs(raw[boundary:])
        checked = classify_tool_pairs(self.messages)
        ids = sorted(checked["result_call_ids"])
        return dict(compressed=0 < len(self.messages) < len(raw), messages_before=len(raw),
                    messages_after=len(self.messages), tool_call_ids=ids,
                    pairs_ok=bool(ids and checked["declared_ids"] == checked["result_call_ids"]
                                  and not checked["orphaned_results"] and not checked["missing_calls"]))


def change_window(ws, arm, protocol, data):
    """预热历史不计入本轮预算。补入独立、无数值的合成轮次，不注入标准答案。"""
    original = ws._prepare
    earlier = []
    for i in range(protocol["context_pairs"] - 1):
        text = f"2026-06-0{1 + i % 2} 班次{1 + i % 2} DM-01 产量"
        _, pair = prepare_turn([dict(role="user", content=text), dict(role="assistant", content="completed")],
                               "一班", today=date(2026, 6, 3), calendar=ws.chat.calendar)
        earlier.extend(pair)

    async def prepare(*args):
        plan, history = await original(*args)
        full = earlier + history
        assert len(full) == protocol["context_pairs"] * 2
        window = full if arm == "full" else full[-protocol["context_max_messages"]:]
        data.update(history_sha256=hashlib.sha256(json.dumps(full, sort_keys=True).encode()).hexdigest(),
                    history_count=len(window))
        return plan, window

    ws._prepare = prepare
