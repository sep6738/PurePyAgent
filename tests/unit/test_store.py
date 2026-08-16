"""M1 存储层与会话管理测试：CRUD、隔离、级联删除、持久化、trace/todo 作用域。"""

from __future__ import annotations

import pytest

from app.errors import RunNotFoundError, SessionNotFoundError
from app.runtime.session import SessionManager
from app.store.db import init_db
from app.store.repo import Repo


@pytest.fixture
def repo(tmp_path):
    db = tmp_path / "test.db"
    init_db(db)
    return Repo(db)


def test_session_crud_and_persistence(repo, tmp_path):
    s = repo.create_session("窗口1")
    assert s.title == "窗口1"
    got = repo.get_session(s.id)
    assert got.id == s.id and got.status == "active"

    # 重新打开同一文件：持久化生效
    repo2 = Repo(tmp_path / "test.db")
    assert repo2.get_session(s.id).title == "窗口1"

    items, total = repo.list_sessions()
    assert total == 1 and items[0].id == s.id


def test_get_missing_session_raises(repo):
    with pytest.raises(SessionNotFoundError) as exc:
        repo.get_session("nope")
    assert exc.value.code == "SESSION_NOT_FOUND"


def test_messages_seq_and_order(repo):
    s = repo.create_session()
    m1 = repo.add_message(s.id, None, "user", "第一条")
    m2 = repo.add_message(s.id, None, "assistant", "第二条")
    m3 = repo.add_message(s.id, None, "tool", "结果", name="weather")
    assert [m1.seq, m2.seq, m3.seq] == [1, 2, 3]
    items, total = repo.list_messages(s.id)
    assert total == 3
    assert [m.content for m in items] == ["第一条", "第二条", "结果"]
    assert items[2].name == "weather"
    assert repo.get_message(m2.id).role == "assistant"


def test_session_isolation(repo):
    s1 = repo.create_session("窗口1")
    s2 = repo.create_session("窗口2")
    repo.add_message(s1.id, None, "user", "s1 消息")
    repo.add_message(s2.id, None, "user", "s2 消息")
    repo.add_todo(s1.id, "买牛奶")
    repo.add_todo(s2.id, "写周报")

    msgs1, _ = repo.list_messages(s1.id)
    msgs2, _ = repo.list_messages(s2.id)
    assert [m.content for m in msgs1] == ["s1 消息"]
    assert [m.content for m in msgs2] == ["s2 消息"]
    assert [t.content for t in repo.list_todos(s1.id)] == ["买牛奶"]
    assert [t.content for t in repo.list_todos(s2.id)] == ["写周报"]


def test_delete_session_cascades(repo):
    s = repo.create_session()
    m = repo.add_message(s.id, None, "user", "hi")
    run = repo.create_run("run1", s.id)
    repo.add_tool_call("run1", m.id, 1, "weather", {"city": "北京"}, "success", {"ok": True})
    repo.add_todo(s.id, "买牛奶")
    repo.add_trace_event(s.id, "run1", "llm_decision", "llm_request", {})
    repo.set_run_user_message("run1", m.id)

    assert repo.delete_session(s.id) is True
    with pytest.raises(SessionNotFoundError):
        repo.get_session(s.id)
    assert repo.list_messages(s.id)[1] == 0
    assert repo.list_todos(s.id) == []
    with pytest.raises(RunNotFoundError):
        repo.get_run("run1")


def test_run_lifecycle(repo):
    s = repo.create_session()
    m = repo.add_message(s.id, None, "user", "hi")
    run = repo.create_run("run1", s.id)
    assert run.status == "running"
    repo.set_run_user_message("run1", m.id)
    repo.finish_run(
        "run1",
        "completed",
        final_message_id=m.id,
        rounds=2,
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )
    got = repo.get_run("run1")
    assert got.status == "completed"
    assert got.user_message_id == m.id
    assert got.final_message_id == m.id
    assert got.rounds == 2
    assert got.usage["total_tokens"] == 15
    assert got.finished_at

    runs, total = repo.list_runs(s.id)
    assert total == 1 and runs[0].id == "run1"
    with pytest.raises(RunNotFoundError):
        repo.get_run("nope")


def test_tool_calls_and_trace_ordering(repo):
    s = repo.create_session()
    run = repo.create_run("run1", s.id)
    c1 = repo.add_tool_call("run1", None, 1, "weather", {"city": "北京"}, "success", {"ok": True})
    c2 = repo.add_tool_call("run1", None, 2, "todo", {"action": "add"}, "error", error="缺参数")
    calls = repo.list_tool_calls("run1")
    assert [c.seq for c in calls] == [1, 2]
    assert calls[0].result == {"ok": True}
    assert calls[1].error == "缺参数"

    repo.add_trace_event(s.id, "run1", "llm_decision", "llm_request", {"a": 1})
    repo.add_trace_event(s.id, "run1", "tool_execute", "tool_result", {"a": 2}, latency_ms=3)
    trace = repo.list_trace_events("run1")
    assert [t.seq for t in trace] == [1, 2]
    assert trace[1].latency_ms == 3
    assert c1.id == calls[0].id


def test_todo_scoped_update_delete(repo):
    s1 = repo.create_session()
    s2 = repo.create_session()
    t = repo.add_todo(s1.id, "买牛奶", due_date="2026-01-01")

    # 跨 session 不可见
    assert repo.get_todo(s2.id, t.id) is None
    assert repo.update_todo(s2.id, t.id, {"status": "done"}) is None

    updated = repo.update_todo(s1.id, t.id, {"content": "买牛奶和面包", "due_date": "2026-01-02"})
    assert updated.content == "买牛奶和面包"
    assert updated.due_date == "2026-01-02"

    done = repo.update_todo(s1.id, t.id, {"status": "done"})
    assert done.status == "done"
    assert [x.status for x in repo.list_todos(s1.id, status="done")] == ["done"]

    assert repo.delete_todo(s1.id, t.id) is True
    assert repo.get_todo(s1.id, t.id) is None


def test_session_manager_lock_and_delete(repo):
    mgr = SessionManager(repo)
    s = mgr.create("窗口")
    with mgr.locked(s.id):
        assert mgr.get(s.id).title == "窗口"
    assert mgr.delete(s.id) is True
    with pytest.raises(SessionNotFoundError):
        mgr.get(s.id)
