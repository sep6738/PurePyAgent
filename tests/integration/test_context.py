"""T10/T12：检查点压缩（冻结摘要/前缀缓存友好/预算应急/关键数据不丢）、截断、trace/日志。"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import ClassVar

from app.config import load_config
from app.llm.mock import MockLLM
from app.runtime.context import ContextBuilder, estimate_tokens
from app.runtime.loop import AgentLoop
from app.runtime.registry import ToolRegistry
from app.runtime.text_engine import TextProtocolEngine
from app.runtime.trace import Tracer, setup_logging
from app.store.db import init_db
from app.store.repo import Repo
from app.tools.base import Tool, ToolResult
from app.tools.todo import TodoTool


class _HugeTool(Tool):
    name = "huge"
    description = "返回超长结果"
    parameters: ClassVar[dict] = {"type": "object", "properties": {}}

    def execute(self, args, ctx):
        return ToolResult.success({"blob": "x" * 500})


def _cfg(agent_overrides):
    cfg = load_config()
    return replace(cfg, agent=replace(cfg.agent, **agent_overrides))


def _add_history_run(repo, sid, run_id, user, tool_name, tool_text, answer):
    repo.create_run(run_id, sid)
    um = repo.add_message(sid, run_id, "user", user)
    repo.set_run_user_message(run_id, um.id)
    repo.add_message(
        sid,
        run_id,
        "assistant",
        f'THOUGHT: 调用{tool_name}\nTOOL: {{"name": "{tool_name}", "args": {{}}}}',
        meta={"decision_type": "tool_request", "tool_request": {"name": tool_name, "args": {}}},
    )
    repo.add_message(sid, run_id, "tool", tool_text, name=tool_name, meta={"tool_result": {"ok": True}})
    am = repo.add_message(
        sid, run_id, "assistant", f"THOUGHT: 完成\nANSWER: {answer}", meta={"decision_type": "answer"}
    )
    repo.finish_run(run_id, "completed", final_message_id=am.id, rounds=1)
    return am


def test_checkpoint_compression_freezes_summary_and_keeps_prefix(tmp_path):
    """第 6 轮压缩一次；第 7 轮复用同一冻结摘要，前缀与第 6 轮完全一致（缓存可连续命中）。"""
    init_db(tmp_path / "c.db")
    repo = Repo(tmp_path / "c.db")
    session = repo.create_session("压缩测试")
    for idx in range(1, 7):
        _add_history_run(
            repo,
            session.id,
            f"r{idx}",
            f"第{idx}问",
            "weather" if idx % 2 else "calculator",
            "晴 25℃" if idx % 2 else "7",
            f"回复{idx}",
        )
    todo = repo.add_todo(session.id, "买牛奶")

    cfg = _cfg(
        {
            "context_compress_start_turns": 6,
            "context_compress_interval": 6,
            "context_token_budget": 1_000_000,
        }
    )
    builder = ContextBuilder(repo, cfg, TextProtocolEngine())

    # 第 6 轮：检查点压缩（摘要覆盖 1~5 轮，第 6 轮原文保留）
    p6 = builder.build(session.id, [], run_id="r6")
    assert p6.compressed is True
    assert p6.messages[0]["role"] == "system"
    summary6 = p6.messages[1]["content"]
    assert summary6.startswith("[历史摘要]")
    assert "[动态数据]" in summary6
    assert f"#{todo.id} 买牛奶" in summary6  # 关键数据保留 todo_id
    # 易变数据在消息末尾：待办行必须位于稳定摘要行之后
    assert summary6.index("待办") > summary6.index("用户:")
    raw6 = {m.get("content", "") for m in p6.messages[2:]}
    assert "第6问" in raw6
    assert "第1问" not in raw6

    # 第 7 轮：非检查点，复用冻结摘要；前缀 = 第 6 轮完整上下文 + 追加新轮
    _add_history_run(repo, session.id, "r7", "第7问", "weather", "晴 25℃", "回复7")
    p7 = builder.build(session.id, [], run_id="r7")
    assert p7.compressed is True
    assert p7.messages[1]["content"] == summary6  # 摘要完全冻结
    assert p6.messages == p7.messages[: len(p6.messages)]  # 前缀逐 token 不变
    assert "第7问" in {m.get("content", "") for m in p7.messages}

    # 全量上下文估算高于压缩后
    full = [{"role": "system", "content": builder._engine.system_prompt([])}] + [
        builder._engine.map_message(m) for m in repo.list_messages(session.id)[0]
    ]
    assert p7.estimated_tokens < estimate_tokens(full)

    # 只有一个生效的摘要行（旧摘要被替换而非追加）
    summaries = [m for m in repo.list_messages(session.id)[0] if m.role == "summary"]
    assert len(summaries) == 1


def test_compression_triggered_by_token_budget(tmp_path):
    """轮数未到检查点时，token 预算超限做应急压缩（安全兜底，允许断一次缓存）。"""
    init_db(tmp_path / "c.db")
    repo = Repo(tmp_path / "c.db")
    session = repo.create_session()
    for idx in range(3):
        _add_history_run(
            repo, session.id, f"r{idx + 1}", f"第{idx + 1}个普通问题", "weather", "晴", "好的"
        )

    cfg = _cfg(
        {
            "context_compress_start_turns": 100,
            "context_compress_interval": 6,
            "context_token_budget": 100,
        }
    )
    payload = ContextBuilder(repo, cfg, TextProtocolEngine()).build(session.id, [], run_id="r3")
    assert payload.compressed is True
    summary = payload.messages[1]["content"]
    assert summary.startswith("[历史摘要]")
    assert "第1个普通问题" in summary  # 最旧轮折叠进摘要
    raw_contents = {m.get("content") for m in payload.messages[2:]}
    assert "第3个普通问题" in raw_contents  # 当前轮保留
    summary_row = repo.latest_summary_message(session.id)
    assert summary_row.meta["reason"] == "budget"


def test_tool_result_truncation(tmp_path):
    init_db(tmp_path / "c.db")
    repo = Repo(tmp_path / "c.db")
    registry = ToolRegistry()
    registry.register(_HugeTool())
    cfg = _cfg({"tool_result_max_chars": 50})
    loop = AgentLoop(
        repo,
        registry,
        MockLLM(
            [
                'THOUGHT: 取大结果\nTOOL: {"name": "huge", "args": {}}',
                "THOUGHT: 完成\nANSWER: 结果很大已截断",
            ]
        ),
        TextProtocolEngine(),
        cfg,
    )
    session = repo.create_session()
    result = loop.run(session.id, "取大结果")

    assert result.status == "completed"
    tool_msg = next(m for m in repo.list_messages(session.id)[0] if m.role == "tool")
    assert len(tool_msg.content) <= 50 + len("\n...（已截断）")
    assert tool_msg.meta["truncated"] is True


def test_compression_trace_event(tmp_path):
    init_db(tmp_path / "c.db")
    repo = Repo(tmp_path / "c.db")
    session = repo.create_session()
    _add_history_run(repo, session.id, "old1", "旧问题", "weather", "晴", "旧回复")

    registry = ToolRegistry()
    registry.register(TodoTool())
    cfg = _cfg({"context_compress_start_turns": 2, "context_compress_interval": 100})
    loop = AgentLoop(
        repo,
        registry,
        MockLLM(["THOUGHT: 直接答\nANSWER: 新回复"]),
        TextProtocolEngine(),
        cfg,
        tracer=Tracer(repo, logging.getLogger("test-compress")),
    )
    result = loop.run(session.id, "新问题")
    events = [t.event for t in repo.list_trace_events(result.run_id)]
    assert "compression" in events
    assert events.index("compression") < events.index("llm_request")


def test_json_line_logging(tmp_path):
    log_file = tmp_path / "agent.log"
    logger = setup_logging(log_file, "INFO")
    init_db(tmp_path / "c.db")
    repo = Repo(tmp_path / "c.db")
    tracer = Tracer(repo, logger)
    tracer.event("s1", "r1", "llm_decision", "llm_request", {"estimated_tokens": 12})

    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["session_id"] == "s1"
    assert entry["run_id"] == "r1"
    assert entry["event"] == "llm_request"
    assert entry["level"] == "INFO"
