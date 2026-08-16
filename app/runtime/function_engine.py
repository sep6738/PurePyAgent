"""feature 分支：OpenAI 原生 function calling 决策引擎。

与主分支 TextProtocolEngine 的差异：
- 工具 schema 作为 `tools` 参数传给 provider（extra_payload）；
- 决策来自 `message.tool_calls[]`；
- 思考过程取兼容字段 `reasoning`（如 provider 返回 reasoning_content）；
- 历史 wire 映射使用标准 assistant(tool_calls) + tool(tool_call_id) 消息对。

AgentLoop / Registry / Session / Context / 存储 / API 零改动。
"""

from __future__ import annotations

import json
import re

from app.llm.base import LLMResponse
from app.runtime.engine import DecisionEngine, FinalAnswerDecision, ToolCallDecision
from app.runtime.text_engine import ParseError
from app.store.repo import MessageRecord
from app.tools.base import ToolResult

_ANSWER_RE = re.compile(r"ANSWER\s*:\s*(.*)$", re.DOTALL)


class FunctionCallingEngine(DecisionEngine):
    def system_prompt(self, tool_schemas: list[dict]) -> str:
        lines = [
            "你是一个能调用工具完成任务的后台 Agent。",
            (
                "当需要外部信息或执行操作时调用合适的工具；拿到工具结果后判断是否继续调用，"
                "否则直接以自然语言回答用户。"
            ),
            "多个互不依赖的操作可以在一次回复中并行调用多个工具。",
            "",
            "可用工具：",
        ]
        for schema in tool_schemas:
            lines.append(f"- {schema['name']}: {schema['description']}")
            lines.append(f"  参数: {json.dumps(schema['parameters'], ensure_ascii=False)}")
        return "\n".join(lines)

    def extra_payload(self, tool_schemas: list[dict]) -> dict:
        return {
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": schema["name"],
                        "description": schema["description"],
                        "parameters": schema["parameters"],
                    },
                }
                for schema in tool_schemas
            ]
        }

    def parse(self, response: LLMResponse) -> ToolCallDecision | FinalAnswerDecision:
        if response.tool_calls:
            decisions = []
            for raw_call in response.tool_calls:
                function = raw_call.get("function") or {}
                name = function.get("name") or ""
                raw_args = function.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError as exc:
                    raise ParseError(
                        f"tool_calls.arguments 不是合法 JSON: {exc}", str(raw_call)
                    ) from exc
                if not isinstance(args, dict):
                    raise ParseError("tool_calls.arguments 解析结果不是对象", str(raw_call))
                decisions.append(
                    ToolCallDecision(
                        name=name,
                        args=args,
                        thought=response.reasoning,
                        raw=json.dumps(raw_call, ensure_ascii=False),
                    )
                )
            # 一次决策可能包含多个 tool_calls：第一个为主调用，其余挂载为额外调用
            first = decisions[0]
            return ToolCallDecision(
                name=first.name,
                args=first.args,
                thought=first.thought,
                raw=first.raw,
                extra_calls=tuple(decisions[1:]),
            )

        if response.content:
            return FinalAnswerDecision(
                content=response.content,
                thought=response.reasoning,
                raw=response.content,
            )
        raise ParseError("LLM 既没有 tool_calls 也没有 content", response.raw_preview)

    def parse_feedback_prompt(self, error: Exception) -> str:
        return (
            "[系统提示] 你的输出无法解析。请使用函数调用（tool_calls）或直接以自然语言回复，"
            f"不要输出其它格式。错误：{error}\n原文：\n{getattr(error, 'raw', str(error))[:1000]}"
        )

    def format_answer_message(self, thought: str, content: str) -> str:
        """原生模式：持久化纯文本答案（thought 已存 meta.thought）。"""
        return content

    def format_tool_request_message(self, thought: str, requests: list[dict]) -> str:
        """原生模式：canonical 消息以可读 JSON 持久化，wire 重建走 meta.tool_request。"""
        return json.dumps(requests, ensure_ascii=False)

    def map_message(self, message: MessageRecord) -> dict:
        role = message.role
        if role == "tool":
            tool_call_id = message.meta.get("tool_call_id") or f"call_{message.id}"
            return {"role": "tool", "tool_call_id": tool_call_id, "content": message.content}

        if role == "assistant" and message.meta.get("decision_type") == "tool_request":
            request = message.meta.get("tool_request") or {}
            requests = request if isinstance(request, list) else [request]
            tool_calls = [
                {
                    "id": f"call_{message.id}_{idx}",
                    "type": "function",
                    "function": {
                        "name": item.get("name", ""),
                        "arguments": json.dumps(item.get("args", {}), ensure_ascii=False),
                    },
                }
                for idx, item in enumerate(requests)
            ]
            wire = {"role": "assistant", "content": "", "tool_calls": tool_calls}
            # DeepSeek 思考模式：历史中的每条 assistant 消息都必须携带 reasoning_content
            # （无思考时传空字符串），否则下一次请求会被 400 拒绝。
            wire["reasoning_content"] = message.meta.get("thought") or ""
            return wire

        if role == "assistant" and message.meta.get("decision_type") == "answer":
            content = message.content
            if "ANSWER:" in content:
                match = _ANSWER_RE.search(content)
                content = match.group(1).strip() if match else content
            wire = {"role": "assistant", "content": content}
            # DeepSeek 思考模式：历史 assistant 消息必须携带 reasoning_content 字段
            wire["reasoning_content"] = message.meta.get("thought") or ""
            return wire

        if role == "summary":
            return {"role": "user", "content": f"[历史摘要]\n{message.content}"}
        if role == "system":
            return {"role": "system", "content": message.content}
        return {"role": role, "content": message.content}

    def tool_result_wire(self, name: str, args: dict, result: ToolResult) -> dict:
        text = result.error if result.error else json.dumps(result.data, ensure_ascii=False)
        return {"role": "tool", "tool_call_id": "", "content": text}
