"""主分支决策引擎：自研 THOUGHT / TOOL / ANSWER 文本协议 + 自研解析器。

主分支不向 LLM 传 tools 参数——工具 schema 写入 system prompt，决策由本解析器提取。
"""

from __future__ import annotations

import json
import re

from app.llm.base import LLMResponse
from app.runtime.engine import DecisionEngine, FinalAnswerDecision, ToolCallDecision
from app.store.repo import MessageRecord
from app.tools.base import ToolResult


class ParseError(ValueError):
    """LLM 输出无法按协议解析。"""

    def __init__(self, message: str, raw: str):
        super().__init__(message)
        self.raw = raw


_MARKER_RE = re.compile(r"^\s*(THOUGHT|TOOL|ANSWER)\s*:\s*(.*)$", re.MULTILINE)


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t.strip()


class TextProtocolEngine(DecisionEngine):
    def system_prompt(self, tool_schemas: list[dict]) -> str:
        lines = [
            "你是一个能调用工具完成任务的后台 Agent。你可以调用以下工具：",
            "",
            "工具列表（JSON Schema）：",
        ]
        for schema in tool_schemas:
            lines.append(f"- {schema['name']}: {schema['description']}")
            lines.append(f"  参数: {json.dumps(schema['parameters'], ensure_ascii=False)}")
        lines += [
            "",
            "你必须严格按以下格式输出，不要输出其它任何内容：",
            "",
            "如果要调用工具：",
            "THOUGHT: <说明你为什么要调用工具>",
            'TOOL: {"name": "<工具名>", "args": {<严格合法的 JSON 对象>}}',
            "",
            "如果可以直接回答用户：",
            "THOUGHT: <你的简短思考>",
            "ANSWER: <给用户的最终回答，自然语言>",
            "",
            "规则：",
            "1. 一次只输出一个 TOOL 或一个 ANSWER，不要同时输出两者。",
            "2. TOOL 的 args 必须是合法 JSON，且只使用上面列出的工具与参数。",
            "3. 拿到工具结果后，如果需要更多信息，继续输出 TOOL；否则输出 ANSWER。",
        ]
        return "\n".join(lines)

    def parse(self, response: LLMResponse) -> ToolCallDecision | FinalAnswerDecision:
        text = (response.content or "").strip()
        raw = text or response.raw_preview
        if not text:
            raise ParseError("LLM 输出为空", raw)

        matches = list(_MARKER_RE.finditer(text))
        sections: dict[str, list[str]] = {}
        if matches:
            for idx, match in enumerate(matches):
                key = match.group(1).upper()
                end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
                body = (match.group(2) + text[match.end() : end]).strip()
                sections.setdefault(key, []).append(body)
        else:
            raise ParseError("输出缺少 THOUGHT/TOOL/ANSWER 标记", raw)

        thought = "\n".join(sections.get("THOUGHT", [])).strip()

        if "TOOL" in sections:  # TOOL 与 ANSWER 并存时优先 TOOL（调用后继续 loop）
            raw_json = _strip_code_fence(sections["TOOL"][0])
            try:
                obj = json.loads(raw_json)
            except json.JSONDecodeError as exc:
                raise ParseError(f"TOOL 不是合法 JSON: {exc}", raw) from exc
            if not isinstance(obj, dict) or "name" not in obj:
                raise ParseError('TOOL JSON 缺少 "name" 字段', raw)
            if not isinstance(obj.get("args", {}), dict):
                raise ParseError('TOOL JSON 的 "args" 必须是对象', raw)
            return ToolCallDecision(
                name=str(obj["name"]),
                args=obj.get("args", {}),
                thought=thought,
                raw=raw,
            )

        if "ANSWER" in sections:
            return FinalAnswerDecision(
                content="\n".join(sections["ANSWER"]).strip(),
                thought=thought,
                raw=raw,
            )

        raise ParseError("输出既没有 TOOL 也没有 ANSWER", raw)

    def map_message(self, message: MessageRecord) -> dict:
        role = message.role
        if role == "tool":
            args = (message.meta.get("tool_result") or {}).get("args", {})
            return {
                "role": "user",
                "content": (
                    f"[工具结果] {message.name or 'tool'}"
                    f"({json.dumps(args, ensure_ascii=False)}) => {message.content}"
                ),
            }
        if role == "summary":
            return {"role": "user", "content": f"[历史摘要]\n{message.content}"}
        if role == "system":
            return {"role": "system", "content": message.content}
        return {"role": role, "content": message.content}

    def tool_result_wire(self, name: str, args: dict, result: ToolResult) -> dict:
        text = result.error if result.error else json.dumps(result.data, ensure_ascii=False)
        return {
            "role": "user",
            "content": f"[工具结果] {name}({json.dumps(args, ensure_ascii=False)}) => {text}",
        }
