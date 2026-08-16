"""工具 / 待办路由：供集成测试断言与工具可见性检查。"""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify

tools_bp = Blueprint("tools", __name__, url_prefix="/api/v1")


@tools_bp.get("/tools")
def list_tools():
    schemas = current_app.extensions["registry"].schemas_for_llm()
    return jsonify({"total": len(schemas), "items": schemas})


@tools_bp.get("/sessions/<session_id>/todos")
def list_todos(session_id: str):
    ext = current_app.extensions
    ext["sessions"].get(session_id)
    todos = ext["repo"].list_todos(session_id)
    return jsonify(
        {
            "session_id": session_id,
            "total": len(todos),
            "items": [
                {
                    "id": t.id,
                    "content": t.content,
                    "status": t.status,
                    "due_date": t.due_date,
                    "created_at": t.created_at,
                    "updated_at": t.updated_at,
                }
                for t in todos
            ],
        }
    )
