"""长对话模拟：压缩模块专项压力测试（10+ 轮真实循环，MockLLM 离线）。

场景：模拟用户连续 10 轮"记待办：任务N"，随后进行带工具的追问。
验证：
- 窗口压缩触发（第 4 轮起每轮都压缩）；
- 早期轮次折叠进 [历史摘要]，且 [关键数据] 保留全部 todo（含 #1）；
- 最近窗口内的轮次原样保留；
- 压缩后上下文估算 token 明显下降；
- 压缩后的带工具追问（todo list）仍然正确；
- token 预算单独触发压缩（轮数未超窗口）。
"""

from __future__ import annotations

import logging
from dataclasses import replace

from app.config import load_config
from app.llm.mock import MockLLM
from app.runtime.context import ContextBuilder
from app.runtime.loop import AgentLoop
from app.runtime.registry import ToolRegistry
from app.runtime.text_engine import TextProtocolEngine
from app.runtime.trace import Tracer
from app.store.db import init_db
from app.store.repo import Repo
from app.tools.todo import TodoTool


def _add_todo_response(content: str) -> str:
    return f'THOUGHT: 记待办\nTOOL: {{"name": "todo", "args": {{"action": "add", "content": "{content}"}}}}'


def _list_todo_response() -> str:
    return 'THOUGHT: 查待办\nTOOL: {"name": "todo", "args": {"action": "list"}}'


def _answer(text: str) -> str:
    return f"THOUGHT: 完成\nANSWER: {text}"


def _make_loop(tmp_path, script, keep_turns=3, token_budget=1_000_000):
    init_db(tmp_path / "long.db")
    repo = Repo(tmp_path / "long.db")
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
        TextProtocolEngine(),
        cfg,
        tracer=Tracer(repo, logging.getLogger("test-long")),
    )
    return loop, repo


def _run_turns(loop, repo, turns: int):
    session = repo.create_session(f"长对话{turns}轮")
    for i in range(1, turns + 1):
        result = loop.run(session.id, f"记待办：任务{i}")
        assert result.status == "completed", f"第{i}轮失败: {result}"
    return session


def test_long_conversation_window_compression(tmp_path):
    turns = 10
    script = []
    for i in range(1, turns + 1):
        script += [_add_todo_response(f"任务{i}"), _answer(f"已记录任务{i}")]
    script += [_list_todo_response(), _answer("以上是全部待办")]
    loop, repo = _make_loop(tmp_path, script, keep_turns=3)
    session = _run_turns(loop, repo, turns)

    # 数据落库：10 条待办
    todos = repo.list_todos(session.id)
    assert len(todos) == 10

    # 第 10 轮的第一次 LLM 调用（索引 18）应使用压缩后的上下文
    messages = loop._llm.calls[(turns - 1) * 2]["messages"]
    summary_messages = [m for m in messages if str(m.get("content", "")).startswith("[历史摘要]")]
    assert summary_messages, "第 10 轮上下文缺少 [历史摘要]"
    summary = summary_messages[0]["content"]

    # 关键数据：todo 快照保留早期任务（含 #1 任务1）
    assert "[关键数据]" in summary
    assert "#1 任务1" in summary and "#2 任务2" in summary

    # 窗口：最近 3 轮原样保留，第 1~7 轮不出现原始 user 消息（只在摘要里）
    raw_user_contents = {
        m.get("content")
        for m in messages
        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[历史摘要]")
    }
    for i in (8, 9, 10):
        assert f"记待办：任务{i}" in raw_user_contents
    for i in (1, 2, 3, 4):
        assert f"记待办：任务{i}" not in raw_user_contents

    # trace：第 4~10 轮每次 context 构建都记录一次 compression
    compression_events = 0
    for run in repo.list_runs(session.id)[0]:
        compression_events += sum(
            1 for t in repo.list_trace_events(run.id) if t.event == "compression"
        )
    assert compression_events >= turns - 3

    # 压缩后估算 token 低于未压缩的完整上下文
    full_builder = ContextBuilder(
        repo,
        replace(
            load_config(),
            agent=replace(load_config().agent, context_keep_turns=10_000, context_token_budget=10**9),
        ),
        TextProtocolEngine(),
    )
    full_payload = full_builder.build(session.id, loop._registry.schemas_for_llm())
    compressed_est = next(
        t.detail["after_tokens"]
        for run in repo.list_runs(session.id, desc=True)[0]
        for t in repo.list_trace_events(run.id)
        if t.event == "compression"
    )
    assert compressed_est < full_payload.estimated_tokens

    # 压缩后的带工具追问：LLM 调 todo list，结果包含全部 10 条
    follow = loop.run(session.id, "我的待办有什么？")
    assert follow.status == "completed"
    assert follow.tool_calls[-1].name == "todo"
    assert follow.tool_calls[-1].arguments == {"action": "list"}
    assert follow.tool_calls[-1].result["total"] == 10


def test_long_conversation_token_budget_only_trigger(tmp_path):
    """轮数未超窗口（keep=100），仅靠 token 预算触发压缩，也要真正折叠旧轮。"""
    turns = 8
    script = []
    for i in range(1, turns + 1):
        script += [_add_todo_response(f"任务{i}"), _answer(f"已记录任务{i}")]
    loop, repo = _make_loop(tmp_path, script, keep_turns=100, token_budget=700)
    _run_turns(loop, repo, turns)

    last_call_messages = loop._llm.calls[(turns - 1) * 2]["messages"]
    summary = next(
        str(m.get("content", ""))
        for m in last_call_messages
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert summary, "token 预算触发时必须有历史摘要"
    assert "#1 任务1" in summary  # 早期关键数据保留
    raw_user_contents = {
        m.get("content")
        for m in last_call_messages
        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[历史摘要]")
    }
    assert "记待办：任务1" not in raw_user_contents  # 最旧轮确实被折叠
    assert "记待办：任务8" in raw_user_contents  # 最新轮保留
