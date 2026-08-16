"""R1 硬约束回归测试：依赖白名单（无 Agent 框架）、DeepSeek 固定配置、主分支无原生引擎。"""

from __future__ import annotations

import tomllib
from pathlib import Path

from app.config import load_config

ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN = (
    "langgraph",
    "openhands",
    "openclaw",
    "langchain",
    "autogen",
    "llamaindex",
    "semantic-kernel",
    "agent-framework",
)


def _dependency_names() -> set[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    raw = list(data["project"]["dependencies"]) + list(data["dependency-groups"]["dev"])
    names = set()
    for dep in raw:
        base = dep.split(">=")[0].split("==")[0].split("~=")[0].split("[")[0].strip().lower()
        names.add(base)
    return names


def test_dependency_whitelist_no_agent_framework():
    names = _dependency_names()
    assert names == {"flask", "httpx", "pydantic", "pytest", "ruff"}


def test_no_forbidden_framework_anywhere_in_pyproject():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
    for name in FORBIDDEN:
        assert name not in text


def test_deepseek_default_and_fixed_model():
    cfg = load_config()
    assert cfg.llm.provider == "deepseek"
    assert cfg.llm.deepseek_model == "deepseek-v4-flash"


def test_main_branch_has_no_native_function_calling_module():
    # 原生 function calling 只在 feature/native-function-calling 分支实现
    assert not (ROOT / "app" / "runtime" / "function_engine.py").exists()
