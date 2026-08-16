"""MockLLM：测试用脚本化 LLM，支持预设响应 / 回调 / 异常注入，保证离线集成测试。"""

from __future__ import annotations

from app.errors import LLMError
from app.llm.base import LLMResponse


class MockLLM:
    def __init__(self, script: list):
        self._script = list(script)
        self.calls: list[dict] = []

    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        self.calls.append({"messages": messages, "tools": tools})
        if not self._script:
            raise LLMError("MockLLM 脚本已耗尽")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(messages, tools)
        if isinstance(item, LLMResponse):
            return item
        if isinstance(item, dict):
            return LLMResponse(**item)
        return LLMResponse(content=str(item))

    @property
    def remaining(self) -> int:
        return len(self._script)
