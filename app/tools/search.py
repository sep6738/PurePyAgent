"""search 工具（mock）：内置确定性知识库，关键词匹配打分。"""

from __future__ import annotations

from typing import ClassVar

from app.tools.base import Tool, ToolContext, ToolResult

_DOCS = [
    {
        "title": "PurePyAgent 设计文档",
        "snippet": (
            "PurePyAgent 是一个从零实现的最小可用 Agent：四步主循环、工具注册、"
            "会话隔离、上下文压缩，使用 Flask + SQLite + DeepSeek。"
        ),
        "url": "docs/design.md",
    },
    {
        "title": "周报模板",
        "snippet": "本周完成事项：一、二、三；下周计划：一、二；风险与求助：无。",
        "url": "docs/weekly-template.md",
    },
    {
        "title": "工具使用说明",
        "snippet": "calculator 支持四则运算；todo 管理待办；weather 查询城市天气（mock 数据）。",
        "url": "docs/tools.md",
    },
    {
        "title": "接口约定",
        "snippet": "服务端口 8000，前缀 /api/v1；发送消息端点同步阻塞执行 Agent loop。",
        "url": "docs/API.md",
    },
    {
        "title": "部署说明",
        "snippet": "使用 uv 管理依赖，.venv 位于项目根目录，启动命令为 flask run。",
        "url": "README.md",
    },
]


def search(query: str, top_k: int = 3) -> list[dict]:
    terms = [t for t in query.lower().split() if t]
    if not terms:
        return []
    scored: list[tuple[int, int, dict]] = []
    for idx, doc in enumerate(_DOCS):
        title = doc["title"].lower()
        snippet = doc["snippet"].lower()
        score = 0
        for term in terms:
            if term in title:
                score += 3
            if term in snippet:
                score += 1
        if score > 0:
            scored.append((-score, idx, doc))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [item[2] for item in scored[: max(1, min(top_k, 10))]]


class SearchTool(Tool):
    name = "search"
    description = (
        "在内部知识库中检索文档片段（mock 数据）。当用户询问项目文档、周报模板、"
        "工具用法、接口约定、部署方式等问题时使用。"
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "检索关键词，如 周报模板"},
            "top_k": {"type": "integer", "description": "最多返回条数，默认 3"},
        },
        "required": ["query"],
    }

    def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        query = str(args.get("query", "")).strip()
        top_k = int(args.get("top_k", 3))
        items = search(query, top_k)
        if not items:
            return ToolResult.failure(f"知识库中没有与 {query!r} 相关的内容")
        return ToolResult.success({"query": query, "items": items})
