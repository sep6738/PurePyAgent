# AGENT.md — 项目开发自导指南（浓缩版）

> 本文件是编码期间的自我指导。完整设计以 `docs/design.md`（v0.3 定稿）为准，API 契约以 `docs/API.md` 为准。冲突时以设计文档为准。

## 1. 项目一句话目标

**从零实现一个纯后端、单用户、最小可用的 Agent 服务**：不用任何 Agent 框架，自研 Agent Runtime（主循环 / 工具注册调度 / LLM 输出解析 / session / context），通过 Flask HTTP API 对外服务，SQLite 持久化，默认用 DeepSeek `deepseek-v4-flash`。

## 2. 核心需求（来自 Question.md，必须全部满足）

- **禁用 Agent 框架**：主流程不得依赖 langgraph / openhands / openclaw 等；核心 Runtime 全部自研。
- **四步主循环**：接收输入 → LLM 决策（直接回复 or 调工具）→ 执行工具 → 依据结果继续 loop 或返回最终答案。
- **工具系统**：
  - 至少 3 个工具：`calculator`、`search`（mock）、`todo`（per-session）、`weather`（mock）。
  - 注册机制：每个工具含 name / description / 参数 JSON Schema；LLM 基于 Schema 自主决策。
  - 自研 LLM 输出解析：提取思考过程（THOUGHT）、工具调用（TOOL）、最终答案（ANSWER）。
- **session 管理**：多窗口 = 多 session；可随时续聊；彼此完全隔离（历史、todo 均隔离）。
- **context 管理**：最大轮次限制；记住历史状态；支持纯对话追问和带工具追问；基础压缩。
- **工程要求**：基本异常处理；工具调用 trace / 执行日志；构建测试用例覆盖以上功能。

## 3. 硬性边界与限制（禁止违反）

1. **主分支不传 OpenAI `tools` 参数**，决策完全走自研文本协议 `THOUGHT / TOOL / ANSWER` + 自研解析器。
2. **原生 function calling 只在分支 `feature/native-function-calling` 实现**，不得混入 main。
3. **单用户系统**：无登录 / 注册 / 鉴权 / user 表；API 不带任何用户标识；`sessions` 表无 `user_id`。
4. **纯后端**：不做前端；Web 框架只用 Flask；启动只用 `flask run`（根目录 `wsgi.py` 提供 app）；不引入 waitress / gunicorn / FastAPI / OpenAPI 自动文档。
5. **LLM 固定 DeepSeek `deepseek-v4-flash`**：适配器模式（`LLMAdapter → OpenAICompatibleAdapter → DeepSeekAdapter`），配置入口在 `app/config.py` + `config.toml`；`DEEPSEEK_API_KEY` 只能走环境变量，绝不进代码 / 配置 / 日志。
6. **MVP 范围**：`POST /messages` 同步阻塞直到 loop 完成；不做流式 SSE；不做 session 归档 / 过期；压缩用确定性摘要（不额外调 LLM）。
7. **安全**：calculator 禁用 `eval`，自研 tokenizer + 调车场算法。
8. **依赖白名单**：运行期仅 `flask`、`httpx`、`pydantic`；开发期仅 `pytest`、`ruff`。不加任何 Agent 框架或其它重依赖。
9. Python 固定 **3.14**；虚拟环境固定项目根目录 **`.venv/`**；依赖用 **uv** 管理，`uv.lock` 入库。

## 4. 工具与依赖清单

| 类别 | 工具/依赖 | 用途 |
|---|---|---|
| 解释器 | Python 3.14（uv 托管） | 运行 |
| 包管理 | uv（`uv sync` / `uv run`） | 依赖、虚拟环境、命令入口 |
| 版本管理 | git | main + feature 分支，tag 里程碑 |
| Web | Flask | 唯一 Web 框架，`flask run` 启动 |
| HTTP 客户端 | httpx | 直连 DeepSeek Chat Completions（OpenAI 规范） |
| 校验 | pydantic | 请求校验 + 工具参数 JSON Schema |
| 存储 | 标准库 `sqlite3` | WAL 模式；sessions/messages/runs/tool_calls/todos/trace_events |
| 配置 | 标准库 `tomllib` | 读取根目录 `config.toml`，环境变量覆盖 |
| 测试 | pytest | 单测 / 集成（Flask test_client + MockLLM） |
| 代码质量 | ruff | lint / format |

## 5. 关键设计速记

