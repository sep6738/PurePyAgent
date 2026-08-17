"""SQLite DAO：sessions / messages / runs / tool_calls / todos / trace_events。

约定：Repo 方法对"查询单个不存在"抛领域异常；批量查询返回 (items, total)。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from app.errors import RunNotFoundError, SessionNotFoundError
from app.store.db import connect, utcnow


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _loads(raw: str | None, default):
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class SessionRecord:
    id: str
    title: str | None
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class MessageRecord:
    id: int
    session_id: str
    run_id: str | None
    seq: int
    role: str
    content: str
    name: str | None
    meta: dict = field(default_factory=dict)
    created_at: str = ""


@dataclass(frozen=True)
class RunRecord:
    id: str
    session_id: str
    user_message_id: int | None
    final_message_id: int | None
    status: str
    rounds: int
    usage: dict = field(default_factory=dict)
    error_code: str | None = None
    created_at: str = ""
    finished_at: str | None = None


@dataclass(frozen=True)
class ToolCallRecord:
    id: int
    run_id: str
    message_id: int | None
    seq: int
    name: str
    arguments: dict
    status: str
    result: dict | None
    error: str | None
    latency_ms: int | None
    created_at: str


@dataclass(frozen=True)
class TodoRecord:
    id: int
    session_id: str
    content: str
    status: str
    due_date: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class TraceEventRecord:
    id: int
    session_id: str
    run_id: str
    seq: int
    step: str
    event: str
    detail: dict
    latency_ms: int | None
    tokens: int | None
    created_at: str


class Repo:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)

    def _open(self) -> sqlite3.Connection:
        return connect(self.db_path)

    # ---------- sessions ----------

    def create_session(self, title: str | None = None) -> SessionRecord:
        now = utcnow()
        sid = uuid4().hex
        with closing(self._open()) as conn:
            conn.execute(
                "INSERT INTO sessions(id, title, status, created_at, updated_at) VALUES(?,?,?,?,?)",
                (sid, title, "active", now, now),
            )
            conn.commit()
        return SessionRecord(sid, title, "active", now, now)

    def get_session(self, session_id: str) -> SessionRecord:
        with closing(self._open()) as conn:
            row = conn.execute(
                "SELECT id, title, status, created_at, updated_at FROM sessions WHERE id=?",
                (session_id,),
            ).fetchone()
        if row is None:
            raise SessionNotFoundError(detail={"session_id": session_id})
        return SessionRecord(*row)

    def list_sessions(self, limit: int = 50, offset: int = 0) -> tuple[list[SessionRecord], int]:
        with closing(self._open()) as conn:
            total = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            rows = conn.execute(
                "SELECT id, title, status, created_at, updated_at FROM sessions "
                "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [SessionRecord(*r) for r in rows], total

    def delete_session(self, session_id: str) -> bool:
        with closing(self._open()) as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            conn.commit()
            return cur.rowcount > 0

    def touch_session(self, session_id: str) -> None:
        with closing(self._open()) as conn:
            conn.execute(
                "UPDATE sessions SET updated_at=? WHERE id=?", (utcnow(), session_id)
            )
            conn.commit()

    def set_session_title(self, session_id: str, title: str) -> None:
        with closing(self._open()) as conn:
            conn.execute(
                "UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                (title, utcnow(), session_id),
            )
            conn.commit()

    # ---------- messages ----------

    def add_message(
        self,
        session_id: str,
        run_id: str | None,
        role: str,
        content: str,
        name: str | None = None,
        meta: dict | None = None,
    ) -> MessageRecord:
        now = utcnow()
        with closing(self._open()) as conn:
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE session_id=?",
                (session_id,),
            ).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO messages(session_id, run_id, seq, role, content, name, meta_json, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (session_id, run_id, seq, role, content, name, _dumps(meta or {}), now),
            )
            conn.commit()
            mid = cur.lastrowid
        return MessageRecord(mid, session_id, run_id, seq, role, content, name, meta or {}, now)

    def get_message(self, message_id: int) -> MessageRecord:
        with closing(self._open()) as conn:
            row = conn.execute(
                "SELECT id, session_id, run_id, seq, role, content, name, meta_json, created_at "
                "FROM messages WHERE id=?",
                (message_id,),
            ).fetchone()
        if row is None:
            raise SessionNotFoundError(detail={"message_id": message_id})
        return self._msg(row)

    @staticmethod
    def _msg(row: sqlite3.Row) -> MessageRecord:
        return MessageRecord(
            id=row["id"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            seq=row["seq"],
            role=row["role"],
            content=row["content"],
            name=row["name"],
            meta=_loads(row["meta_json"], {}),
            created_at=row["created_at"],
        )

    def list_messages(
        self, session_id: str, limit: int = 10_000, offset: int = 0
    ) -> tuple[list[MessageRecord], int]:
        with closing(self._open()) as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id=?", (session_id,)
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT id, session_id, run_id, seq, role, content, name, meta_json, created_at "
                "FROM messages WHERE session_id=? ORDER BY seq ASC LIMIT ? OFFSET ?",
                (session_id, limit, offset),
            ).fetchall()
        return [self._msg(r) for r in rows], total

    def latest_summary_message(self, session_id: str) -> MessageRecord | None:
        """当前生效（最新一次压缩产生）的历史摘要消息；无压缩时返回 None。"""
        with closing(self._open()) as conn:
            row = conn.execute(
                "SELECT id, session_id, run_id, seq, role, content, name, meta_json, created_at "
                "FROM messages WHERE session_id=? AND role='summary' "
                "ORDER BY seq DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return self._msg(row) if row else None

    def delete_summary_messages(self, session_id: str) -> None:
        """压缩检查点：替换为新的冻结摘要（旧摘要删除，原始历史消息保留）。"""
        with closing(self._open()) as conn:
            conn.execute(
                "DELETE FROM messages WHERE session_id=? AND role='summary'", (session_id,)
            )
            conn.commit()

    # ---------- runs ----------

    def create_run(self, run_id: str, session_id: str) -> RunRecord:
        now = utcnow()
        with closing(self._open()) as conn:
            conn.execute(
                "INSERT INTO runs(id, session_id, status, rounds, created_at) VALUES(?,?,?,?,?)",
                (run_id, session_id, "running", 0, now),
            )
            conn.commit()
        return RunRecord(run_id, session_id, None, None, "running", 0, {}, None, now, None)

    def get_run(self, run_id: str) -> RunRecord:
        with closing(self._open()) as conn:
            row = conn.execute(
                "SELECT id, session_id, user_message_id, final_message_id, status, rounds, "
                "usage_json, error_code, created_at, finished_at FROM runs WHERE id=?",
                (run_id,),
            ).fetchone()
        if row is None:
            raise RunNotFoundError(detail={"run_id": run_id})
        return self._run(row)

    @staticmethod
    def _run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            id=row["id"],
            session_id=row["session_id"],
            user_message_id=row["user_message_id"],
            final_message_id=row["final_message_id"],
            status=row["status"],
            rounds=row["rounds"],
            usage=_loads(row["usage_json"], {}),
            error_code=row["error_code"],
            created_at=row["created_at"],
            finished_at=row["finished_at"],
        )

    def set_run_user_message(self, run_id: str, message_id: int) -> None:
        with closing(self._open()) as conn:
            conn.execute(
                "UPDATE runs SET user_message_id=? WHERE id=?", (message_id, run_id)
            )
            conn.commit()

    def finish_run(
        self,
        run_id: str,
        status: str,
        *,
        final_message_id: int | None = None,
        rounds: int | None = None,
        usage: dict | None = None,
        error_code: str | None = None,
    ) -> None:
        now = utcnow()
        with closing(self._open()) as conn:
            conn.execute(
                "UPDATE runs SET status=?, final_message_id=COALESCE(?, final_message_id), "
                "rounds=COALESCE(?, rounds), usage_json=COALESCE(?, usage_json), "
                "error_code=COALESCE(?, error_code), finished_at=? WHERE id=?",
                (status, final_message_id, rounds, _dumps(usage) if usage else None,
                 error_code, now, run_id),
            )
            conn.commit()

    def list_runs(
        self, session_id: str, limit: int = 50, offset: int = 0, desc: bool = True
    ) -> tuple[list[RunRecord], int]:
        order = "DESC" if desc else "ASC"
        with closing(self._open()) as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM runs WHERE session_id=?", (session_id,)
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT id, session_id, user_message_id, final_message_id, status, rounds, "
                f"usage_json, error_code, created_at, finished_at FROM runs "
                f"WHERE session_id=? ORDER BY created_at {order} LIMIT ? OFFSET ?",
                (session_id, limit, offset),
            ).fetchall()
        return [self._run(r) for r in rows], total

    # ---------- tool_calls ----------

    def add_tool_call(
        self,
        run_id: str,
        message_id: int | None,
        seq: int,
        name: str,
        arguments: dict,
        status: str,
        result: dict | None = None,
        error: str | None = None,
        latency_ms: int | None = None,
    ) -> ToolCallRecord:
        now = utcnow()
        with closing(self._open()) as conn:
            cur = conn.execute(
                "INSERT INTO tool_calls(run_id, message_id, seq, name, arguments_json, status, "
                "result_json, error, latency_ms, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    message_id,
                    seq,
                    name,
                    _dumps(arguments),
                    status,
                    _dumps(result) if result is not None else None,
                    error,
                    latency_ms,
                    now,
                ),
            )
            conn.commit()
            tid = cur.lastrowid
        return ToolCallRecord(
            tid, run_id, message_id, seq, name, arguments, status, result, error, latency_ms, now
        )

    @staticmethod
    def _tool_call(row: sqlite3.Row) -> ToolCallRecord:
        return ToolCallRecord(
            id=row["id"],
            run_id=row["run_id"],
            message_id=row["message_id"],
            seq=row["seq"],
            name=row["name"],
            arguments=_loads(row["arguments_json"], {}),
            status=row["status"],
            result=_loads(row["result_json"], None),
            error=row["error"],
            latency_ms=row["latency_ms"],
            created_at=row["created_at"],
        )

    def list_tool_calls(self, run_id: str) -> list[ToolCallRecord]:
        with closing(self._open()) as conn:
            rows = conn.execute(
                "SELECT id, run_id, message_id, seq, name, arguments_json, status, result_json, "
                "error, latency_ms, created_at FROM tool_calls WHERE run_id=? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
        return [self._tool_call(r) for r in rows]

    # ---------- todos ----------

    def add_todo(self, session_id: str, content: str, due_date: str | None = None) -> TodoRecord:
        now = utcnow()
        with closing(self._open()) as conn:
            cur = conn.execute(
                "INSERT INTO todos(session_id, content, status, due_date, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (session_id, content, "pending", due_date, now, now),
            )
            conn.commit()
            tid = cur.lastrowid
        return TodoRecord(tid, session_id, content, "pending", due_date, now, now)

    @staticmethod
    def _todo(row: sqlite3.Row) -> TodoRecord:
        return TodoRecord(
            id=row["id"],
            session_id=row["session_id"],
            content=row["content"],
            status=row["status"],
            due_date=row["due_date"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_todos(self, session_id: str, status: str | None = None) -> list[TodoRecord]:
        with closing(self._open()) as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT id, session_id, content, status, due_date, created_at, updated_at "
                    "FROM todos WHERE session_id=? ORDER BY id ASC",
                    (session_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, session_id, content, status, due_date, created_at, updated_at "
                    "FROM todos WHERE session_id=? AND status=? ORDER BY id ASC",
                    (session_id, status),
                ).fetchall()
        return [self._todo(r) for r in rows]

    def get_todo(self, session_id: str, todo_id: int) -> TodoRecord | None:
        with closing(self._open()) as conn:
            row = conn.execute(
                "SELECT id, session_id, content, status, due_date, created_at, updated_at "
                "FROM todos WHERE session_id=? AND id=?",
                (session_id, todo_id),
            ).fetchone()
        return self._todo(row) if row else None

    def update_todo(self, session_id: str, todo_id: int, fields: dict) -> TodoRecord | None:
        allowed = {"content", "status", "due_date"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_todo(session_id, todo_id)
        updates["updated_at"] = utcnow()
        assignments = ", ".join(f"{k}=?" for k in updates)
        with closing(self._open()) as conn:
            cur = conn.execute(
                f"UPDATE todos SET {assignments} WHERE session_id=? AND id=?",
                (*updates.values(), session_id, todo_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
        return self.get_todo(session_id, todo_id)

    def delete_todo(self, session_id: str, todo_id: int) -> bool:
        with closing(self._open()) as conn:
            cur = conn.execute(
                "DELETE FROM todos WHERE session_id=? AND id=?", (session_id, todo_id)
            )
            conn.commit()
            return cur.rowcount > 0

    # ---------- trace_events ----------

    def add_trace_event(
        self,
        session_id: str,
        run_id: str,
        step: str,
        event: str,
        detail: dict,
        latency_ms: int | None = None,
        tokens: int | None = None,
    ) -> TraceEventRecord:
        now = utcnow()
        with closing(self._open()) as conn:
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM trace_events WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            cur = conn.execute(
                "INSERT INTO trace_events(session_id, run_id, seq, step, event, detail_json, "
                "latency_ms, tokens, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (session_id, run_id, seq, step, event, _dumps(detail), latency_ms, tokens, now),
            )
            conn.commit()
            tid = cur.lastrowid
        return TraceEventRecord(
            tid, session_id, run_id, seq, step, event, detail, latency_ms, tokens, now
        )

    @staticmethod
    def _trace(row: sqlite3.Row) -> TraceEventRecord:
        return TraceEventRecord(
            id=row["id"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            seq=row["seq"],
            step=row["step"],
            event=row["event"],
            detail=_loads(row["detail_json"], {}),
            latency_ms=row["latency_ms"],
            tokens=row["tokens"],
            created_at=row["created_at"],
        )

    def list_trace_events(self, run_id: str) -> list[TraceEventRecord]:
        with closing(self._open()) as conn:
            rows = conn.execute(
                "SELECT id, session_id, run_id, seq, step, event, detail_json, latency_ms, "
                "tokens, created_at FROM trace_events WHERE run_id=? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
        return [self._trace(r) for r in rows]
