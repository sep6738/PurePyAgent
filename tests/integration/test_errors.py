"""T11 异常路径补充：LLM 超时经 API 返回 504 且 run 置 failed。"""

from __future__ import annotations

from dataclasses import replace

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


def test_missing_deepseek_key_returns_500(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = replace(
        load_config(),
        storage=replace(load_config().storage, db_path=tmp_path / "t.db", log_file=tmp_path / "a.log"),
    )
    app = create_app(config=cfg)  # 未注入 MockLLM：走真实适配器构建
    client = app.test_client()
    session = client.post("/api/v1/sessions").get_json()

    resp = client.post(f"/api/v1/sessions/{session['id']}/messages", json={"content": "hi"})
    assert resp.status_code == 500
    body = resp.get_json()
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert "DEEPSEEK_API_KEY" in body["error"]["message"]


def test_http_exception_keeps_status(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = replace(
        load_config(),
        storage=replace(load_config().storage, db_path=tmp_path / "t.db", log_file=tmp_path / "a.log"),
    )
    app = create_app(config=cfg, llm=MockLLM([]))
    client = app.test_client()

    resp = client.get("/api/v1/nope")
    assert resp.status_code == 404

    session = client.post("/api/v1/sessions").get_json()
    assert session["id"]
    method_error = client.post("/api/v1/tools")  # /tools 只允许 GET
    assert method_error.status_code == 405
