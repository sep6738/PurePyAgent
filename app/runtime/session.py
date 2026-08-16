"""SessionManager：单用户、多窗口（session）生命周期与 per-session 写锁。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock

from app.store.repo import Repo, SessionRecord


class SessionManager:
    def __init__(self, repo: Repo):
        self._repo = repo
        self._locks: dict[str, Lock] = {}
        self._locks_guard = Lock()

    def create(self, title: str | None = None) -> SessionRecord:
        return self._repo.create_session(title)

    def get(self, session_id: str) -> SessionRecord:
        return self._repo.get_session(session_id)

    def list(self, limit: int = 50, offset: int = 0) -> tuple[list[SessionRecord], int]:
        return self._repo.list_sessions(limit, offset)

    def delete(self, session_id: str) -> bool:
        with self.locked(session_id):
            return self._repo.delete_session(session_id)

    def touch(self, session_id: str) -> None:
        self._repo.touch_session(session_id)

    def _lock_for(self, session_id: str) -> Lock:
        with self._locks_guard:
            return self._locks.setdefault(session_id, Lock())

    @contextmanager
    def locked(self, session_id: str) -> Iterator[None]:
        """同一 session 的写操作串行化；不同 session 互不阻塞。"""
        lock = self._lock_for(session_id)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
