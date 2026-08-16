"""工具注册表：注册（name/description/schema）、查询、Schema 校验与受保护执行。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import TYPE_CHECKING

from app.errors import ToolAlreadyRegisteredError, ToolNotFoundError
from app.tools.base import Tool, ToolContext, ToolResult, validate_against_schema

if TYPE_CHECKING:
    from app.store.repo import Repo


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ToolAlreadyRegisteredError(detail={"name": tool.name})
        self._tools[tool.name] = tool

    def has(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> Tool:
        if name not in self._tools:
            raise ToolNotFoundError(detail={"name": name})
        return self._tools[name]

    def list(self) -> list[Tool]:
        return list(self._tools.values())

    def schemas_for_llm(self) -> list[dict]:
        return [tool.schema() for tool in self.list()]

    def execute(
        self,
        name: str,
        args: dict,
        ctx: ToolContext,
        timeout_seconds: float = 10.0,
    ) -> ToolResult:
        """执行链：注册校验 → Schema 校验 → 受保护执行（超时 + 异常捕获）。"""
        tool = self.get(name)
        errors = validate_against_schema(args, tool.parameters)
        if errors:
            return ToolResult.failure("参数不符合 Schema: " + "; ".join(errors))

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(tool.execute, args, ctx)
        try:
            return future.result(timeout=timeout_seconds)
        except FutureTimeout:
            executor.shutdown(wait=False, cancel_futures=True)
            return ToolResult.failure(f"工具 {name} 执行超时（>{timeout_seconds}s）")
        except Exception as exc:  # noqa: BLE001 - 工具异常必须被兜底并回灌 LLM
            return ToolResult.failure(f"工具 {name} 内部异常: {type(exc).__name__}: {exc}")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
