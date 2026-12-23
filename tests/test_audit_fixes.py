"""审计修复项回归测试

覆盖：Anthropic 消息净化、模板渲染兜底、记忆空标记判定、会话名精确匹配、
技能名称校验与注入上限、队列去重与哈希、cron 任务占用互斥、工作区校验参数优先级。
"""

import asyncio
import time

import pytest


# ---------------------------------------------------------------------------
# Anthropic 消息净化
# ---------------------------------------------------------------------------


def test_anthropic_strips_non_schema_fields():
    """assistant 消息只保留 role/content，reasoning_content 不得进入请求体。"""
    from backend.modules.providers.anthropic_provider import AnthropicProvider

    provider = AnthropicProvider.__new__(AnthropicProvider)
    _, messages = provider._normalize_messages(
        [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "answer",
                "reasoning_content": "internal thoughts",
            },
        ]
    )

    assistant = [m for m in messages if m["role"] == "assistant"][0]
    assert set(assistant) == {"role", "content"}
    assert "reasoning_content" not in assistant


def test_anthropic_keeps_tool_flow_intact():
    """净化不能破坏工具调用与结果的配对结构。"""
    from backend.modules.providers.anthropic_provider import AnthropicProvider

    provider = AnthropicProvider.__new__(AnthropicProvider)
    _, messages = provider._normalize_messages(
        [
            {"role": "user", "content": "read it"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "body"},
        ]
    )

    assert messages[1]["content"][0]["type"] == "tool_use"
    assert messages[2]["content"][0]["type"] == "tool_result"


# ---------------------------------------------------------------------------
# 模板渲染
# ---------------------------------------------------------------------------


def test_render_prompt_keeps_missing_placeholder():
    from backend.modules.agent.prompts import render_prompt

    assert render_prompt("a {x} b {y}", x=1) == "a 1 b {y}"


def test_render_prompt_survives_literal_braces():
    from backend.modules.agent.prompts import render_prompt

    template = '示例 {"k": 1} 与 {value}'
    result = render_prompt(template, value="ok")
    assert "ok" in result


def test_render_prompt_empty_template():
    from backend.modules.agent.prompts import render_prompt

    assert render_prompt("") == ""


# ---------------------------------------------------------------------------
# 记忆空标记
# ---------------------------------------------------------------------------


def test_memory_noop_only_matches_whole_output():
    """正常总结里出现哨兵词不应被判为无内容。"""
    from backend.modules.agent.prompts import is_memory_noop

    assert is_memory_noop("NOTHING_TO_RECORD") is True
    assert is_memory_noop("无需记录") is True
    assert is_memory_noop("无需记录。") is True
    assert is_memory_noop("") is True
    # 关键回归：包含哨兵词但有实际内容
    assert is_memory_noop("用户要求日志无需记录级别设为 WARN") is False
    assert is_memory_noop("记录了三条偏好，NOTHING_TO_RECORD 不适用") is False


# ---------------------------------------------------------------------------
# 会话名精确匹配
# ---------------------------------------------------------------------------


def test_session_name_matches_requires_boundary():
    """前缀匹配必须要求分隔符，避免 chat_id 前缀碰撞。"""
    from backend.modules.session.manager import session_name_matches

    condition = str(session_name_matches("telegram:default:123").compile(
        compile_kwargs={"literal_binds": True}
    ))
    # 生成的 SQL 里前缀后必须紧跟冒号，而不是裸 %
    assert "telegram:default:123:%" in condition
    assert "telegram:default:123%" not in condition.replace("telegram:default:123:%", "")


def test_session_name_matches_escapes_wildcards():
    from backend.modules.session.manager import session_name_matches

    condition = str(session_name_matches("a_b%c").compile(
        compile_kwargs={"literal_binds": True}
    ))
    assert "a\\_b\\%c" in condition
