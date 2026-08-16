"""消息与 run 路由：历史分页、同步发送消息（阻塞至 Agent loop 完成）。"""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, request
from pydantic import BaseModel, Field

from app.api.helpers import pagination, parse_body
from app.runtime.loop import RunResult

messages_bp = Blueprint("messages", __name__, url_prefix="/api/v1")


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


def _message_dict(message) -> dict:
    return {
        "id": message.id,
        "run_id": message.run_id,
        "role": message.role,
        "content": message.content,
        "name": message.name,
        "meta": message.meta,
        "created_at": message.created_at,
    }


def _run_dict(run) -> dict:
    return {
        "id": run.id,
        "session_id": run.session_id,
        "user_message_id": run.user_message_id,
        "final_message_id": run.final_message_id,
        "status": run.status,
        "rounds": run.rounds,
        "usage": run.usage,
        "error_code": run.error_code,
        "created_at": run.created_at,
        "finished_at": run.finished_at,
    }


def _run_result_dict(result: RunResult) -> dict:
    return {
        "run_id": result.run_id,
        "session_id": result.session_id,
        "status": result.status,
        "rounds": result.rounds,
        "final_answer": result.final_answer,
        "final_message_id": result.final_message_id,
        "tool_calls": [
            {
                "id": call.id,
                "name": call.name,
                "seq": call.seq,
                "arguments": call.arguments,
                "status": call.status,
                "result": call.result,
                "error": call.error,
                "latency_ms": call.latency_ms,
            }
            for call in result.tool_calls
        ],
        "usage": result.usage,
        "duration_ms": result.duration_ms,
        "error": result.error_code,
    }


@messages_bp.post("/sessions/<session_id>/messages")
def send_message(session_id: str):
    body = parse_body(SendMessageRequest, request.get_json(silent=True))
    ext = current_app.extensions
    sessions = ext["sessions"]
    sessions.get(session_id)  # 不存在则 404

    with sessions.locked(session_id):
        result = ext["loop"].run(session_id, body.content)
    return jsonify(_run_result_dict(result)), 201


@messages_bp.get("/sessions/<session_id>/messages")
def list_messages(session_id: str):
    limit, offset = pagination(request)
    ext = current_app.extensions
    ext["sessions"].get(session_id)
    items, total = ext["repo"].list_messages(session_id, limit, offset)
    return jsonify(
        {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": [_message_dict(m) for m in items],
        }
    )


@messages_bp.get("/sessions/<session_id>/runs")
def list_runs(session_id: str):
    limit, offset = pagination(request)
    ext = current_app.extensions
    ext["sessions"].get(session_id)
    items, total = ext["repo"].list_runs(session_id, limit, offset)
    return jsonify(
        {
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": [_run_dict(r) for r in items],
        }
    )


@messages_bp.get("/runs/<run_id>")
def get_run(run_id: str):
    ext = current_app.extensions
    run = ext["repo"].get_run(run_id)
    trace = [
        {
            "id": t.id,
            "run_id": t.run_id,
            "seq": t.seq,
            "step": t.step,
            "event": t.event,
            "detail": t.detail,
            "latency_ms": t.latency_ms,
            "tokens": t.tokens,
            "created_at": t.created_at,
        }
        for t in ext["repo"].list_trace_events(run_id)
    ]
    return jsonify({**_run_dict(run), "trace": trace})
