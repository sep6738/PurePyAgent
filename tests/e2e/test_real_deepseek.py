"""真实 DeepSeek e2e 场景测试（离线测试之外的补充验证）。

运行方式（需要真实 key，不写入任何文件）：
    Windows PowerShell:  $env:DEEPSEEK_API_KEY="sk-xxx"
    uv run pytest -m e2e -v

场景覆盖：
- E1 多工具链：calculator + weather + todo 一次任务连续调用
- E2 纯对话追问：多轮记忆（"我叫什么名字？"）
- E3 带工具追问：把刚才记的待办改成新内容（依赖 todo_id 回传）
- E4 双窗口隔离：两个 session 的待办互不可见，续聊只看到本窗口内容
- E5 search 工具真实调用（mock 知识库检索）
"""

from __future__ import annotations

import os
from dataclasses import replace

import pytest

from app.config import load_config
from app.main import create_app

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not os.environ.get("DEEPSEEK_API_KEY"),
        reason="未设置 DEEPSEEK_API_KEY，跳过真实 DeepSeek e2e",
    ),
]


@pytest.fixture
def client(tmp_path):
    cfg = replace(
        load_config(),
        storage=replace(
            load_config().storage,
            db_path=tmp_path / "e2e.db",
            log_file=tmp_path / "e2e.log",
            log_level="INFO",
        ),
    )
    app = create_app(config=cfg)  # 走真实 DeepSeek 适配器（LLM_PROVIDER=deepseek 默认）
    return app.test_client()


def _create_session(client, title="e2e"):
    resp = client.post("/api/v1/sessions", json={"title": title})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["id"]


def _send(client, session_id, content):
    resp = client.post(
        f"/api/v1/sessions/{session_id}/messages", json={"content": content}
    )
    assert resp.status_code == 201, f"HTTP {resp.status_code}: {resp.get_json()}"
    return resp.get_json()


def _names(body) -> set[str]:
    return {call["name"] for call in body.get("tool_calls", [])}


def _todos(client, session_id) -> list[dict]:
    body = client.get(f"/api/v1/sessions/{session_id}/todos").get_json()
    return body["items"]


def test_e1_multi_tool_chain(client):
    sid = _create_session(client, "E1 多工具链")
    body = _send(
        client,
        sid,
        "请依次完成三件事：1) 用计算器计算 1+2*3；2) 查询北京天气；3) 把「买牛奶」记到待办。",
    )
    assert body["status"] == "completed", body
    assert {"calculator", "weather", "todo"} <= _names(body), body["tool_calls"]

    calculator = next(c for c in body["tool_calls"] if c["name"] == "calculator")
    assert calculator["status"] == "success"
    assert calculator["result"]["result"] == 7

    todos = _todos(client, sid)
    assert todos and any("牛奶" in t["content"] for t in todos), todos
    assert "牛奶" in body["final_answer"] or "待办" in body["final_answer"]


def test_e2_pure_dialogue_memory_followup(client):
    sid = _create_session(client, "E2 对话记忆")
    _send(client, sid, "你好，我的名字是小明，请记住。")
    follow = _send(client, sid, "我叫什么名字？")
    assert follow["status"] == "completed"
    assert "小明" in follow["final_answer"], follow["final_answer"]


def test_e3_tool_followup_updates_existing_todo(client):
    sid = _create_session(client, "E3 带工具追问")
    _send(client, sid, "帮我记一个待办：买牛奶")
    before = _todos(client, sid)
    assert before and any("牛奶" in t["content"] for t in before)

    follow = _send(client, sid, "把刚才那个待办改成「买两瓶牛奶」。")
    assert follow["status"] == "completed", follow

    after = _todos(client, sid)
    assert len(after) == 1, after
    assert "两瓶牛奶" in after[0]["content"], after


def test_e4_two_sessions_isolated_with_followup(client):
    s1 = _create_session(client, "窗口1：写周报")
    s2 = _create_session(client, "窗口2：买牛奶")

    _send(client, s1, "查询北京天气，并把「写周报」记到待办。")
    _send(client, s2, "把「买牛奶」记到待办。")

    todos1 = [t["content"] for t in _todos(client, s1)]
    todos2 = [t["content"] for t in _todos(client, s2)]
    assert any("周报" in c for c in todos1)
    assert any("牛奶" in c for c in todos2)
    assert not any("牛奶" in c for c in todos1)
    assert not any("周报" in c for c in todos2)

    follow = _send(client, s1, "我有哪些待办？")
    assert "周报" in follow["final_answer"], follow["final_answer"]
    assert "牛奶" not in follow["final_answer"], follow["final_answer"]


def test_e5_search_tool_real_call(client):
    sid = _create_session(client, "E5 search 检索")
    body = _send(client, sid, "请先用 search 工具查周报模板，再告诉我模板里要写哪些内容。")
    assert body["status"] == "completed", body
    assert "search" in _names(body), body["tool_calls"]
    assert "周报" in body["final_answer"], body["final_answer"]


def test_e6_long_conversation_compression_real(tmp_path):
    """真实长对话：6 轮记待办 + 追问，第 6 轮检查点压缩后仍能记住最早的任务。"""
    cfg = replace(
        load_config(),
        storage=replace(
            load_config().storage,
            db_path=tmp_path / "e2e-long.db",
            log_file=tmp_path / "e2e-long.log",
        ),
    )
    app = create_app(config=cfg)
    client = app.test_client()
    sid = _create_session(client, "E6 长对话压缩")

    last_body = None
    for i in range(1, 7):
        last_body = _send(client, sid, f"帮我记一个待办：任务{i}")
        assert last_body["status"] == "completed", f"第{i}轮失败: {last_body}"

    todos = _todos(client, sid)
    contents = [t["content"] for t in todos]
    assert len(todos) >= 6, todos
    for i in range(1, 7):
        assert f"任务{i}" in contents, f"任务{i} 缺失: {contents}"

    follow = _send(client, sid, "我最开始记的待办是什么？")
    assert follow["status"] == "completed", follow
    assert "任务1" in follow["final_answer"], follow["final_answer"]

    # 第 6 轮（检查点轮）应发生压缩，且压缩后 token 下降
    trace = client.get(f"/api/v1/runs/{last_body['run_id']}").get_json()["trace"]
    compression_events = [t for t in trace if t["event"] == "compression"]
    assert compression_events, "第 6 轮检查点应触发上下文压缩"
    assert compression_events[0]["detail"]["reason"] == "checkpoint"
    assert compression_events[0]["detail"]["before_tokens"] > compression_events[0]["detail"]["after_tokens"]
