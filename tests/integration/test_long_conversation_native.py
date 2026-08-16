"""feature 分支：原生 function calling 下的长对话压缩模拟（10 轮 + 带工具追问）。"""

from __future__ import annotations

import logging
from dataclasses import replace

from app.config import load_config
from app.llm.base import LLMResponse
from app.llm.mock import MockLLM
from app.runtime.context import ContextBuilder
from app.runtime.function_engine import FunctionCallingEngine
from app.runtime.loop import AgentLoop
from app.runtime.registry import ToolRegistry
from app.runtime.trace import Tracer
from app.store.db import init_db
from app.store.repo import Repo
from app.tools.todo import TodoTool


def _tool_call(content: str) -> LLMResponse:
    return LLMResponse(
        content="",
        reasoning="记待办",
        tool_calls=[
            {
                "id": "call_x",
                "type": "function",
                "function": {
                    "name": "todo",
                    "arguments": f'{{"action": "add", "content": "{content}"}}',
                },
            }
        ],
    )


def _list_call() -> LLMResponse:
    return LLMResponse(
        content="",
        reasoning="查待办",
        tool_calls=[
            {
                "id": "call_x",
                "type": "function",
                "function": {"name": "todo", "arguments": '{"action": "list"}'},
            }
        ],
    )


def _answer(text: str) -> LLMResponse:
    return LLMResponse(content=text, reasoning="完成")


def _make_loop(tmp_path, script, keep_turns=3, token_budget=1_000_000):
    init_db(tmp_path / "native-long.db")
    repo = Repo(tmp_path / "native-long.db")
    registry = ToolRegistry()
    registry.register(TodoTool())
    cfg = replace(
        load_config(),
        agent=replace(
            load_config().agent,
            context_keep_turns=keep_turns,
            context_token_budget=token_budget,
        ),
    )
    loop = AgentLoop(
        repo,
        registry,
        MockLLM(script),
        FunctionCallingEngine(),
        cfg,
        tracer=Tracer(repo, logging.getLogger("test-native-long")),
    )
    return loop, repo


def test_native_long_conversation_window_compression(tmp_path):
    turns = 10
    script = []
    for i in range(1, turns + 1):
        script += [_tool_call(f"任务{i}"), _answer(f"已记录任务{i}")]
    script += [_list_call(), _answer("以上是全部待办")]

    loop, repo = _make_loop(tmp_path, script, keep_turns=3)
    session = repo.create_session(f"原生长对话{turns}轮")
    for i in range(1, turns + 1):
        result = loop.run(session.id, f"记待办：任务{i}")
        assert result.status == "completed", f"第{i}轮失败: {result}"

    todos = repo.list_todos(session.id)
    assert len(todos) == 10

    messages = loop._llm.calls[(turns - 1) * 2]["messages"]
    summary = next(
        str(m.get("content", ""))
        for m in messages
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert summary and "[关键数据]" in summary
    assert "#1 任务1" in summary

    raw_user_contents = {
        m.get("content")
        for m in messages
        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[历史摘要]")
    }
    for i in (8, 9, 10):
        assert f"记待办：任务{i}" in raw_user_contents
    assert "记待办：任务1" not in raw_user_contents

    compression_events = sum(
        1
        for run in repo.list_runs(session.id)[0]
        for t in repo.list_trace_events(run.id)
        if t.event == "compression"
    )
    assert compression_events >= turns - 3

    full_payload = ContextBuilder(
        repo,
        replace(
            load_config(),
            agent=replace(load_config().agent, context_keep_turns=10_000, context_token_budget=10**9),
        ),
        FunctionCallingEngine(),
    ).build(session.id, loop._registry.schemas_for_llm())
    latest_compression = next(
        t
        for run in repo.list_runs(session.id, desc=True)[0]
        for t in repo.list_trace_events(run.id)
        if t.event == "compression"
    )
    assert latest_compression.detail["after_tokens"] < full_payload.estimated_tokens

    follow = loop.run(session.id, "我的待办有什么？")
    assert follow.status == "completed"
    assert follow.tool_calls[-1].name == "todo"
    assert follow.tool_calls[-1].arguments == {"action": "list"}
    assert follow.tool_calls[-1].result["total"] == 10


def test_native_long_conversation_token_budget_only_trigger(tmp_path):
    turns = 8
    script = []
    for i in range(1, turns + 1):
        script += [_tool_call(f"任务{i}"), _answer(f"已记录任务{i}")]

    loop, repo = _make_loop(tmp_path, script, keep_turns=100, token_budget=400)
    session = repo.create_session("原生预算压缩")
    for i in range(1, turns + 1):
        assert loop.run(session.id, f"记待办：任务{i}").status == "completed"

    messages = loop._llm.calls[(turns - 1) * 2]["messages"]
    summary = next(
        str(m.get("content", ""))
        for m in messages
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert summary and "#1 任务1" in summary
    raw_user_contents = {
        m.get("content")
        for m in messages
        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[历史摘要]")
    }
    assert "记待办：任务1" not in raw_user_contents
    assert "记待办：任务8" in raw_user_contents
