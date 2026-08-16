# PurePyAgent 测试报告

- 生成日期：2026-08-16
- 环境：Windows / Python 3.14.6 / uv 0.12.5 / Flask 3.1.3 / SQLite(WAL)
- 真实 LLM：DeepSeek `deepseek-v4-flash`（OpenAI 兼容协议，思考模式）
- 覆盖分支：`main`（自研 THOUGHT/TOOL/ANSWER 文本协议）与 `feature/native-function-calling`（OpenAI 原生 function calling）

## 1. 总体结果

| 套件 | 分支 | 模式 | 用例 | 通过 | 跳过 | 失败 | 耗时 |
|---|---|---|---|---|---|---|---|
| main-offline | main | MockLLM 离线 | 97 | 91 | 6 | 0 | 7.78s |
| main-e2e | main | 真实 DeepSeek | 6 | 6 | 0 | 0 | 105.34s |
| feature-offline | feature | MockLLM 离线 | 106 | 100 | 6 | 0 | 8.25s |
| feature-e2e | feature | 真实 DeepSeek（原生 function calling） | 6 | 6 | 0 | 0 | 37.57s |
| **合计** | | | **215** | **203** | **12** | **0** | — |

JUnit 明细：
- `reports/main-offline-junit.xml`
- `reports/main-e2e-junit.xml`
- `reports/feature-offline-junit.xml`
- `reports/feature-e2e-junit.xml`

## 2. 长对话压缩模拟测试（新增）

### 2.1 离线模拟（`tests/integration/test_long_conversation.py` / `test_long_conversation_native.py`）

| 场景 | 配置 | 断言要点 | 结果 |
|---|---|---|---|
| 10 轮连续"记待办：任务N" + 追问 | keep=3 | 第 10 轮上下文出现 `[历史摘要]`；`[关键数据]` 保留 `#1 任务1`；最近 3 轮原文保留、1~7 轮原文不出现；compression trace 事件 ≥ 7 次；压缩后 token < 完整上下文 | ✅ main / ✅ feature |
| 8 轮、仅 token 预算触发 | keep=100, budget=700(main)/400(feature) | 轮数未超窗口仍真正折叠最旧轮；`#1 任务1` 保留在关键数据；最新轮保留 | ✅ main / ✅ feature |
| 压缩后带工具追问 | 10 轮后问"我的待办有什么？" | 模型调用 todo list，结果 total=10 | ✅ main / ✅ feature |

### 2.2 真实长对话（`tests/e2e/test_real_deepseek.py::test_e6_long_conversation_compression_real`）

- 6 轮真实"记待办：任务N"，keep=3；追问"我最开始记的待办是什么？"
- 断言：6 条待办落库；追问回答包含"任务1"；追问轮 trace 含 compression 事件且 `before_tokens > after_tokens`
- 结果：✅ main（文本协议）/ ✅ feature（原生 function calling）

## 3. 真实 DeepSeek e2e 场景（两分支各 6 个）

| # | 场景 | main（文本协议） | feature（原生 FC） |
|---|---|---|---|
| E1 | 多工具链：calculator(1+2*3=7) + weather + todo | ✅ | ✅（模型一次返回 3 个 tool_calls，批量执行） |
| E2 | 纯对话记忆追问（"我叫什么名字？"→ 小明） | ✅ | ✅ |
| E3 | 带工具追问：改刚才的待办为"买两瓶牛奶" | ✅ | ✅ |
| E4 | 双窗口隔离：写周报 / 买牛奶，续聊互不可见 | ✅ | ✅ |
| E5 | search 工具真实检索周报模板 | ✅ | ✅ |
| E6 | 长对话压缩 + 早期记忆 | ✅ | ✅ |

## 4. 分支对比测试发现并修复的问题（feature 分支）

真实 DeepSeek 的思考模式暴露了原生 function calling 分支的两个集成缺陷，已修复并回归：

1. **并行 tool_calls 被丢弃**：模型一次返回多个 `tool_calls` 时，旧实现只执行第一个，导致 provider 历史不完整。→ 新增批量执行：同一 assistant 消息挂载全部 tool_calls，逐个执行并按 `tool_call_id` 配对回传结果；超出轮次预算的调用记录为失败结果保持协议完整。
2. **`reasoning_content` 未回传**：DeepSeek 思考模式要求历史中的每条 assistant 消息都携带 `reasoning_content`（可为空字符串），否则第二次请求返回 400。→ 原生引擎 wire 映射始终回传该字段；`LLMResponse.reasoning` 已由适配器归一化。

对应离线回归测试：
- `tests/unit/test_function_engine.py::test_parse_multiple_tool_calls_as_batch`
- `tests/unit/test_function_engine.py::test_map_answer_without_thought_keeps_empty_reasoning_field`
- `tests/integration/test_native.py::test_native_batch_tool_calls_executed_together`

## 5. 需求验收映射（最终）

| 题目要求 | 验证方式 | 结论 |
|---|---|---|
| 不用 Agent 框架、Runtime 自研 | `tests/unit/test_constraints.py`（依赖白名单=flask/httpx/pydantic/pytest/ruff；锁文件无 langgraph/openhands/openclaw） | ✅ |
| 四步主循环 | T1/T2/T3 离线 + E1~E6 真实 | ✅ |
| ≥3 工具 + 注册机制 + Schema 决策 | M2 单测 + `/api/v1/tools` 契约测试 | ✅ |
| LLM 输出解析（思考/工具/答案） | 解析器 13 个单测 + 降级链 | ✅ |
| 双窗口 session 隔离、随时续聊 | T7 + E4（两分支） | ✅ |
| 最大轮次限制 | T9（max_rounds_reached） | ✅ |
| 追问（纯对话/带工具） | T8 + E2/E3 | ✅ |
| 基础压缩 | 长对话模拟 10 轮 + 预算触发 + E6 真实 | ✅ |
| 异常处理 | 400/404/502/504/500 + 工具异常回灌 + 解析降级 | ✅ |
| trace / 执行日志 | trace 事件序列断言 + JSON lines 日志 | ✅ |
| 测试用例构建 | 本报告 4 套件 215 用例 | ✅ |

## 6. 复现命令

```powershell
# 离线（无需 key）
uv run pytest
uv run ruff check .

# 真实 e2e（临时 key 只放环境变量）
$env:DEEPSEEK_API_KEY="sk-xxx"
uv run pytest -m e2e -v
uv run pytest --junitxml=reports/main-e2e-junit.xml -m e2e

# feature 分支
git switch feature/native-function-calling
uv run pytest
uv run pytest -m e2e -v
```

## 7. 安全说明

- API Key 全程仅存在于进程环境变量，扫描全部项目文件确认未落盘；
- 报告与 JUnit 文件不含密钥；日志组件不记录 Authorization 头。
