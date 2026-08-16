"""M4 API 集成测试：契约、错误模型、双窗口隔离、追问、trace 回放（全程 MockLLM 离线）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.config import load_config
from app.errors import LLMError
from app.llm.mock import MockLLM
from app.main import create_app
from app.runtime.text_engine import TextProtocolEngine

TOOL_WEATHER = 'THOUGHT: 查天气\nTOOL: {"name": "weather", "args": {"city": "北京"}}'
TOOL_TODO_S1 = 'THOUGHT: 记待办\nTOOL: {"name": "todo", "args": {"action": "add", "content": "窗口1待办"}}'
TOOL_TODO_S2 = 'THOUGHT: 记待办\nTOOL: {"name": "todo", "args": {"action": "add", "content": "窗口2待办"}}'
ANSWER_WEATHER = "THOUGHT: 完成\nANSWER: 北京今天晴，25℃。"
ANSWER_S1 = "THOUGHT: 完成\nANSWER: 已记窗口1待办。"
ANSWER_S2 = "THOUGHT: 完成\nANSWER: 已记窗口2待办。"
ANSWER_S1_FOLLOW = "THOUGHT: 回顾\nANSWER: 窗口1续聊：你的待办是窗口1待办。"
ANSWER_S2_FOLLOW = "THOUGHT: 回顾\nANSWER: 窗口2续聊。"
ANSWER_HI = "THOUGHT: 打招呼\nANSWER: 你好！"


@pytest.fixture
def make_app(tmp_path):
    def factory(script, **agent_overrides):
        cfg = load_config()
        cfg = replace(
            cfg,
            storage=replace(
                cfg.storage,
                db_path=tmp_path / "api.db",
                log_file=tmp_path / "agent.log",
                log_level="INFO",
            ),
            agent=replace(cfg.agent, **agent_overrides),
        )
        return create_app(config=cfg, llm=MockLLM(script), engine=TextProtocolEngine())

    return factory


def test_healthz_and_tools(make_app):
    app = make_app([])
    client = app.test_client()

    health = client.get("/healthz").get_json()
    assert health == {"status": "ok", "provider": "deepseek", "model": "deepseek-v4-flash", "tools": 4}

    tools = client.get("/api/v1/tools").get_json()
    assert tools["total"] == 4
    names = {t["name"] for t in tools["items"]}
    assert names == {"calculator", "search", "todo", "weather"}
    for tool in tools["items"]:
        assert tool["description"] and tool["parameters"]["type"] == "object"


def test_session_crud_and_contract(make_app):
    app = make_app([])
    client = app.test_client()

    created = client.post("/api/v1/sessions", json={"title": "窗口1"})
    assert created.status_code == 201
    session = created.get_json()
    assert set(session) == {"id", "title", "status", "created_at", "updated_at", "message_count"}
    assert session["title"] == "窗口1" and session["message_count"] == 0

    got = client.get(f"/api/v1/sessions/{session['id']}")
    assert got.status_code == 200 and got.get_json()["id"] == session["id"]

    listed = client.get("/api/v1/sessions").get_json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == session["id"]

    deleted = client.delete(f"/api/v1/sessions/{session['id']}")
    assert deleted.status_code == 204 and deleted.data == b""

    missing = client.get(f"/api/v1/sessions/{session['id']}")
    assert missing.status_code == 404
    assert missing.get_json()["error"]["code"] == "SESSION_NOT_FOUND"


def test_send_message_contract_with_trace(make_app):
    app = make_app([TOOL_WEATHER, ANSWER_WEATHER])
    client = app.test_client()
    session = client.post("/api/v1/sessions", json={"title": "查天气"}).get_json()

    resp = client.post(f"/api/v1/sessions/{session['id']}/messages", json={"content": "查北京天气"})
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["status"] == "completed"
    assert body["rounds"] == 1
    assert body["error"] is None
    assert "北京今天晴" in body["final_answer"]
    assert body["tool_calls"][0]["name"] == "weather"
    assert body["tool_calls"][0]["status"] == "success"
    assert body["tool_calls"][0]["result"]["city"] == "北京"
    assert body["usage"]["total_tokens"] == 0  # MockLLM 无 usage
    assert body["duration_ms"] >= 0

    messages = client.get(f"/api/v1/sessions/{session['id']}/messages").get_json()
    assert messages["total"] == 4
    assert [m["role"] for m in messages["items"]] == ["user", "assistant", "tool", "assistant"]

    runs = client.get(f"/api/v1/sessions/{session['id']}/runs").get_json()
    assert runs["total"] == 1 and runs["items"][0]["status"] == "completed"

    detail = client.get(f"/api/v1/runs/{body['run_id']}").get_json()
    events = [t["event"] for t in detail["trace"]]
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
    assert detail["trace"][3]["detail"]["name"] == "weather"


def test_two_sessions_isolated_and_followups(make_app):
    app = make_app(
        [
            TOOL_TODO_S1,
            ANSWER_S1,
            TOOL_TODO_S2,
            ANSWER_S2,
            ANSWER_S1_FOLLOW,
            ANSWER_S2_FOLLOW,
        ]
    )
    client = app.test_client()
    s1 = client.post("/api/v1/sessions", json={"title": "窗口1"}).get_json()
    s2 = client.post("/api/v1/sessions", json={"title": "窗口2"}).get_json()

    client.post(f"/api/v1/sessions/{s1['id']}/messages", json={"content": "记待办：窗口1待办"})
    client.post(f"/api/v1/sessions/{s2['id']}/messages", json={"content": "记待办：窗口2待办"})

    todos1 = client.get(f"/api/v1/sessions/{s1['id']}/todos").get_json()
    todos2 = client.get(f"/api/v1/sessions/{s2['id']}/todos").get_json()
    assert [t["content"] for t in todos1["items"]] == ["窗口1待办"]
    assert [t["content"] for t in todos2["items"]] == ["窗口2待办"]

    # 续聊：s1 的上下文不含 s2 内容，反之亦然
    follow1 = client.post(
        f"/api/v1/sessions/{s1['id']}/messages", json={"content": "我之前的待办是什么？"}
    ).get_json()
    follow2 = client.post(
        f"/api/v1/sessions/{s2['id']}/messages", json={"content": "继续写周报"}
    ).get_json()
    assert "窗口1续聊" in follow1["final_answer"]
    assert "窗口2续聊" in follow2["final_answer"]

    llm = app.extensions["llm"]
    joined1 = "\n".join(str(m.get("content", "")) for m in llm.calls[4]["messages"])
    joined2 = "\n".join(str(m.get("content", "")) for m in llm.calls[5]["messages"])
    assert "窗口1待办" in joined1 and "窗口2待办" not in joined1
    assert "窗口2待办" in joined2 and "窗口1待办" not in joined2

    msgs1 = client.get(f"/api/v1/sessions/{s1['id']}/messages").get_json()
    msgs2 = client.get(f"/api/v1/sessions/{s2['id']}/messages").get_json()
    all1 = " ".join(m["content"] for m in msgs1["items"])
    all2 = " ".join(m["content"] for m in msgs2["items"])
    assert "窗口2待办" not in all1 and "窗口1待办" not in all2


def test_validation_and_not_found_errors(make_app):
    app = make_app([])
    client = app.test_client()

    invalid = client.post("/api/v1/sessions/missing/messages", json={"content": ""})
    assert invalid.status_code == 400
    assert invalid.get_json()["error"]["code"] == "INVALID_REQUEST"

    not_found = client.post("/api/v1/sessions/nope/messages", json={"content": "hi"})
    assert not_found.status_code == 404

    run_missing = client.get("/api/v1/runs/nope")
    assert run_missing.status_code == 404
    assert run_missing.get_json()["error"]["code"] == "RUN_NOT_FOUND"


def test_llm_error_returns_502_and_session_survives(make_app):
    app = make_app([LLMError("DeepSeek 服务挂了")])
    client = app.test_client()
    session = client.post("/api/v1/sessions").get_json()

    resp = client.post(f"/api/v1/sessions/{session['id']}/messages", json={"content": "hi"})
    assert resp.status_code == 502
    assert resp.get_json()["error"]["code"] == "LLM_ERROR"

    # session 仍可访问，run 标记 failed
    assert client.get(f"/api/v1/sessions/{session['id']}").status_code == 200
    runs = client.get(f"/api/v1/sessions/{session['id']}/runs").get_json()
    assert runs["items"][0]["status"] == "failed"


def test_max_rounds_via_api(make_app):
    app = make_app([TOOL_WEATHER, TOOL_WEATHER], max_tool_rounds_per_run=2)
    client = app.test_client()
    session = client.post("/api/v1/sessions").get_json()
    body = client.post(
        f"/api/v1/sessions/{session['id']}/messages", json={"content": "查天气"}
    ).get_json()
    assert body["status"] == "max_rounds_reached"
    assert body["rounds"] == 2
    assert body["error"] == "MAX_ROUNDS_REACHED"
    assert "步骤过多" in body["final_answer"]


def test_delete_session_cascades_via_api(make_app):
    app = make_app([ANSWER_HI])
    client = app.test_client()
    session = client.post("/api/v1/sessions").get_json()
    client.post(f"/api/v1/sessions/{session['id']}/messages", json={"content": "hi"})

    assert client.delete(f"/api/v1/sessions/{session['id']}").status_code == 204
    assert client.get(f"/api/v1/sessions/{session['id']}/messages").status_code == 404
    assert client.get(f"/api/v1/sessions/{session['id']}/todos").status_code == 404
