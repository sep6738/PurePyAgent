"""长对话模拟：缓存友好的检查点压缩（12 轮真实循环，MockLLM 离线）。

场景：模拟用户连续 12 轮"记待办：任务N"，随后进行带工具的追问。
验证：
- 第 6 轮首次压缩、第 12 轮第二次压缩（每 6 轮一次），其余轮次不产生新摘要；
- 第 7~11 轮每次 LLM 请求的前缀与上一轮完全一致（prompt 缓存连续命中）；
- 第 12 轮检查点前缀才断一次；
- 稳定旧对话摘要在前，易变 [动态数据]（待办快照等）在摘要末尾；
- 压缩后带工具追问（todo list）仍然正确；
- token 预算超限时应急压缩（不等到检查点）。
"""

from __future__ import annotations

import logging
from dataclasses import replace

from app.config import load_config
from app.llm.mock import MockLLM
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


def _make_loop(tmp_path, script, start_turns=6, interval=6, token_budget=1_000_000):
    init_db(tmp_path / "long.db")
    repo = Repo(tmp_path / "long.db")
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


def test_long_conversation_checkpoint_compression_and_prefix_cache(tmp_path):
    turns = 12
    script = []
    for i in range(1, turns + 1):
        script += [_add_todo_response(f"任务{i}"), _answer(f"已记录任务{i}")]
    script += [_list_todo_response(), _answer("以上是全部待办")]
    loop, repo = _make_loop(tmp_path, script, start_turns=6, interval=6)
    session = _run_turns(loop, repo, turns)

    todos = repo.list_todos(session.id)
    assert len(todos) == 12

    first_calls = [loop._llm.calls[(i - 1) * 2]["messages"] for i in range(1, turns + 1)]

    # 第 6 轮检查点：生成冻结摘要；易变数据在摘要末尾
    s6 = next(
        str(m.get("content", ""))
        for m in first_calls[5]
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert s6
    assert "[动态数据]" in s6
    assert "#1 任务1" in s6  # 早期关键数据保留
    assert s6.index("待办") > s6.index("用户:")  # 稳定内容在前，易变内容在后
    raw_user_6 = {m.get("content") for m in first_calls[5] if m.get("role") == "user"}
    assert "记待办：任务6" in raw_user_6 and "记待办：任务1" not in raw_user_6

    # 第 7~11 轮：复用冻结摘要，前缀与上一轮完全一致（缓存连续命中）
    for idx in range(6, 11):  # first_calls[5]~[10]
        prev = first_calls[idx - 1]
        current = first_calls[idx]
        assert prev == current[: len(prev)], f"第{idx + 1}轮前缀发生变化"

    # 第 12 轮检查点：摘要整体更新，前缀只断这一次
    prev_11 = first_calls[10]
    current_12 = first_calls[11]
    assert prev_11 != current_12[: len(prev_11)], "检查点轮前缀应当变化（缓存断一次）"
    s12 = next(
        str(m.get("content", ""))
        for m in current_12
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert s12 != s6 and "#1 任务1" in s12

    # 压缩事件只在第 6、12 轮各发生一次
    compression_events = [
        (t.run_id, t.detail["reason"])
        for run in repo.list_runs(session.id)[0]
        for t in repo.list_trace_events(run.id)
        if t.event == "compression"
    ]
    assert [reason for _, reason in compression_events] == ["checkpoint", "checkpoint"]

    # 第 13 轮追问：再次复用第 12 轮摘要（前缀连续命中），带工具追问结果正确
    follow = loop.run(session.id, "我的待办有什么？")
    assert follow.status == "completed"
    assert follow.tool_calls[-1].name == "todo"
    assert follow.tool_calls[-1].arguments == {"action": "list"}
    assert follow.tool_calls[-1].result["total"] == 12
    follow_first = loop._llm.calls[turns * 2]["messages"]
    assert current_12 == follow_first[: len(current_12)]


def test_long_conversation_token_budget_emergency(tmp_path):
    """轮数未到检查点（start=100），token 预算超限时应急压缩一次。"""
    turns = 8
    script = []
    for i in range(1, turns + 1):
        script += [_add_todo_response(f"任务{i}"), _answer(f"已记录任务{i}")]
    loop, repo = _make_loop(tmp_path, script, start_turns=100, interval=6, token_budget=700)
    session = _run_turns(loop, repo, turns)

    last_call = loop._llm.calls[(turns - 1) * 2]["messages"]
    summary = next(
        str(m.get("content", ""))
        for m in last_call
        if str(m.get("content", "")).startswith("[历史摘要]")
    )
    assert summary, "token 预算触发时必须有历史摘要"
    assert "#1 任务1" in summary  # 早期关键数据保留
    raw_user_contents = {
        m.get("content")
        for m in last_call
        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[历史摘要]")
    }
    assert "记待办：任务1" not in raw_user_contents  # 最旧轮已被折叠
    assert "记待办：任务8" in raw_user_contents  # 当前轮保留

    reasons = [
        t.detail["reason"]
        for run in repo.list_runs(session.id)[0]
        for t in repo.list_trace_events(run.id)
        if t.event == "compression"
    ]
    assert reasons and reasons[-1] == "budget"
