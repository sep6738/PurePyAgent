"""DecisionEngine 抽象：主分支文本协议与 feature 分支原生 function calling 的统一接口。"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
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
    extra_calls: tuple[ToolCallDecision, ...] = field(default_factory=tuple)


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

    def parse_feedback_prompt(self, error: Exception) -> str:
        """解析失败时回灌给 LLM 的提示（各引擎按自己的协议措辞）。"""
        return (
            "[系统提示] 你的输出无法解析，请严格按照 THOUGHT/TOOL/ANSWER 协议重新输出。\n"
            f"错误：{error}\n原文：\n{getattr(error, 'raw', str(error))[:1000]}"
        )

    def format_answer_message(self, thought: str, content: str) -> str:
        """把最终答案格式化为持久化的 assistant 消息文本。"""
        if thought:
            return f"THOUGHT: {thought}\nANSWER: {content}"
        return content

    def format_tool_request_message(self, thought: str, requests: list[dict]) -> str:
        """把工具调用请求格式化为持久化的 assistant 消息文本（文本协议引擎）。"""
        lines = []
        if thought:
            lines.append(f"THOUGHT: {thought}")
        for request in requests[:1]:
            lines.append(
                f"TOOL: {json.dumps({'name': request['name'], 'args': request['args']}, ensure_ascii=False)}"
            )
        return "\n".join(lines)
