"""feature 分支：FunctionCallingEngine 单元测试（tools 传参、tool_calls 解析、wire 映射）。"""

from __future__ import annotations

import pytest

from app.llm.base import LLMResponse
from app.runtime.engine import FinalAnswerDecision, ToolCallDecision
from app.runtime.function_engine import FunctionCallingEngine
from app.runtime.text_engine import ParseError
from app.store.repo import MessageRecord
from app.tools.base import ToolResult

ENGINE = FunctionCallingEngine()
SCHEMAS = [
    {
        "name": "weather",
        "description": "查天气",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    }
]

CALL = [
    {
        "id": "call_abc",
        "type": "function",
        "function": {"name": "weather", "arguments": '{"city": "北京"}'},
    }
]


def test_system_prompt_and_tools_payload():
    prompt = ENGINE.system_prompt(SCHEMAS)
    assert "weather" in prompt and "查天气" in prompt
    extra = ENGINE.extra_payload(SCHEMAS)
    assert extra["tools"][0] == {
        "type": "function",
        "function": SCHEMAS[0],
    }


def test_parse_tool_calls():
    decision = ENGINE.parse(LLMResponse(content="", tool_calls=CALL, reasoning="需要查天气"))
    assert isinstance(decision, ToolCallDecision)
    assert decision.name == "weather"
    assert decision.args == {"city": "北京"}
    assert decision.thought == "需要查天气"


def test_parse_plain_content_as_answer():
    decision = ENGINE.parse(LLMResponse(content="北京今天晴，25℃。", reasoning="直接回答"))
    assert isinstance(decision, FinalAnswerDecision)
    assert decision.content == "北京今天晴，25℃。"


def test_parse_neither_raises():
    with pytest.raises(ParseError):
        ENGINE.parse(LLMResponse(content="", tool_calls=None))


def test_parse_bad_arguments_raises():
    bad = [{"id": "c1", "type": "function", "function": {"name": "w", "arguments": "{oops}"}}]
    with pytest.raises(ParseError):
        ENGINE.parse(LLMResponse(tool_calls=bad))


def test_parse_multiple_tool_calls_as_batch():
    calls = [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "weather", "arguments": '{"city": "北京"}'},
        },
        {
            "id": "c2",
            "type": "function",
            "function": {"name": "todo", "arguments": '{"action": "add", "content": "买牛奶"}'},
        },
    ]
    decision = ENGINE.parse(LLMResponse(content="", tool_calls=calls, reasoning="并行处理"))
    assert isinstance(decision, ToolCallDecision)
    assert decision.name == "weather"
    assert [c.name for c in decision.extra_calls] == ["todo"]
    assert decision.extra_calls[0].args == {"action": "add", "content": "买牛奶"}


def _msg(role, content="", meta=None, mid=1):
    return MessageRecord(mid, "s1", "r1", mid, role, content, "weather" if role == "tool" else None, meta or {}, "t")


def test_map_assistant_tool_request_wire():
    wire = ENGINE.map_message(
        _msg(
            "assistant",
            '[{"name": "weather", "args": {"city": "北京"}}]',
            {
                "decision_type": "tool_request",
                "tool_request": [{"name": "weather", "args": {"city": "北京"}}],
                "thought": "需要查天气",
            },
            mid=10,
        )
    )
    assert wire["role"] == "assistant"
    assert wire["tool_calls"][0]["id"] == "call_10_0"
    assert wire["tool_calls"][0]["function"]["name"] == "weather"
    assert wire["reasoning_content"] == "需要查天气"  # DeepSeek 思考模式要求回传


def test_map_tool_message_wire():
    wire = ENGINE.map_message(
        _msg("tool", "晴 25℃", {"tool_call_id": "call_10", "tool_result": {"ok": True}})
    )
    assert wire == {"role": "tool", "tool_call_id": "call_10", "content": "晴 25℃"}


def test_map_answer_strips_protocol_prefix():
    wire = ENGINE.map_message(
        _msg(
            "assistant",
            "THOUGHT: 完成\nANSWER: 北京晴",
            {"decision_type": "answer", "thought": "完成"},
        )
    )
    assert wire == {
        "role": "assistant",
        "content": "北京晴",
        "reasoning_content": "完成",
    }


def test_map_answer_without_thought_keeps_empty_reasoning_field():
    wire = ENGINE.map_message(
        _msg("assistant", "好的", {"decision_type": "answer"})
    )
    assert wire == {"role": "assistant", "content": "好的", "reasoning_content": ""}


def test_tool_result_wire_native():
    wire = ENGINE.tool_result_wire("weather", {"city": "北京"}, ToolResult.success({"weather": "晴"}))
    assert wire["role"] == "tool"
    assert '"weather"' in wire["content"]
