"""Flask 应用工厂（MVP 骨架，后续里程碑挂载 Agent Runtime 与路由）。"""

from __future__ import annotations

from flask import Flask, jsonify

from .config import AppConfig, load_config


def create_app(config: AppConfig | None = None, **_) -> Flask:
    app = Flask(__name__)
    cfg = config or load_config()
    app.extensions["agent_config"] = cfg

    @app.get("/healthz")
    def healthz():
        return jsonify(
            {
                "status": "ok",
                "provider": cfg.llm.provider,
                "model": cfg.llm.deepseek_model,
            }
        )

    return app
