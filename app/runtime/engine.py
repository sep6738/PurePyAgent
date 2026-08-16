"""DecisionEngine 抽象：主分支文本协议与 feature 分支原生 function calling 的统一接口。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.llm.base import LLMResponse
from app.store.repo import MessageRecord
from app.tools.base import ToolResult


@dataclass(frozen=True)
class ToolCallDecision:
    name: str
    args: dict
    thought: str = ""
    raw: str = ""


@dataclass(frozen=True)
class FinalAnswerDecision:
    content: str
    thought: str = ""
    raw: str = ""
    fallback: bool = False


Decision = ToolCallDecision | FinalAnswerDecision


class DecisionEngine(ABC):
    """决策策略：负责 wire 消息映射与 LLM 输出解析。AgentLoop 只依赖本接口。"""

    @abstractmethod
    def system_prompt(self, tool_schemas: list[dict]) -> str:
        """构造 system prompt（含输出协议与工具 schema）。"""

    @abstractmethod
    def parse(self, response: LLMResponse) -> Decision:
        """解析 LLM 输出为工具调用或最终答案；失败抛 ParseError。"""

    @abstractmethod
    def map_message(self, message: MessageRecord) -> dict[str, Any]:
        """把 SQLite 中的 canonical 消息映射为 OpenAI wire 消息。"""

    @abstractmethod
    def tool_result_wire(self, name: str, args: dict, result: ToolResult) -> dict[str, Any]:
        """把工具结果映射为回灌 LLM 的 wire 消息。"""

    def extra_payload(self, tool_schemas: list[dict]) -> dict:
        """主分支：tools 不传给 provider，返回空字典；feature 分支覆盖为 {'tools': [...]}。"""
        return {}
