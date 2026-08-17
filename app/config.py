"""统一配置入口：config.toml（可调参数）+ 环境变量覆盖。

优先级：config.toml < 环境变量（同名大写）。API Key 等敏感项只从环境变量读取。
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8000


@dataclass(frozen=True)
class LLMConfig:
    provider: str = "deepseek"  # deepseek | openai | custom
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-v4-flash"
    deepseek_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    openai_api_key: str = ""
    custom_base_url: str = ""
    custom_model: str = ""
    custom_api_key: str = ""
    llm_timeout_seconds: float = 60.0
    llm_temperature: float = 0.0


@dataclass(frozen=True)
class AgentConfig:
    max_tool_rounds_per_run: int = 5
    # 缓存友好的检查点压缩：从第 N 轮开始，之后每 M 轮压缩一次；
    # 检查点之间复用冻结的历史摘要，前缀不变，prompt 缓存可连续命中。
    context_compress_start_turns: int = 6
    context_compress_interval: int = 6
    context_token_budget: int = 8000
    tool_result_max_chars: int = 2000
    tool_timeout_seconds: float = 10.0


@dataclass(frozen=True)
class StorageConfig:
    db_path: Path = Path("data/agent.db")
    log_file: Path = Path("logs/agent.log")
    log_level: str = "INFO"


@dataclass(frozen=True)
class AppConfig:
    server: ServerConfig
    llm: LLMConfig
    agent: AgentConfig
    storage: StorageConfig
    engine: str = "text"  # text（自研协议） | native（OpenAI function calling）


def _env(name: str, default, cast):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        if cast is bool:
            return raw.strip().lower() in {"1", "true", "yes", "on"}
        return cast(raw)
    except (TypeError, ValueError):
        return default


def _resolve(path_value: str | Path) -> Path:
    p = Path(path_value)
    return p if p.is_absolute() else ROOT_DIR / p


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """读取根目录 config.toml（可被环境变量覆盖）并构造 AppConfig。"""
    path = Path(config_path) if config_path else ROOT_DIR / "config.toml"
    data: dict = {}
    if path.exists():
        data = tomllib.loads(path.read_text(encoding="utf-8"))

    server = data.get("server", {}) or {}
    llm = data.get("llm", {}) or {}
    agent = data.get("agent", {}) or {}
    storage = data.get("storage", {}) or {}
    runtime = data.get("runtime", {}) or {}

    server_cfg = ServerConfig(
        host=str(_env("AGENT_HOST", server.get("host", "127.0.0.1"), str)),
        port=int(_env("AGENT_PORT", server.get("port", 8000), int)),
    )
    llm_cfg = LLMConfig(
        provider=str(_env("LLM_PROVIDER", llm.get("provider", "deepseek"), str)),
        deepseek_base_url=str(
            _env("DEEPSEEK_BASE_URL", llm.get("deepseek_base_url", "https://api.deepseek.com/v1"), str)
        ),
        deepseek_model=str(
            _env("DEEPSEEK_MODEL", llm.get("deepseek_model", "deepseek-v4-flash"), str)
        ),
        deepseek_api_key=str(_env("DEEPSEEK_API_KEY", "", str)),
        openai_base_url=str(
            _env("OPENAI_BASE_URL", llm.get("openai_base_url", "https://api.openai.com/v1"), str)
        ),
        openai_model=str(_env("OPENAI_MODEL", llm.get("openai_model", "gpt-4o-mini"), str)),
        openai_api_key=str(_env("OPENAI_API_KEY", "", str)),
        custom_base_url=str(_env("CUSTOM_LLM_BASE_URL", llm.get("custom_base_url", ""), str)),
        custom_model=str(_env("CUSTOM_LLM_MODEL", llm.get("custom_model", ""), str)),
        custom_api_key=str(_env("CUSTOM_LLM_API_KEY", "", str)),
        llm_timeout_seconds=float(
            _env("LLM_TIMEOUT_SECONDS", llm.get("llm_timeout_seconds", 60), float)
        ),
        llm_temperature=float(_env("LLM_TEMPERATURE", llm.get("llm_temperature", 0.0), float)),
    )
    agent_cfg = AgentConfig(
        max_tool_rounds_per_run=int(
            _env("MAX_TOOL_ROUNDS_PER_RUN", agent.get("max_tool_rounds_per_run", 5), int)
        ),
        context_compress_start_turns=int(
            _env(
                "CONTEXT_COMPRESS_START_TURNS",
                agent.get("context_compress_start_turns", 6),
                int,
            )
        ),
        context_compress_interval=int(
            _env(
                "CONTEXT_COMPRESS_INTERVAL",
                agent.get("context_compress_interval", 6),
                int,
            )
        ),
        context_token_budget=int(
            _env("CONTEXT_TOKEN_BUDGET", agent.get("context_token_budget", 8000), int)
        ),
        tool_result_max_chars=int(
            _env("TOOL_RESULT_MAX_CHARS", agent.get("tool_result_max_chars", 2000), int)
        ),
        tool_timeout_seconds=float(
            _env("TOOL_TIMEOUT_SECONDS", agent.get("tool_timeout_seconds", 10), float)
        ),
    )
    storage_cfg = StorageConfig(
        db_path=_resolve(str(_env("DB_PATH", storage.get("db_path", "data/agent.db"), str))),
        log_file=_resolve(str(_env("LOG_FILE", storage.get("log_file", "logs/agent.log"), str))),
        log_level=str(_env("LOG_LEVEL", storage.get("log_level", "INFO"), str)),
    )
    return AppConfig(
        server=server_cfg,
        llm=llm_cfg,
        agent=agent_cfg,
        storage=storage_cfg,
        engine=str(_env("DECISION_ENGINE", runtime.get("engine", "text"), str)),
    )
