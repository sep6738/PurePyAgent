"""todo 工具：per-session 待办管理（SQLite todos 表）。"""

from __future__ import annotations

from typing import ClassVar

from app.tools.base import Tool, ToolContext, ToolResult


class TodoTool(Tool):
    name = "todo"
    description = (
        "管理当前会话的待办事项。action=add 新增；list 列出；done 标记完成；"
        "update 修改内容或截止日期；delete 删除。"
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["add", "list", "done", "update", "delete"],
                "description": "操作类型",
            },
            "content": {"type": "string", "description": "待办内容，add/update 时使用"},
            "todo_id": {"type": "integer", "description": "待办 id，done/update/delete 时使用"},
            "due_date": {"type": "string", "description": "截止日期 YYYY-MM-DD，可选"},
        },
        "required": ["action"],
    }

    def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        action = args.get("action")
        repo = ctx.repo
        session_id = ctx.session_id

        if action == "add":
            content = (args.get("content") or "").strip()
            if not content:
                return ToolResult.failure("add 操作需要 content（待办内容）")
            todo = repo.add_todo(session_id, content, args.get("due_date"))
            return ToolResult.success(self._dump(todo))

        if action == "list":
            todos = repo.list_todos(session_id)
            return ToolResult.success(
                {"total": len(todos), "items": [self._dump(t) for t in todos]}
            )

        todo_id = args.get("todo_id")
        if todo_id is None:
            return ToolResult.failure(f"{action} 操作需要 todo_id（待办 id）")
        todo = repo.get_todo(session_id, int(todo_id))
        if todo is None:
            return ToolResult.failure(f"当前会话中不存在待办 #{todo_id}")

        if action == "done":
            updated = repo.update_todo(session_id, todo.id, {"status": "done"})
            return ToolResult.success(self._dump(updated))

        if action == "delete":
            repo.delete_todo(session_id, todo.id)
            return ToolResult.success({"deleted": True, "todo_id": todo.id})

        if action == "update":
            fields: dict = {}
            if args.get("content") is not None:
                fields["content"] = str(args["content"]).strip() or None
            if args.get("due_date") is not None:
                fields["due_date"] = str(args["due_date"]).strip() or None
            if not fields:
                return ToolResult.failure("update 至少需要提供 content 或 due_date")
            updated = repo.update_todo(session_id, todo.id, fields)
            return ToolResult.success(self._dump(updated))

        return ToolResult.failure(f"不支持的 action: {action!r}")

    @staticmethod
    def _dump(todo) -> dict:
        return {
            "todo_id": todo.id,
            "content": todo.content,
            "status": todo.status,
            "due_date": todo.due_date,
            "created_at": todo.created_at,
            "updated_at": todo.updated_at,
        }
