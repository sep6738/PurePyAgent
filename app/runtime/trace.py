"""Tracer：trace 事件落 SQLite + JSON lines 运行日志（敏感信息不入日志）。"""

from __future__ import annotations

import json
import logging
from pathlib import Path


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": f"{self.formatTime(record, '%Y-%m-%dT%H:%M:%S')}.{record.msecs:03.0f}Z",
            "level": record.levelname,
            "session_id": getattr(record, "session_id", None),
            "run_id": getattr(record, "run_id", None),
            "event": getattr(record, "event", record.name),
            "message": record.getMessage(),
        }
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(log_file: str | Path, level: str = "INFO") -> logging.Logger:
    path = Path(log_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("purepyagent")
    logger.setLevel(level.upper())
    logger.handlers.clear()
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(JsonLineFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger


class Tracer:
    def __init__(self, repo, logger: logging.Logger | None = None):
        self._repo = repo
        self._logger = logger or logging.getLogger("purepyagent")

    def event(
        self,
        session_id: str,
        run_id: str,
        step: str,
        event: str,
        detail: dict | None = None,
        latency_ms: int | None = None,
        tokens: int | None = None,
    ) -> None:
        detail = detail or {}
        self._repo.add_trace_event(
            session_id=session_id,
            run_id=run_id,
            step=step,
            event=event,
            detail=detail,
            latency_ms=latency_ms,
            tokens=tokens,
        )
        self._logger.info(
            "%s", json.dumps({"step": step, "event": event, **detail}, ensure_ascii=False),
            extra={"session_id": session_id, "run_id": run_id, "event": event},
        )
