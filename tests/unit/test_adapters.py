"""T14/T15 适配器与配置测试：provider 注册表、MockTransport 请求/响应、重试、env 覆盖。"""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from app.config import load_config
from app.errors import ConfigError, LLMError
from app.llm.adapters import DeepSeekAdapter, OpenAICompatibleAdapter, build_adapter

SAMPLE_RESPONSE = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 0,
    "model": "deepseek-v4-flash",
    "choices": [
        {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": 'THOUGHT: ok\nANSWER: 你好',
                "reasoning_content": "思考中",
            },
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


def _transport(responses):
    def handler(request: httpx.Request) -> httpx.Response:
        status, body = responses.pop(0)
        return httpx.Response(status, json=body, request=request)

    return httpx.MockTransport(handler)


def test_deepseek_adapter_request_and_parse():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json=SAMPLE_RESPONSE, request=request)

    adapter = DeepSeekAdapter(
        api_key="sk-test",
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com/v1",
        transport=httpx.MockTransport(handler),
    )
    resp = adapter.chat([{"role": "user", "content": "hi"}], temperature=0)
    assert resp.content == "THOUGHT: ok\nANSWER: 你好"
    assert resp.reasoning == "思考中"
    assert resp.finish_reason == "stop"
    assert resp.usage.total_tokens == 15
    assert seen["url"].endswith("/chat/completions")
    assert seen["headers"]["authorization"] == "Bearer sk-test"
    assert seen["payload"]["model"] == "deepseek-v4-flash"
    assert "tools" not in seen["payload"]
    adapter.close()


def test_adapter_retry_then_success():
    responses = [(500, {"error": "busy"}), (200, SAMPLE_RESPONSE)]
    adapter = OpenAICompatibleAdapter(
        "https://api.openai.com/v1", "sk-test", "gpt-test", transport=_transport(responses)
    )
    resp = adapter.chat([{"role": "user", "content": "hi"}])
    assert resp.content  # 第二次成功
    adapter.close()


def test_adapter_400_raises():
    adapter = OpenAICompatibleAdapter(
        "https://api.openai.com/v1",
        "sk-bad",
        "gpt-test",
        transport=_transport([(401, {"error": "unauthorized"})]),
    )
    with pytest.raises(LLMError) as exc:
        adapter.chat([{"role": "user", "content": "hi"}])
    assert "401" in exc.value.message
    adapter.close()


def test_adapter_5xx_always_fails_after_retry():
    adapter = OpenAICompatibleAdapter(
        "https://api.openai.com/v1",
        "sk-test",
        "gpt-test",
        transport=_transport([(500, {}), (500, {})]),
    )
    with pytest.raises(LLMError):
        adapter.chat([{"role": "user", "content": "hi"}])
    adapter.close()


def test_build_adapter_deepseek_default(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    cfg = load_config().llm
    adapter = build_adapter(cfg)
    assert isinstance(adapter, DeepSeekAdapter)
    assert adapter.model == "deepseek-v4-flash"
    assert adapter.base_url == "https://api.deepseek.com/v1"
    adapter.close()


def test_build_adapter_missing_deepseek_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = load_config().llm
    with pytest.raises(ConfigError):
        build_adapter(cfg)


def test_build_adapter_openai_and_custom(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-o")
    cfg = replace(load_config().llm, provider="openai")
    adapter = build_adapter(cfg)
    assert isinstance(adapter, OpenAICompatibleAdapter)
    adapter.close()

    cfg = replace(
        load_config().llm,
        provider="custom",
        custom_base_url="http://localhost:11434/v1",
        custom_model="qwen",
        custom_api_key="none",
    )
    adapter = build_adapter(cfg)
    assert adapter.model == "qwen"
    adapter.close()


def test_config_env_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_PORT", "9000")
    monkeypatch.setenv("MAX_TOOL_ROUNDS_PER_RUN", "3")
    monkeypatch.setenv("CONTEXT_COMPRESS_START_TURNS", "4")
    monkeypatch.setenv("CONTEXT_COMPRESS_INTERVAL", "8")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "x.db"))
    cfg = load_config()
    assert cfg.server.port == 9000
    assert cfg.agent.max_tool_rounds_per_run == 3
    assert cfg.agent.context_compress_start_turns == 4
    assert cfg.agent.context_compress_interval == 8
    assert cfg.storage.db_path == tmp_path / "x.db"
