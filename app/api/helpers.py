"""API 公共设施：Pydantic 请求校验、统一错误响应、分页参数解析。"""

from __future__ import annotations

from flask import jsonify

from app.errors import AgentError, InvalidRequestError


def error_response(error: AgentError, status: int | None = None):
    resp = jsonify({"error": error.to_dict()})
    resp.status_code = status or error.http_status
    return resp


def parse_body(model_cls, raw):
    try:
        return model_cls.model_validate(raw or {})
    except Exception as exc:  # Pydantic ValidationError
        raise InvalidRequestError(detail={"errors": _validation_errors(exc)}) from exc


def _validation_errors(exc) -> list[dict]:
    try:
        return [
            {"loc": ".".join(str(p) for p in err.get("loc", [])), "msg": err.get("msg", "")}
            for err in exc.errors()
        ]
    except Exception:  # noqa: BLE001 - pydantic 错误对象归一化兜底
        return [{"loc": "body", "msg": str(exc)}]


def pagination(request) -> tuple[int, int]:
    try:
        limit = int(request.args.get("limit", 50))
        offset = int(request.args.get("offset", 0))
    except (TypeError, ValueError):
        raise InvalidRequestError(detail={"params": "limit/offset 必须为整数"}) from None
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    return limit, offset
