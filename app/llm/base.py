"""LLM 适配器抽象与规范化响应。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def to_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass(frozen=True)
class LLMResponse:
    """所有 provider 归一化到该结构。"""

    content: str = ""
    reasoning: str = ""
    finish_reason: str | None = None
    usage: LLMUsage = field(default_factory=LLMUsage)
    tool_calls: list | None = None  # 仅原生 function calling 分支使用
    raw_preview: str = ""


class LLMAdapter(Protocol):
    """LLM 访问接口：主分支不传 tools；feature 分支传入 tools。"""

    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse: ...
