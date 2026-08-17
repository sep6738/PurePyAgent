"""M0 冒烟测试：应用可创建、健康检查可访问、默认配置为 DeepSeek。"""

from app.config import load_config
from app.main import create_app


def test_healthz_default_provider_deepseek():
    app = create_app()
    client = app.test_client()
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "ok"
    assert body["provider"] == "deepseek"
    assert body["model"] == "deepseek-v4-flash"


def test_config_defaults():
    cfg = load_config()
    assert cfg.server.port == 8000
    assert cfg.llm.provider == "deepseek"
    assert cfg.llm.deepseek_model == "deepseek-v4-flash"
    assert cfg.agent.max_tool_rounds_per_run == 5
    assert cfg.agent.context_compress_start_turns == 6
    assert cfg.agent.context_compress_interval == 6
    assert cfg.agent.context_token_budget == 8000
