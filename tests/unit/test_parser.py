"""T6 解析逻辑测试：THOUGHT/TOOL/ANSWER 提取、坏例、并存优先级、wire 映射。"""

from __future__ import annotations

import pytest

from app.llm.base import LLMResponse
from app.runtime.engine import FinalAnswerDecision, ToolCallDecision
from app.runtime.text_engine import ParseError, TextProtocolEngine
from app.store.repo import MessageRecord
from app.tools.base import ToolResult

ENGINE = TextProtocolEngine()

TOOL_TEXT = 'THOUGHT: 需要计算\nTOOL: {"name": "calculator", "args": {"expression": "1+1"}}'
ANSWER_TEXT = "THOUGHT: 直接回答\nANSWER: 你好，有什么可以帮你？"


def test_parse_tool_call():
    decision = ENGINE.parse(LLMResponse(content=TOOL_TEXT))
    assert isinstance(decision, ToolCallDecision)
    assert decision.name == "calculator"
    assert decision.args == {"expression": "1+1"}
    assert decision.thought == "需要计算"


def test_parse_answer():
    decision = ENGINE.parse(LLMResponse(content=ANSWER_TEXT))
    assert isinstance(decision, FinalAnswerDecision)
    assert decision.content == "你好，有什么可以帮你？"
    assert decision.thought == "直接回答"


def test_parse_multiline_answer():
    text = "THOUGHT: 无\nANSWER: 第一行\n第二行"
    decision = ENGINE.parse(LLMResponse(content=text))
    assert decision.content == "第一行\n第二行"


def test_parse_bad_json_raises():
    with pytest.raises(ParseError) as exc:
        ENGINE.parse(LLMResponse(content='THOUGHT: x\nTOOL: {"name": "calculator", oops}'))
    assert "不是合法 JSON" in str(exc.value)
    assert exc.value.raw


def test_parse_missing_marker_raises():
    with pytest.raises(ParseError) as exc:
        ENGINE.parse(LLMResponse(content="你好，我是直接回答"))
    assert "缺少" in str(exc.value)


def test_parse_empty_raises():
    with pytest.raises(ParseError):
        ENGINE.parse(LLMResponse(content=""))


def test_tool_and_answer_prefer_tool():
    text = 'THOUGHT: 要查天气\nTOOL: {"name": "weather", "args": {"city": "北京"}}\nANSWER: 北京晴'
    decision = ENGINE.parse(LLMResponse(content=text))
    assert isinstance(decision, ToolCallDecision)
    assert decision.name == "weather"


def test_parse_tool_with_code_fence():
    text = (
        "THOUGHT: 计算\n"
        'TOOL: ```json\n{"name": "calculator", "args": {"expression": "2+2"}}\n```'
    )
    decision = ENGINE.parse(LLMResponse(content=text))
    assert decision.args == {"expression": "2+2"}


def test_parse_tool_missing_name_raises():
    with pytest.raises(ParseError):
        ENGINE.parse(LLMResponse(content='THOUGHT: x\nTOOL: {"args": {}}'))


def test_system_prompt_contains_tools_and_protocol():
    prompt = ENGINE.system_prompt(
        [{"name": "calculator", "description": "计算", "parameters": {"type": "object"}}]
    )
    assert "calculator" in prompt
    assert "THOUGHT:" in prompt and "TOOL:" in prompt and "ANSWER:" in prompt
    assert "不要输出其它任何内容" in prompt


def _msg(role, content, name=None, meta=None):
    return MessageRecord(1, "s1", "run1", 1, role, content, name, meta or {}, "t")


def test_map_tool_message_to_user_feedback():
    wire = ENGINE.map_message(
        _msg(
            "tool",
            '{"city": "北京", "weather": "晴"}',
            name="weather",
            meta={"tool_result": {"ok": True, "args": {"city": "北京"}}},
        )
    )
    assert wire["role"] == "user"
    assert wire["content"].startswith("[工具结果] weather")
    assert "北京" in wire["content"]


def test_map_summary_message():
    wire = ENGINE.map_message(_msg("summary", "此前用户问过天气"))
    assert wire["role"] == "user"
    assert wire["content"].startswith("[历史摘要]")


def test_tool_result_wire_uses_error_when_failed():
    wire = ENGINE.tool_result_wire("weather", {"city": "火星"}, ToolResult.failure("暂无数据"))
    assert wire["role"] == "user"
    assert "暂无数据" in wire["content"]
