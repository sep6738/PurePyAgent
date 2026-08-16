"""Flask 应用工厂：组装 Agent Runtime（注册表/LLM/引擎/主循环/会话/追踪）并挂载路由。

依赖注入约定（供测试）：
    create_app(config=..., llm=MockLLM(...), engine=TextProtocolEngine())
真实环境：llm=None 时惰性构建 DeepSeek 适配器（缺 DEEPSEEK_API_KEY 时服务仍可启动，
调用发送消息端点时返回配置错误）。
"""

from __future__ import annotations

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException

from app.api.helpers import error_response
from app.api.messages import messages_bp
from app.api.sessions import sessions_bp
from app.api.tools import tools_bp
from app.config import AppConfig, load_config
from app.errors import AgentError
from app.llm.adapters import build_adapter
from app.runtime.engine import DecisionEngine
from app.runtime.loop import AgentLoop
from app.runtime.registry import ToolRegistry
from app.runtime.session import SessionManager
from app.runtime.text_engine import TextProtocolEngine
from app.runtime.trace import Tracer, setup_logging
from app.store.db import init_db
from app.store.repo import Repo
from app.tools.calculator import CalculatorTool
from app.tools.search import SearchTool
from app.tools.todo import TodoTool
from app.tools.weather import WeatherTool


def _build_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(CalculatorTool())
    registry.register(SearchTool())
    registry.register(TodoTool())
    registry.register(WeatherTool())
    return registry


def create_app(
    config: AppConfig | None = None,
    llm=None,
    engine: DecisionEngine | None = None,
) -> Flask:
    app = Flask(__name__)
    cfg = config or load_config()
    init_db(cfg.storage.db_path)

    repo = Repo(cfg.storage.db_path)
    logger = setup_logging(cfg.storage.log_file, cfg.storage.log_level)
    tracer = Tracer(repo, logger)
    registry = _build_registry()
    sessions = SessionManager(repo)
    engine = engine or TextProtocolEngine()

    built_llm = llm

    def llm_provider():
        nonlocal built_llm
        if built_llm is None:
            built_llm = build_adapter(cfg.llm)
        return built_llm

    loop = AgentLoop(repo, registry, llm_provider, engine, cfg, tracer=tracer)

    app.extensions.update(
        {
            "agent_config": cfg,
            "repo": repo,
            "registry": registry,
            "sessions": sessions,
            "loop": loop,
            "tracer": tracer,
            "llm": built_llm,
        }
    )
    app.register_blueprint(sessions_bp)
    app.register_blueprint(messages_bp)
    app.register_blueprint(tools_bp)

    @app.get("/healthz")
    def healthz():
        return jsonify(
            {
                "status": "ok",
                "provider": cfg.llm.provider,
                "model": cfg.llm.deepseek_model,
                "tools": len(registry.list()),
            }
        )

    @app.errorhandler(AgentError)
    def handle_agent_error(error: AgentError):
        return error_response(error)

    @app.errorhandler(HTTPException)
    def handle_http_exception(error: HTTPException):
        return error_response(
            AgentError(
                message=error.description,
                detail={"type": type(error).__name__},
            ),
            status=error.code,
        )

    @app.errorhandler(Exception)
    def handle_unexpected(error: Exception):
        app.logger.error("unhandled error: %r", error)
        return error_response(
            AgentError(detail={"type": type(error).__name__})
        )

    return app
