"""工具基础：Tool 接口、ToolResult、ToolContext 与自研 JSON Schema 参数校验。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar

from app.store.repo import Repo


@dataclass(frozen=True)
class ToolContext:
    """工具执行上下文：session 与存储访问。"""

    session_id: str
    repo: Repo


@dataclass(frozen=True)
class ToolResult:
    """工具执行结果；失败信息会回灌给 LLM，而不是抛给用户。"""

    ok: bool
    data: Any = None
    error: str | None = None

    @classmethod
    def success(cls, data: Any = None) -> "ToolResult":
        return cls(ok=True, data=data, error=None)

    @classmethod
    def failure(cls, error: str) -> "ToolResult":
        return cls(ok=False, data=None, error=error)


class Tool(ABC):
    """工具契约：名称 + 描述 + 参数 JSON Schema + 执行器。"""

    name: ClassVar[str]
    description: ClassVar[str]
    parameters: ClassVar[dict] = {}

    @classmethod
    def schema(cls) -> dict:
        return {"name": cls.name, "description": cls.description, "parameters": cls.parameters}

    @abstractmethod
    def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        raise NotImplementedError


def validate_against_schema(instance: Any, schema: dict, path: str = "$") -> list[str]:
    """极简 JSON Schema 校验：支持 object/string/integer/number/boolean/array + enum/required。

    完整 JSON Schema（oneOf/$ref 等）不在 MVP 范围内，工具参数 schema 按受限子集编写。
    """
    errors: list[str] = []
    stype = schema.get("type")
    if stype is None:
        return errors

    if stype == "object":
        if not isinstance(instance, dict):
            return [f"{path}: 应为对象"]
        required = schema.get("required", [])
        for key in required:
            if key not in instance:
                errors.append(f"{path}.{key}: 缺少必填参数")
        properties = schema.get("properties")
        for key, value in instance.items():
            if properties is None:
                continue
            if key not in properties:
                errors.append(f"{path}.{key}: 未知参数")
            else:
                errors.extend(validate_against_schema(value, properties[key], f"{path}.{key}"))
        return errors

    if stype == "array":
        if not isinstance(instance, list):
            return [f"{path}: 应为数组"]
        items = schema.get("items")
        if items:
            for idx, item in enumerate(instance):
                errors.extend(validate_against_schema(item, items, f"{path}[{idx}]"))
        return errors

    if stype == "string":
        if not isinstance(instance, str):
            errors.append(f"{path}: 应为字符串")
        elif "enum" in schema and instance not in schema["enum"]:
            errors.append(f"{path}: 取值应为 {schema['enum']} 之一，实际为 {instance!r}")
        return errors

    if stype == "integer":
        if not isinstance(instance, int) or isinstance(instance, bool):
            errors.append(f"{path}: 应为整数")
        return errors

    if stype == "number":
        if isinstance(instance, bool) or not isinstance(instance, (int, float)):
            errors.append(f"{path}: 应为数字")
        return errors

    if stype == "boolean":
        if not isinstance(instance, bool):
            errors.append(f"{path}: 应为布尔值")
        return errors

    errors.append(f"{path}: 不支持的 schema 类型 {stype!r}")
    return errors
