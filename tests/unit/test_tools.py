"""M2 工具系统测试：calculator 安全计算、search mock、todo 作用域、weather、Schema 校验、注册表。"""

from __future__ import annotations

from typing import ClassVar

import pytest

from app.errors import ToolAlreadyRegisteredError, ToolNotFoundError
from app.runtime.registry import ToolRegistry
from app.store.db import init_db
from app.store.repo import Repo
from app.tools.base import ToolContext, ToolResult, validate_against_schema
from app.tools.calculator import CalculatorTool, evaluate
from app.tools.search import SearchTool
from app.tools.todo import TodoTool
from app.tools.weather import WeatherTool


@pytest.fixture
def ctx(tmp_path):
    init_db(tmp_path / "t.db")
    repo = Repo(tmp_path / "t.db")
    session = repo.create_session("工具测试")
    return ToolContext(session_id=session.id, repo=repo)


# ---------- calculator ----------

@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("1+2*3", 7),
        ("(1+2)*3", 9),
        ("2**8", 256),
        ("7//2", 3),
        ("10/4", 2.5),
        ("10%3", 1),
        ("-5+3", -2),
        ("2**3**2", 512),  # ** 右结合
        ("-2**2", -4),  # 幂优先于一元负号
        ("3.5*2", 7),
    ],
)
def test_calculator_valid(expr, expected):
    assert evaluate(expr) == expected


@pytest.mark.parametrize("expr", ["2/0", "1+abc", "(1+2", "1 2", "", "1++2", "5%0"])
def test_calculator_invalid(expr):
    tool = CalculatorTool()
    result = tool.execute({"expression": expr}, None)
    assert result.ok is False
    assert result.error


def test_calculator_tool_success(ctx):
    result = CalculatorTool().execute({"expression": "1+2*3"}, ctx)
    assert result.ok is True
    assert result.data["result"] == 7


def test_calculator_missing_param(ctx):
    result = CalculatorTool().execute({}, ctx)
    assert result.ok is False


# ---------- search ----------

def test_search_hit_and_miss(ctx):
    hit = SearchTool().execute({"query": "周报 模板"}, ctx)
    assert hit.ok is True
    assert hit.data["items"][0]["title"] == "周报模板"

    miss = SearchTool().execute({"query": "量子力学"}, ctx)
    assert miss.ok is False
    assert "没有" in miss.error


# ---------- weather ----------

def test_weather_known_and_unknown(ctx):
    ok = WeatherTool().execute({"city": "北京"}, ctx)
    assert ok.ok is True
    assert ok.data["weather"] == "晴"
    bad = WeatherTool().execute({"city": "火星"}, ctx)
    assert bad.ok is False
    assert "暂无" in bad.error


# ---------- todo per-session ----------

def test_todo_full_lifecycle(ctx, tmp_path):
    tool = TodoTool()
    added = tool.execute({"action": "add", "content": "买牛奶", "due_date": "2026-01-01"}, ctx)
    assert added.ok and added.data["todo_id"] == 1

    listed = tool.execute({"action": "list"}, ctx)
    assert listed.data["total"] == 1

    updated = tool.execute({"action": "update", "todo_id": 1, "content": "买牛奶和面包"}, ctx)
    assert updated.ok and updated.data["content"] == "买牛奶和面包"

    done = tool.execute({"action": "done", "todo_id": 1}, ctx)
    assert done.ok and done.data["status"] == "done"

    deleted = tool.execute({"action": "delete", "todo_id": 1}, ctx)
    assert deleted.ok and deleted.data["deleted"] is True

    missing = tool.execute({"action": "done", "todo_id": 99}, ctx)
    assert missing.ok is False


def test_todo_isolation_between_sessions(tmp_path):
    init_db(tmp_path / "t.db")
    repo = Repo(tmp_path / "t.db")
    tool = TodoTool()
    s1 = repo.create_session("窗口1")
    s2 = repo.create_session("窗口2")
    ctx1 = ToolContext(s1.id, repo)
    ctx2 = ToolContext(s2.id, repo)
    tool.execute({"action": "add", "content": "窗口1待办"}, ctx1)
    tool.execute({"action": "add", "content": "窗口2待办"}, ctx2)

    l1 = tool.execute({"action": "list"}, ctx1)
    l2 = tool.execute({"action": "list"}, ctx2)
    assert [i["content"] for i in l1.data["items"]] == ["窗口1待办"]
    assert [i["content"] for i in l2.data["items"]] == ["窗口2待办"]


# ---------- schema validator ----------

def test_schema_validation_errors():
    schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["add", "list"]},
            "todo_id": {"type": "integer"},
        },
        "required": ["action"],
    }
    assert validate_against_schema({"action": "add"}, schema) == []
    errs = validate_against_schema({}, schema)
    assert any("缺少必填参数" in e for e in errs)
    errs = validate_against_schema({"action": "bad"}, schema)
    assert any("取值应为" in e for e in errs)
    errs = validate_against_schema({"action": "add", "todo_id": "x"}, schema)
    assert any("应为整数" in e for e in errs)
    errs = validate_against_schema({"action": "add", "extra": 1}, schema)
    assert any("未知参数" in e for e in errs)
    assert validate_against_schema("str", schema)[0] == "$: 应为对象"


# ---------- registry ----------

class _NoopTool:
    name = "noop"
    description = "noop"
    parameters: ClassVar[dict] = {"type": "object", "properties": {}, "required": []}

    def execute(self, args, ctx):
        return ToolResult.success({"ran": True})


class _ExplodingTool:
    name = "boom"
    description = "boom"
    parameters: ClassVar[dict] = {"type": "object", "properties": {}}

    def execute(self, args, ctx):
        raise RuntimeError("炸了")


def test_registry_register_and_schemas():
    reg = ToolRegistry()
    reg.register(CalculatorTool())
    reg.register(SearchTool())
    reg.register(TodoTool())
    reg.register(WeatherTool())
    names = {s["name"] for s in reg.schemas_for_llm()}
    assert names == {"calculator", "search", "todo", "weather"}
    for schema in reg.schemas_for_llm():
        assert schema["description"] and schema["parameters"]["type"] == "object"


def test_registry_duplicate_and_missing():
    reg = ToolRegistry()
    reg.register(CalculatorTool())
    with pytest.raises(ToolAlreadyRegisteredError):
        reg.register(CalculatorTool())
    with pytest.raises(ToolNotFoundError):
        reg.get("nope")


def test_registry_execute_validation_and_exception(ctx):
    reg = ToolRegistry()
    reg.register(_NoopTool())
    reg.register(_ExplodingTool())

    bad = reg.execute("noop", {"x": 1}, ctx)
    assert bad.ok is False and "未知参数" in bad.error

    ok = reg.execute("noop", {}, ctx)
    assert ok.ok is True and ok.data == {"ran": True}

    exploded = reg.execute("boom", {}, ctx)
    assert exploded.ok is False and "内部异常" in exploded.error
