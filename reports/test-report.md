# PurePyAgent 测试报告

- 生成日期：2026-08-17（缓存友好检查点压缩版）
- 环境：Windows / Python 3.14.6 / uv 0.12.5 / Flask 3.1.3 / SQLite(WAL)
- 真实 LLM：DeepSeek `deepseek-v4-flash`（OpenAI 兼容协议，思考模式）
- 覆盖分支：`main`（自研 THOUGHT/TOOL/ANSWER 文本协议）与 `feature/native-function-calling`（OpenAI 原生 function calling）

## 1. 总体结果

| 套件 | 分支 | 模式 | 用例 | 通过 | 跳过 | 失败 | 耗时 |
|---|---|---|---|---|---|---|---|
| main-offline | main | MockLLM 离线 | 97 | 91 | 6 | 0 | 8.10s |
| main-e2e | main | 真实 DeepSeek | 6 | 6 | 0 | 0 | 92.63s |
| feature-offline | feature | MockLLM 离线 | 108 | 102 | 6 | 0 | 12.56s |
| feature-e2e | feature | 真实 DeepSeek（原生 function calling） | 6 | 6 | 0 | 0 | 35.49s |
| **合计** | | | **217** | **205** | **12** | **0** | — |

JUnit 明细：
- `reports/main-offline-junit.xml`
- `reports/main-e2e-junit.xml`
- `reports/feature-offline-junit.xml`
- `reports/feature-e2e-junit.xml`

## 2. 长对话压缩测试（缓存友好检查点方案）

压缩策略：从 `context_compress_start_turns=6` 轮起，每 `context_compress_interval=6` 轮压缩一次；检查点之间**复用冻结摘要**，只把新轮次追加在末尾，前缀逐 token 不变，prompt 缓存连续命中；只有检查点轮断一次。摘要内稳定的旧对话摘要在前，易变 `[动态数据]`（最近天气/检索、待办快照）在消息最末尾。

### 2.1 离线模拟（`tests/integration/test_long_conversation.py` / `test_long_conversation_native.py`）

| 场景 | 配置 | 断言要点 | 结果 |
|---|---|---|---|
| 12 轮连续"记待办：任务N" + 追问 | start=6, interval=6 | 第 6 轮首次压缩；第 7~11 轮每次 LLM 请求前缀与上一轮完全一致（缓存连续命中）；第 12 轮前缀才断一次；compression 事件恰好 2 次（reason=checkpoint）；`[动态数据]` 在摘要末尾且保留 `#1 任务1` | ✅ main / ✅ feature |
| 压缩后带工具追问 | 12 轮后问"我的待办有什么？" | 复用第 12 轮摘要（前缀连续命中），todo list 结果 total=12 | ✅ main / ✅ feature |
| 8 轮、仅 token 预算触发 | start=100, budget=700(main)/400(feature) | 不等到检查点即应急压缩；`#1 任务1` 保留；当前轮原文保留；reason=budget | ✅ main / ✅ feature |
| 检查点摘要冻结与替换 | 6 轮后追加第 7 轮 | 第 7 轮摘要内容与第 6 轮逐字相同；旧摘要被替换而非追加（仅 1 条 summary 消息） | ✅ main / ✅ feature |

### 2.2 真实长对话（`tests/e2e/test_real_deepseek.py::test_e6_long_conversation_compression_real`）

- 6 轮真实"记待办：任务N"（第 6 轮为检查点）+ 追问"我最开始记的待办是什么？"
- 断言：待办 ≥5 条且包含最早"任务1"；追问回答包含"任务1"；第 6 轮 trace 含 `reason=checkpoint` 的 compression 事件且 `before_tokens > after_tokens`
- 结果：✅ main（文本协议）/ ✅ feature（原生 function calling）
- 备注：真实模型在多轮序列中偶发重复/漏记某一条任务，故 e2e 只锁定"压缩后早期记忆保留"这一关键断言，不把具体待办数量写死。

## 3. 真实 DeepSeek e2e 场景（两分支各 6 个）

| # | 场景 | main（文本协议） | feature（原生 FC） |
|---|---|---|---|
| E1 | 多工具链：calculator(1+2*3=7) + weather + todo | ✅ | ✅（模型一次返回 3 个 tool_calls，批量执行） |
| E2 | 纯对话记忆追问（"我叫什么名字？"→ 小明） | ✅ | ✅ |
| E3 | 带工具追问：改刚才的待办为"买两瓶牛奶" | ✅ | ✅ |
| E4 | 双窗口隔离：写周报 / 买牛奶，续聊互不可见 | ✅ | ✅ |
| E5 | search 工具真实检索周报模板 | ✅ | ✅ |
| E6 | 长对话检查点压缩 + 早期记忆 | ✅ | ✅ |

## 4. 测试中发现并修复的问题

1. **并行 tool_calls 被丢弃**（feature）：模型一次返回多个 `tool_calls` 时旧实现只执行第一个。→ 批量执行并按 `tool_call_id` 配对回传；超出轮次预算的调用记失败结果保持协议完整。
2. **`reasoning_content` 未回传**（feature）：DeepSeek 思考模式要求历史 assistant 消息都携带 `reasoning_content`（可为空），否则 400。→ 原生引擎始终回传该字段。
3. **滑动窗口压缩每轮重算摘要**（两分支）：缓存前缀每轮都变。→ 检查点式冻结摘要：第 6 轮起每 6 轮压一次，检查点之间前缀不变；易变 `[动态数据]` 移到摘要最末尾；token 预算超限仅作应急压缩。
4. **同一 run 内二次压缩**：同一轮的工具回灌迭代会再次满足检查点条件，导致摘要在一轮内变化。→ `compressed_at_run_id` 守卫，每 run 只压缩一次。

对应回归测试：
- `test_long_conversation_checkpoint_compression_and_prefix_cache`（main）
- `test_native_long_conversation_checkpoint_compression_and_prefix`（feature）
- `test_checkpoint_compression_freezes_summary_and_keeps_prefix`（main）
- `test_parse_multiple_tool_calls_as_batch` / `test_native_batch_tool_calls_executed_together`（feature）
- `test_map_answer_without_thought_keeps_empty_reasoning_field`（feature）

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
| 基础压缩（缓存友好） | 12 轮长对话检查点模拟 + 前缀连续性断言 + 预算应急 + E6 真实 | ✅ |
| 异常处理 | 400/404/502/504/500 + 工具异常回灌 + 解析降级 | ✅ |
| trace / 执行日志 | trace 事件序列断言 + JSON lines 日志 | ✅ |
| 测试用例构建 | 本报告 4 套件 217 用例 | ✅ |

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
