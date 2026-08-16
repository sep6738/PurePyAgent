"""T1/T2/T3/T9 + 解析容错 + 工具异常：AgentLoop 离线集成测试（MockLLM）。"""

from __future__ import annotations

import json
import logging
from dataclasses import replace

import pytest

from app.config import load_config
from app.errors import LLMError
from app.llm.mock import MockLLM
from app.runtime.loop import AgentLoop
from app.runtime.text_engine import TextProtocolEngine
from app.runtime.trace import Tracer
from app.store.db import init_db
from app.store.repo import Repo
from app.tools.base import ToolResult
from app.tools.calculator import CalculatorTool
from app.tools.todo import TodoTool
from app.tools.weather import WeatherTool
from app.runtime.registry import ToolRegistry
from app.tools.base import Tool

TOOL_WEATHER = 'THOUGHT: 查天气\nTOOL: {"name": "weather", "args": {"city": "北京"}}'
TOOL_TODO = 'THOUGHT: 记待办\nTOOL: {"name": "todo", "args": {"action": "add", "content": "买牛奶"}}'
ANSWER_OK = "THOUGHT: 已完成\nANSWER: 北京今天晴，已记待办。"
ANSWER_HI = "THOUGHT: 打招呼\nANSWER: 你好！"


class _Boom(Tool):
    name = "boom"
    description = "测试爆炸工具"
    parameters = {"type": "object", "properties": {}}

    def execute(self, args, ctx):
        raise RuntimeError("炸了")


def _make_loop(tmp_path, script, max_rounds=5):
    init_db(tmp_path / "loop.db")
    repo = Repo(tmp_path / "loop.db")
    registry = ToolRegistry()
    registry.register(CalculatorTool())
    registry.register(WeatherTool())
    registry.register(TodoTool())
    registry.register(_Boom())
    cfg = replace(load_config(), agent=replace(load_config().agent, max_tool_rounds_per_run=max_rounds))
    logger = logging.getLogger("test-loop")
    loop = AgentLoop(
        repo,
        registry,
        MockLLM(script),
        TextProtocolEngine(),
        cfg,
        tracer=Tracer(repo, logger),
    )
    return loop, repo


def test_t1_single_tool_round(tmp_path):
    loop, repo = _make_loop(tmp_path, [TOOL_WEATHER, ANSWER_OK])
    session = repo.create_session("T1")
    result = loop.run(session.id, "查北京天气")

    assert result.status == "completed"
    assert result.rounds == 1
    assert len(result.tool_calls) == 1
    assert result.tool_calls[0].name == "weather"
    assert result.tool_calls[0].status == "success"
    assert result.final_answer.startswith("THOUGHT")
    assert "北京" in result.final_answer

    run = repo.get_run(result.run_id)
    assert run.status == "completed" and run.rounds == 1
    trace = repo.list_trace_events(result.run_id)
    events = [t.event for t in trace]
    assert events == [
        "llm_request",
        "llm_response",
        "parse_result",
        "tool_result",
        "llm_request",
        "llm_response",
        "parse_result",
        "final_answer",
    ]


def test_t2_direct_answer_no_tool(tmp_path):
    loop, repo = _make_loop(tmp_path, [ANSWER_HI])
    session = repo.create_session("T2")
    result = loop.run(session.id, "你好")

    assert result.status == "completed"
    assert result.rounds == 0
    assert result.tool_calls == []
    assert "你好" in result.final_answer
    assert repo.list_messages(session.id)[1] == 2  # user + assistant


def test_t3_multi_tool_rounds(tmp_path):
    loop, repo = _make_loop(tmp_path, [TOOL_WEATHER, TOOL_TODO, ANSWER_OK])
    session = repo.create_session("T3")
    result = loop.run(session.id, "查天气并记待办")

    assert result.status == "completed"
    assert result.rounds == 2
    assert [c.name for c in result.tool_calls] == ["weather", "todo"]
    assert [c.seq for c in result.tool_calls] == [1, 2]
    todos = repo.list_todos(session.id)
    assert [t.content for t in todos] == ["买牛奶"]


def test_t9_max_rounds_reached(tmp_path):
    script = [TOOL_WEATHER, TOOL_WEATHER, TOOL_WEATHER]
    loop, repo = _make_loop(tmp_path, script, max_rounds=2)
    session = repo.create_session("T9")
    result = loop.run(session.id, "查天气")

    assert result.status == "max_rounds_reached"
    assert result.rounds == 2
    assert len(result.tool_calls) == 2
    assert result.error_code == "MAX_ROUNDS_REACHED"
    assert "步骤过多" in result.final_answer
    assert repo.get_run(result.run_id).status == "max_rounds_reached"


def test_parse_error_feedback_then_success(tmp_path):
    loop, repo = _make_loop(tmp_path, ["这是一段没有协议标记的输出", ANSWER_HI])
    session = repo.create_session()
    result = loop.run(session.id, "你好")

    assert result.status == "completed"
    # 第二次调用应包含回灌的解析错误提示
    second_call = loop._llm.calls[1]["messages"]
    joined = "\n".join(str(m.get("content", "")) for m in second_call)
    assert "[系统提示]" in joined and "无法解析" in joined


def test_parse_fallback_after_two_failures(tmp_path):
    loop, repo = _make_loop(tmp_path, ["乱码一", "乱码二"])
    session = repo.create_session()
    result = loop.run(session.id, "你好")

    assert result.status == "completed"
    assert result.error_code == "PARSE_FALLBACK"
    assert result.final_answer == "乱码二"
    trace = repo.list_trace_events(result.run_id)
    assert any(t.event == "parse_fallback" for t in trace)


def test_llm_error_marks_run_failed(tmp_path):
    loop, repo = _make_loop(tmp_path, [LLMError("服务挂了")])
    session = repo.create_session()
    with pytest.raises(LLMError):
        loop.run(session.id, "你好")
    runs, _ = repo.list_runs(session.id)
    assert runs[0].status == "failed"


def test_unknown_tool_feedback_and_recovery(tmp_path):
    script = [
        'THOUGHT: 调用不存在工具\nTOOL: {"name": "nope", "args": {}}',
        ANSWER_HI,
    ]
    loop, repo = _make_loop(tmp_path, script)
    session = repo.create_session()
    result = loop.run(session.id, "hi")

    assert result.status == "completed"
    assert result.tool_calls[0].name == "nope"
    assert result.tool_calls[0].status == "error"
    assert "未注册" in result.tool_calls[0].error


def test_tool_internal_exception_becomes_tool_result(tmp_path):
    script = [
        'THOUGHT: 测试爆炸\nTOOL: {"name": "boom", "args": {}}',
        "THOUGHT: 工具失败\nANSWER: 工具坏了，已提示用户。",
    ]
    loop, repo = _make_loop(tmp_path, script)
    session = repo.create_session()
    result = loop.run(session.id, "boom")

    assert result.status == "completed"
    assert result.tool_calls[0].status == "error"
    assert "内部异常" in result.tool_calls[0].error
    # 工具错误作为 tool 消息回灌给了 LLM
    feedback = loop._llm.calls[1]["messages"]
    assert any("[工具结果] boom" in str(m.get("content", "")) for m in feedback)


def test_main_branch_never_passes_tools(tmp_path):
    loop, _ = _make_loop(tmp_path, [ANSWER_HI])
    session = loop._repo.create_session()
    loop.run(session.id, "hi")
    assert loop._llm.calls[0]["tools"] is None
