"""feature 分支集成测试：原生 function calling 走完整 AgentLoop（MockLLM 离线）。"""

from __future__ import annotations

import logging
from dataclasses import replace

from app.config import load_config
from app.llm.base import LLMResponse
from app.llm.mock import MockLLM
from app.main import create_app
from app.runtime.function_engine import FunctionCallingEngine
from app.runtime.loop import AgentLoop
from app.runtime.registry import ToolRegistry
from app.runtime.trace import Tracer
from app.store.db import init_db
from app.store.repo import Repo
from app.tools.calculator import CalculatorTool
from app.tools.search import SearchTool
from app.tools.todo import TodoTool
from app.tools.weather import WeatherTool

WEATHER_CALL = LLMResponse(
    content="",
    reasoning="需要查天气",
    tool_calls=[
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "weather", "arguments": '{"city": "北京"}'},
        }
    ],
)
TODO_CALL = LLMResponse(
    content="",
    reasoning="记待办",
    tool_calls=[
        {
            "id": "call_2",
            "type": "function",
            "function": {"name": "todo", "arguments": '{"action": "add", "content": "买牛奶"}'},
        }
    ],
)
ANSWER = LLMResponse(content="北京今天晴，已记待办。", reasoning="完成")


def _registry():
    reg = ToolRegistry()
    for tool in (CalculatorTool(), SearchTool(), TodoTool(), WeatherTool()):
        reg.register(tool)
    return reg


def test_native_loop_single_and_multi_tool(tmp_path):
    init_db(tmp_path / "n.db")
    repo = Repo(tmp_path / "n.db")
    llm = MockLLM([WEATHER_CALL, ANSWER])
    loop = AgentLoop(
        repo,
        _registry(),
        llm,
        FunctionCallingEngine(),
        load_config(),
        tracer=Tracer(repo, logging.getLogger("test-native")),
    )
    session = repo.create_session()
    result = loop.run(session.id, "查北京天气")

    assert result.status == "completed"
    assert result.rounds == 1
    assert result.tool_calls[0].name == "weather"
    assert result.final_answer == "北京今天晴，已记待办。"

    # 原生分支必须把 tools 传给 provider
    assert llm.calls[0]["tools"] is not None
    assert [t["function"]["name"] for t in llm.calls[0]["tools"]] == [
        "calculator",
        "search",
        "todo",
        "weather",
    ]

    # 第二轮：历史必须以 assistant(tool_calls)+tool(tool_call_id) 标准消息对重建
    llm2 = MockLLM([ANSWER])
    loop2 = AgentLoop(
        repo, _registry(), llm2, FunctionCallingEngine(), load_config()
    )
    result2 = loop2.run(session.id, "顺便记待办")
    assert result2.status == "completed"
    first_call = llm2.calls[0]["messages"]
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in first_call)
    assert any(m.get("role") == "tool" and m.get("tool_call_id") for m in first_call)


def test_native_multi_tool_rounds(tmp_path):
    init_db(tmp_path / "n.db")
    repo = Repo(tmp_path / "n.db")
    llm = MockLLM([WEATHER_CALL, TODO_CALL, ANSWER])
    loop = AgentLoop(repo, _registry(), llm, FunctionCallingEngine(), load_config())
    session = repo.create_session()
    result = loop.run(session.id, "查天气并记待办")
    assert result.status == "completed"
    assert [c.name for c in result.tool_calls] == ["weather", "todo"]
    assert [t.content for t in repo.list_todos(session.id)] == ["买牛奶"]


def test_native_api_endpoint(tmp_path):
    cfg = replace(
        load_config(),
        storage=replace(load_config().storage, db_path=tmp_path / "api.db", log_file=tmp_path / "a.log"),
    )
    app = create_app(config=cfg, llm=MockLLM([WEATHER_CALL, ANSWER]))
    assert isinstance(app.extensions["loop"]._engine, FunctionCallingEngine)

    client = app.test_client()
    session = client.post("/api/v1/sessions").get_json()
    body = client.post(
        f"/api/v1/sessions/{session['id']}/messages", json={"content": "查北京天气"}
    ).get_json()
    assert body["status"] == "completed"
    assert body["tool_calls"][0]["name"] == "weather"
    assert app.extensions["llm"].calls[0]["tools"] is not None


def test_native_batch_tool_calls_executed_together(tmp_path):
    """一次返回多个 tool_calls：全部执行，且 wire 历史保持 assistant(tool_calls)+tool 配对。"""
    init_db(tmp_path / "n.db")
    repo = Repo(tmp_path / "n.db")
    batch = LLMResponse(
        content="",
        reasoning="并行处理两个独立任务",
        tool_calls=[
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
        ],
    )
    llm = MockLLM([batch, LLMResponse(content="都完成了", reasoning="总结")])
    loop = AgentLoop(repo, _registry(), llm, FunctionCallingEngine(), load_config())
    session = repo.create_session()

    result = loop.run(session.id, "查天气并记待办")
    assert result.status == "completed"
    assert [c.name for c in result.tool_calls] == ["weather", "todo"]
    assert [c.seq for c in result.tool_calls] == [1, 2]
    assert [t.content for t in repo.list_todos(session.id)] == ["买牛奶"]

    second_call = llm.calls[1]["messages"]
    assistant_wire = next(
        m for m in second_call if m.get("role") == "assistant" and m.get("tool_calls")
    )
    assert len(assistant_wire["tool_calls"]) == 2
    assert assistant_wire["reasoning_content"] == "并行处理两个独立任务"
    tool_wires = [m for m in second_call if m.get("role") == "tool"]
    assert len(tool_wires) == 2
    ids = {t["tool_call_id"] for t in tool_wires}
    assert ids == {c["id"] for c in assistant_wire["tool_calls"]}
