"""统一错误模型：分层错误码 + HTTP 状态，所有 API 与内部组件共用。"""

from __future__ import annotations

from typing import Any


class AgentError(Exception):
    """基类：业务可预期错误，携带错误码与 HTTP 状态。"""

    code = "INTERNAL_ERROR"
    http_status = 500
    message = "内部错误"

    def __init__(self, message: str | None = None, detail: Any = None):
        self.message = message or self.__class__.message
        self.detail = detail if detail is not None else {}
        super().__init__(self.message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "detail": self.detail}


class InvalidRequestError(AgentError):
    code = "INVALID_REQUEST"
    http_status = 400
    message = "请求参数错误"


class SessionNotFoundError(AgentError):
    code = "SESSION_NOT_FOUND"
    http_status = 404
    message = "会话不存在"


class RunNotFoundError(AgentError):
    code = "RUN_NOT_FOUND"
    http_status = 404
    message = "运行不存在"


class LLMError(AgentError):
    code = "LLM_ERROR"
    http_status = 502
    message = "LLM 调用失败"


class LLMTimeoutError(AgentError):
    code = "LLM_TIMEOUT"
    http_status = 504
    message = "LLM 请求超时"


class ToolNotFoundError(AgentError):
    code = "TOOL_NOT_FOUND"
    http_status = 502
    message = "工具未注册"


class ToolAlreadyRegisteredError(AgentError):
    code = "TOOL_ALREADY_REGISTERED"
    http_status = 500
    message = "工具已注册"


class ToolExecutionError(AgentError):
    code = "TOOL_EXECUTION_FAILED"
    http_status = 502
    message = "工具执行失败"


class ConfigError(AgentError):
    code = "INTERNAL_ERROR"
    http_status = 500
    message = "配置错误"
