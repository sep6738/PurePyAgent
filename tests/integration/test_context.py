"""T10/T12：确定性压缩（窗口/预算触发、关键数据不丢）、长结果截断、trace/日志。"""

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


def test_compression_window_keeps_key_todo_data(tmp_path):
    init_db(tmp_path / "c.db")
    repo = Repo(tmp_path / "c.db")
    session = repo.create_session("压缩测试")
    for idx, (run_id, user) in enumerate(
        [("r1", "第一问：查天气"), ("r2", "第二问：算 1+1"), ("r3", "第三问：查天气"), ("r4", "第四问：记待办")]
    ):
        _add_history_run(repo, session.id, run_id, user, "weather", "晴 25℃", f"回复{idx + 1}")
    todo = repo.add_todo(session.id, "买牛奶")

    cfg = _cfg({"context_keep_turns": 2, "context_token_budget": 1_000_000})
    builder = ContextBuilder(repo, cfg, TextProtocolEngine())
    payload = builder.build(session.id, [], run_id="r4")

    assert payload.compressed is True
    assert payload.messages[0]["role"] == "system"
    summary = payload.messages[1]["content"]
    assert summary.startswith("[历史摘要]")
    assert "[关键数据]" in summary
    assert f"#{todo.id} 买牛奶" in summary  # 压缩后追问不丢 todo_id
    assert "第一问" in summary  # 旧轮进摘要

    kept_contents = {m.get("content", "") for m in payload.messages[2:]}
    assert "第三问：查天气" in kept_contents  # 最近 2 轮完整保留
    assert "第四问：记待办" in kept_contents
    assert "第一问：查天气" not in kept_contents  # 旧轮不重复出现
    assert "第二问：算 1+1" not in kept_contents

    full = [{"role": "system", "content": builder._engine.system_prompt([])}] + [
        builder._engine.map_message(m) for m in repo.list_messages(session.id)[0]
    ]
    assert payload.estimated_tokens < estimate_tokens(full)


def test_compression_triggered_by_token_budget(tmp_path):
    init_db(tmp_path / "c.db")
    repo = Repo(tmp_path / "c.db")
    session = repo.create_session()
    for idx in range(3):
        _add_history_run(
            repo, session.id, f"r{idx + 1}", f"第{idx + 1}个普通问题", "weather", "晴", "好的"
        )

    cfg = _cfg({"context_keep_turns": 10, "context_token_budget": 100})
    payload = ContextBuilder(repo, cfg, TextProtocolEngine()).build(session.id, [], run_id="r3")
    assert payload.compressed is True
    assert "[历史摘要]" in payload.messages[1]["content"]
    # 最旧的轮次被折叠，最近一轮保留
    assert "第3个普通问题" in {m.get("content") for m in payload.messages}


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
    cfg = _cfg({"context_keep_turns": 1})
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