- **状态机**：`IDLE → REASONING → (TOOL_EXECUTING → REASONING)* → RESPONDED`；一次用户消息 = 一个 `run`；`rounds` = 工具执行次数，上限 `agent.max_tool_rounds_per_run`（默认 5）。
- **工具执行链**：name 校验 → JSON Schema 校验 → 执行（超时保护）→ 异常捕获；任何失败包装为 `ToolResult{ok:false, error}` **回灌给 LLM**，绝不直接抛给用户。
- **解析容错链**：THOUGHT/TOOL/ANSWER 分块解析 → 坏格式回灌重试 1 次 → 仍失败降级：原文当 ANSWER 返回（trace 标 `parse_fallback`）。TOOL 与 ANSWER 并存时优先 TOOL。
- **Context 组装（缓存友好）**：system（角色 + 协议 + 工具 schema，永不裁剪）+ **冻结的历史摘要** + 检查点之后的原始轮次。
- **检查点压缩（确定性）**：从 `context_compress_start_turns`（6）轮起，每 `context_compress_interval`（6）轮压缩一次；检查点之间复用同一条冻结摘要，**前缀不变、prompt 缓存连续命中**，只有检查点轮断一次。摘要内稳定旧对话在前，易变 `[动态数据]`（最近天气/检索、待办快照）在消息最末尾；token 预算（8000）超限才做应急压缩。单条工具结果超 `tool_result_max_chars`（2000）截断；压缩后追问不得丢关键信息（如 todo_id）。
- **Session**：`session_id`（UUID）唯一维度；per-session 锁串行化同会话写入；删除会话级联删除全部关联数据；SQLite 持久化，重启不丢。
- **可观测**：运行日志 JSON lines 到 `logs/agent.log`（禁记 API key）；trace 事件写 SQLite，`GET /runs/{run_id}` 可完整回放。
- **配置优先级**：`config.toml` 默认 < 环境变量覆盖；参数均可调，改配置不须改代码。
- **异常分层**：HTTP 400/404/502/500 + 统一 `{"error": {code, message, detail}}`；单次失败绝不崩进程，session 状态保持可续。

## 6. 目录与入口约定

```
PurePyAgent/
├─ .venv/                    # uv 创建，git 忽略
├─ .python-version           # 3.14
├─ config.toml               # 可调参数（入库）
├─ pyproject.toml / uv.lock  # 依赖（入库）
├─ wsgi.py                   # from app.main import create_app; app = create_app()
├─ app/
│  ├─ main.py                # create_app() 工厂
│  ├─ config.py              # config.toml + env 覆盖 + provider 适配器选择
│  ├─ api/                   # sessions / messages / tools 路由
│  ├─ runtime/               # loop / engine / text_engine / registry / context / session / trace / errors
│  ├─ llm/                   # base / adapters / mock
│  ├─ store/                 # db / repo
│  └─ tools/                 # base / calculator / search / todo / weather
├─ tests/                    # unit / integration / e2e（e2e 手动）
└─ docs/                     # design.md / API.md
```

- 启动：`uv run flask run --host 127.0.0.1 --port 8000`（自动发现根目录 wsgi.py）
- 测试：`uv run pytest`（默认离线，MockLLM）；真实 DeepSeek e2e 用 `uv run pytest -m e2e -v`（需环境变量 `DEEPSEEK_API_KEY`，未设置自动 skip）
- Git：`main`（文本协议）与 `feature/native-function-calling`；提交规范 `feat/fix/docs/test/refactor/chore: 摘要`

## 7. API 契约速记（`/api/v1`，端口 8000，无鉴权）

- `GET /healthz`、`GET /api/v1/tools`
- `POST /api/v1/sessions` / `GET /api/v1/sessions` / `GET /api/v1/sessions/{id}` / `DELETE /api/v1/sessions/{id}`
- `GET /api/v1/sessions/{id}/messages`、`POST /api/v1/sessions/{id}/messages`（同步阻塞，返回 run_id / final_answer / tool_calls / usage）
- `GET /api/v1/sessions/{id}/runs`、`GET /api/v1/runs/{run_id}`（含 trace）
- `GET /api/v1/sessions/{id}/todos`

## 8. 验收对照（做完必须逐条自查）

依赖清单无 Agent 框架；主循环四步可被 trace 证明；≥3 工具且注册 Schema 生效；解析器覆盖思考/工具/答案；双 session 交替对话隔离；轮次上限生效；纯对话与带工具追问均通过；基础压缩不丢关键信息；异常路径全覆盖；trace/日志可回放；`uv run pytest` 全绿；`uv run flask run` 可启动；`docs/API.md` 与实现一致。
