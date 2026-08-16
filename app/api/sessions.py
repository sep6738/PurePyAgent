"""会话路由：创建 / 列表 / 详情 / 删除（级联）。"""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request
from pydantic import BaseModel

from app.api.helpers import pagination, parse_body
from app.errors import SessionNotFoundError

sessions_bp = Blueprint("sessions", __name__, url_prefix="/api/v1")


class CreateSessionRequest(BaseModel):
    title: str | None = None


def _session_dict(session, message_count: int) -> dict:
    return {
        "id": session.id,
        "title": session.title,
        "status": session.status,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "message_count": message_count,
    }


@sessions_bp.post("/sessions")
def create_session():
    body = parse_body(CreateSessionRequest, request.get_json(silent=True))
    sessions = current_app.extensions["sessions"]
    repo = current_app.extensions["repo"]
    session = sessions.create(body.title)
    return jsonify(_session_dict(session, 0)), 201


@sessions_bp.get("/sessions")
def list_sessions():
    limit, offset = pagination(request)
    sessions = current_app.extensions["sessions"]
    repo = current_app.extensions["repo"]
    items, total = sessions.list(limit, offset)
    return jsonify(
        {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": [
                _session_dict(s, repo.list_messages(s.id)[1]) for s in items
            ],
        }
    )


@sessions_bp.get("/sessions/<session_id>")
def get_session(session_id: str):
    sessions = current_app.extensions["sessions"]
    repo = current_app.extensions["repo"]
    session = sessions.get(session_id)
    return jsonify(_session_dict(session, repo.list_messages(session.id)[1]))


@sessions_bp.delete("/sessions/<session_id>")
def delete_session(session_id: str):
    sessions = current_app.extensions["sessions"]
    if not sessions.delete(session_id):
        raise SessionNotFoundError(detail={"session_id": session_id})
    return "", 204
