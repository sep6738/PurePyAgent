"""feature 分支：原生 function calling 下的缓存友好长对话压缩模拟（12 轮）。"""

from __future__ import annotations

import logging
from dataclasses import replace

from app.config import load_config
from app.llm.base import LLMResponse
from app.llm.mock import MockLLM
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


def _make_loop(tmp_path, script, start_turns=6, interval=6, token_budget=1_000_000):
    init_db(tmp_path / "native-long.db")
    repo = Repo(tmp_path / "native-long.db")
    registry = ToolRegistry()
    registry.register(TodoTool())
    cfg = replace(
        load_config(),
        agent=replace(
            load_config().agent,
            context_compress_start_turns=start_turns,
            context_compress_interval=interval,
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


def test_native_long_conversation_checkpoint_compression_and_prefix(tmp_path):
    turns = 12
    script = []
    for i in range(1, turns + 1):
        script += [_tool_call(f"任务{i}"), _answer(f"已记录任务{i}")]
    script += [_list_call(), _answer("以上是全部待办")]

    loop, repo = _make_loop(tmp_path, script, start_turns=6, interval=6)
    session = repo.create_session("原生长对话")
    for i in range(1, turns + 1):
        result = loop.run(session.id, f"记待办：任务{i}")
        assert result.status == "completed", f"第{i}轮失败: {result}"

    assert len(repo.list_todos(session.id)) == 12
    first_calls = [loop._llm.calls[(i - 1) * 2]["messages"] for i in range(1, turns + 1)]

    # 第 6 轮检查点：冻结摘要；稳定内容在前、易变 [动态数据] 在末尾
    s6 = next(
        str(m.get("content", ""))
        for m in first_calls[5]
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert s6 and "[动态数据]" in s6 and "#1 任务1" in s6
    assert s6.index("待办") > s6.index("用户:")

    # 第 7~11 轮：前缀与上一轮完全一致（缓存连续命中）
    for idx in range(6, 11):
        prev = first_calls[idx - 1]
        current = first_calls[idx]
        assert prev == current[: len(prev)], f"第{idx + 1}轮前缀发生变化"

    # 第 12 轮检查点：只断一次
    prev_11 = first_calls[10]
    current_12 = first_calls[11]
    assert prev_11 != current_12[: len(prev_11)]

    reasons = [
        t.detail["reason"]
        for run in repo.list_runs(session.id)[0]
        for t in repo.list_trace_events(run.id)
        if t.event == "compression"
    ]
    assert reasons == ["checkpoint", "checkpoint"]

    follow = loop.run(session.id, "我的待办有什么？")
    assert follow.status == "completed"
    assert follow.tool_calls[-1].name == "todo"
    assert follow.tool_calls[-1].result["total"] == 12
    assert current_12 == loop._llm.calls[turns * 2]["messages"][: len(current_12)]


def test_native_long_conversation_token_budget_emergency(tmp_path):
    turns = 8
    script = []
    for i in range(1, turns + 1):
        script += [_tool_call(f"任务{i}"), _answer(f"已记录任务{i}")]

    loop, repo = _make_loop(tmp_path, script, start_turns=100, interval=6, token_budget=400)
    session = repo.create_session("原生预算压缩")
    for i in range(1, turns + 1):
        assert loop.run(session.id, f"记待办：任务{i}").status == "completed"

    last_call = loop._llm.calls[(turns - 1) * 2]["messages"]
    summary = next(
        str(m.get("content", ""))
        for m in last_call
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert summary and "#1 任务1" in summary
    raw_user_contents = {
        m.get("content")
        for m in last_call
        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[历史摘要]")
    }
    assert "记待办：任务1" not in raw_user_contents
    assert "记待办：任务8" in raw_user_contents

    reasons = [
        t.detail["reason"]
        for run in repo.list_runs(session.id)[0]
        for t in repo.list_trace_events(run.id)
        if t.event == "compression"
    ]
    assert reasons and reasons[-1] == "budget"
