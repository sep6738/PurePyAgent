"""T11 异常路径补充：LLM 超时经 API 返回 504 且 run 置 failed。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.config import load_config
from app.errors import LLMTimeoutError
from app.llm.mock import MockLLM
from app.main import create_app


def test_llm_timeout_returns_504(tmp_path):
    cfg = replace(
        load_config(),
        storage=replace(load_config().storage, db_path=tmp_path / "t.db", log_file=tmp_path / "a.log"),
    )
    app = create_app(config=cfg, llm=MockLLM([LLMTimeoutError("超时了")]))
    client = app.test_client()
    session = client.post("/api/v1/sessions").get_json()

    resp = client.post(f"/api/v1/sessions/{session['id']}/messages", json={"content": "hi"})
    assert resp.status_code == 504
    assert resp.get_json()["error"]["code"] == "LLM_TIMEOUT"

    runs = client.get(f"/api/v1/sessions/{session['id']}/runs").get_json()
    assert runs["items"][0]["status"] == "failed"
