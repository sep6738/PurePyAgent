# PurePyAgent 设计文档（v0.3，已定稿）

> 项目：从零实现一个最小可用 Agent
> 本文档为纯后端实现的系统设计定稿版，后续编码以本文档为准。

**版本历史**

| 版本 | 变更 |
|---|---|
| v0.1 | 初稿：Python 3.14 / uv / git / SQLite / 主分支自研解析 / 原生 function calling 独立分支 |
| v0.2 | Web 框架改 Flask；根目录 `.venv`；取消用户概念（单用户、无 users 表、无鉴权）；默认 DeepSeek + 适配器配置入口；API 文档手写 |
| **v0.3** | **DeepSeek 固定 `deepseek-v4-flash` 模型；只使用 `flask run` 启动（不引入 waitress/gunicorn）；可调参数写入项目根目录 `config.toml`（环境变量可覆盖）；确认 todo per-session、纳入 weather、同步阻塞 `/messages`、确定性压缩、端口 8000、前缀 `/api/v1`、主分支不传 `tools` 参数；不做 session 归档/过期** |

---

## 1. 背景与目标

在不使用任何现成 Agent 框架（langgraph / openhands / openclaw 等）的前提下，用 Python 3.14 从零实现一个**纯后端、最小可用、单用户**的 Agent 服务：

- 核心 Agent Runtime（主循环、工具注册与调度、LLM 输出解析、session、context）全部自研；
- 提供清晰的 HTTP API 与手写 API 文档，供外部集成测试；
- 使用 SQLite 持久化会话历史；
- 默认且固定接入 **DeepSeek（模型 `deepseek-v4-flash`）**，LLM 接入采用适配器模式；
- 主分支使用**自研输出协议解析**；OpenAI 原生 function calling 作为独立 git 分支实现。

---

## 2. 技术决策（定稿）

| 项 | 决策 | 说明 |
|---|---|---|
| 语言 | Python **3.14**（`.python-version` 固定） | 由 uv 安装管理 |
| 项目管理 | git | 仓库初始化、分支策略见 §9 |
| 依赖管理 | **uv** | `uv init` + `pyproject.toml` + `uv.lock` 入库 |
| 虚拟环境 | **项目根目录 `.venv/`** | uv 创建，`.gitignore` 排除，不入库 |
| 形态 | 纯后端 HTTP 服务，无前端 | 文档即接口契约 |
| Web 框架 | **Flask** | 同步模型与 sqlite3/httpx 天然匹配 |
| 启动方式 | **只用 `flask run`**（Flask 内置开发服务器） | 不引入 waitress / gunicorn / 其它 WSGI 服务器 |
| 配置文件 | **根目录 `config.toml`** | 所有可调参数集中在此，环境变量可覆盖（仅 API Key 等敏感项只用环境变量），见 §5.11 |
| API 文档 | **手写 `docs/API.md`**（Flask 无自动 OpenAPI） | 定稿后由本文档 §7 拆出，含 curl 示例 |
| 用户模型 | **无用户概念** | 单用户系统：无登录/注册/鉴权/用户表，API 不携带任何用户标识 |
| LLM provider | **DeepSeek** | 适配器模式，默认 provider |
| LLM 模型 | **固定 `deepseek-v4-flash`** | 只使用该模型，不提供其它 DeepSeek 模型选项 |
| LLM 协议 | **OpenAI Chat Completions 规范** | DeepSeek 兼容该规范；适配器统一请求/响应格式 |
| LLM SDK | **httpx** 直连 HTTP API | 不引入 provider 官方 SDK |
| 存储 | **SQLite**（标准库 `sqlite3`，WAL 模式） | 存 sessions / messages / runs / tool_calls / todos / trace，**无 user 表** |
| 主分支决策机制 | **自研文本输出协议 + 自研解析器** | 主分支**不传 `tools` 参数**（已确认） |
| 原生 function calling | 独立分支 `feature/native-function-calling` | 通过统一抽象让分支差异最小化，见 §5.6 |
| 服务模式 | **同步阻塞式 API** | 一次 POST 阻塞至整个 Agent loop 完成并返回最终结果（已确认）；SSE 后续再做 |
| session 生命周期 | **不做归档/过期**（已确认） | session 永久可用，可随时续聊；仅提供删除 |

运行时依赖：`flask`、`httpx`、`pydantic`
开发依赖：`pytest`、`ruff`

> 风险提示：Python 3.14 较新，M0 必须验证 pydantic/httpx 在 3.14 下的 wheel 可用性；Flask 为纯 Python 包，风险低。若个别包缺 wheel，锁定次新兼容版本，不降 Python 大版本。

---

## 3. 需求回溯与验收映射

| # | 题目要求 | 本设计落点 | 验收标准 |
|---|---|---|---|
| R1 | 从零完成，禁用 Agent 框架 | 主循环/注册/解析/session/context 全自研；依赖清单不含任何 Agent 框架 | 代码走查 + `uv lock` 审查 |
| R2.1 | 四步主循环 | AgentLoop 状态机 §5.1 | mock LLM 集成测试断言循环步数 |
| R2.2 | ≥3 个工具 | calculator / search(mock) / todo / weather(mock) §5.3 | 工具单测 + 注册后 schema 可见 |
| R2.3 | 注册机制（名称/描述/Schema） | ToolRegistry §5.2 | 注册、重复注册、未注册调用测试 |
| R2.4 | LLM 输出解析（思考/工具调用/最终答案） | OutputParser §5.5 | 解析单测覆盖全部形态与坏例 |
| R2.5 | 多窗口独立 session、随时续聊 | SessionManager + SQLite §5.7 | 双窗口交替对话隔离测试 |
| R2.6 | context 最大轮次限制 | `max_tool_rounds_per_run` + 检查点压缩 §5.8 | 小参数值下强制终止测试 |
| R2.7 | 记住状态、支持追问（纯对话/带工具） | 冻结摘要 + 尾部原始轮次 + todo 持久化 §5.8 | 追问用例矩阵 §8 |
| R2.8 | 基础压缩 | 检查点式确定性摘要 + 应急预算压缩 + 长结果截断 §5.8 | 压缩触发、前缀稳定与信息不丢测试 |
| R2.9 | 基本异常处理 | 统一错误模型与降级链 §5.9 | 异常路径测试 |
| R2.10 | 工具 trace / 执行日志 | trace 表 + 结构化日志 §5.10 | trace 事件序列回放断言 |
| R3 | 测试用例构建 | §8 | 全部用例可通过 `uv run pytest` |

---

## 4. 总体架构

### 4.1 模块图

```
┌────────────────────────── HTTP 层（Flask，仅 flask run）──────────────┐
│  /api/v1/...       请求校验(Pydantic)        统一错误响应             │
└───────────────────────────────┬───────────────────────────────────────┘
                                ▼
┌──────────────────────── Agent Runtime（自研核心）─────────────────────┐
│ AgentLoop（状态机：输入→决策→执行→再决策→输出）                         │
│   ├─ DecisionEngine（策略抽象）                                       │
│   │     ├─ TextProtocolEngine（主分支：自研协议+解析器）               │
│   │     └─ FunctionCallingEngine（feature 分支：OpenAI tool_calls）   │
│   ├─ ToolRegistry（注册/校验/分发）                                    │
│   ├─ ContextBuilder / Compressor（上下文组装与压缩）                   │
│   ├─ SessionManager（会话生命周期）                                    │
│   └─ Tracer（trace 事件 + 运行日志）                                   │
└───────┬───────────────┬───────────────┬───────────────┬───────────────┘
        ▼               ▼               ▼               ▼
   LLMAdapter       SQLiteStore       工具集            Config
 (适配器注册表)    (sqlite3+WAL)   calculator/search   (config.toml
  DeepSeek(默认)                    /todo/weather       + env 覆盖)
  deepseek-v4-flash
```

### 4.2 一次请求的时序（主分支）

```
POST /sessions/{sid}/messages
  → SessionManager.load(sid)
  → 保存 user 消息，创建 run
  → loop（rounds ≤ max_tool_rounds_per_run）:
      ContextBuilder.build(history) → OpenAI 规范 messages
      LLMAdapter.chat(...)           → trace(llm_request/response)
      OutputParser.parse(content)    → trace(parse_result)
      ├─ 最终答案: 保存 assistant 消息 → 完成 run → 返回
      └─ 工具调用: 校验注册/Schema
                  执行 handler（超时/异常捕获）
                  保存 assistant 消息 + tool_call 记录 + tool 结果消息
                  rounds += 1 → 继续 loop
  → 返回 run_id / final_answer / tool_calls / usage / trace 摘要
```

### 4.3 仓库结构（规划）

```
PurePyAgent/
├─ .venv/                    # 项目虚拟环境（uv 创建，git 忽略）
├─ .python-version           # 3.14
├─ config.toml               # ★ 可调参数配置文件（入库，含默认值）
├─ pyproject.toml            # uv 管理
├─ uv.lock                   # 提交入库
├─ wsgi.py                   # Flask 入口（app = create_app()），供 flask run 自动发现
├─ .gitignore                # .venv/ data/ logs/ .env 等
├─ README.md                 # 启动/测试/API 入口说明
├─ docs/
│  ├─ design.md              # 本文档
│  └─ API.md                 # 手写 API 文档（含 curl 示例）
├─ app/
│  ├─ main.py                # Flask app 工厂 create_app()
│  ├─ config.py              # 读取 config.toml + 环境变量覆盖 + provider 适配器选择
│  ├─ api/
│  │  ├─ sessions.py         # 会话路由
│  │  ├─ messages.py         # 消息/run 路由
│  │  └─ tools.py            # 工具/待办查询路由
│  ├─ runtime/
│  │  ├─ loop.py             # AgentLoop 状态机
│  │  ├─ engine.py           # DecisionEngine 抽象
│  │  ├─ text_engine.py      # 主分支：文本协议 + 解析器
│  │  ├─ registry.py         # 工具注册表
│  │  ├─ context.py          # ContextBuilder + Compressor
│  │  ├─ session.py          # SessionManager
│  │  ├─ trace.py            # Tracer / 日志
│  │  └─ errors.py           # 异常与错误码
│  ├─ llm/
│  │  ├─ base.py             # LLMAdapter 抽象 + LLMResponse 规范化
│  │  ├─ adapters.py         # DeepSeekAdapter / OpenAICompatibleAdapter + 注册表
│  │  └─ mock.py             # MockLLM（测试用，按脚本出牌）
│  ├─ store/
│  │  ├─ db.py               # 连接/WAL/建表
│  │  └─ repo.py             # sessions/messages/runs/tool_calls/trace DAO
│  └─ tools/
│     ├─ base.py             # Tool 接口 + ToolResult
│     ├─ calculator.py
│     ├─ search.py
│     ├─ todo.py
│     └─ weather.py
└─ tests/                    # 与 §8 用例矩阵一一对应
   ├─ unit/  ├─ integration/  └─ e2e/（真实 LLM，手动/标记跳过）
```

---

## 5. 核心设计

### 5.1 AgentLoop 状态机

```
IDLE → REASONING → (TOOL_EXECUTING → REASONING)* → RESPONDED
```

- 一次用户消息 = 一个 `run`；
- `rounds` 定义为**工具执行次数**，上限 `max_tool_rounds_per_run`（config.toml，默认 5）；
- 终止条件：① 解析出最终答案；② 达到 rounds 上限；③ 不可恢复异常；
- 达到上限时：不再额外调用 LLM（控成本），run 状态置 `max_rounds_reached`，返回固定说明"本次任务步骤过多，请简化需求后重试"。

**伪代码契约：**

```python
class AgentLoop:
    def run(self, session_id: str, user_input: str) -> RunResult:
        # 1. 校验 session
        # 2. 持久化 user 消息，创建 run
        # 3. while rounds < config.max_tool_rounds_per_run:
        #      messages = context.build(...)          # §5.8
        #      resp    = llm.chat(messages)           # §5.4
        #      decision = engine.parse(resp)          # §5.5 / §5.6
        #      if decision.is_final_answer: break
        #      result = registry.execute(decision)    # §5.2，异常转为 ToolResult
        #      保存 assistant/tool 消息与 trace
        # 4. 完成 run，返回 RunResult
```

### 5.2 工具系统

**工具定义（注册元数据）：**

```python
class Tool:
    name: str                    # 唯一，如 "calculator"
    description: str             # 给 LLM 看的能力描述与使用时机
    parameters: dict             # JSON Schema（Pydantic 生成）
    def execute(self, args: dict, session_id: str | None) -> ToolResult
```

**ToolRegistry：**

```python
register(tool) / unregister(name) / get(name) / list() / has(name)
schemas_for_llm() -> list[dict]   # 注入 system prompt（主分支）或 tools 参数（feature 分支）
```

执行链路：`name 校验 → JSON Schema 参数校验 → 执行（超时保护）→ 捕获异常`。
**任何执行失败都包装为 `ToolResult{ok:false, error}` 回灌 LLM**，由 LLM 决定重试/修正/向用户解释；工具异常绝不直接抛给用户。

### 5.3 工具清单（已确认）

| 工具 | 性质 | Schema 要点 | 实现要点 |
|---|---|---|---|
| `calculator` | 必做 | `{expression: string}` | 自研 tokenizer + 调车场算法，支持 `+ - * / % // ** ( )`；**禁用 eval** |
| `search` | 必做，mock | `{query: string, top_k?: int}` | 内置小型知识库（如 5~10 篇文档摘要），关键词匹配，返回 `[{title, snippet, url}]`，结果确定性、可测试 |
| `todo` | 必做，**per-session 隔离**（已确认） | `{action: add\|list\|done\|update\|delete, content?, todo_id?, due_date?}` | 落 SQLite `todos` 表；支持"带工具的追问"（改/查/完成） |
| `weather` | **纳入 MVP**（已确认） | `{city: string}` | mock 城市天气表（北京/上海/深圳/杭州等），未知城市返回友好错误让 LLM 转述 |

### 5.4 LLM 接入：适配器模式 + DeepSeek 固定配置

**统一配置入口**：`app/config.py` 读取 `config.toml`，`app/llm/adapters.py` 维护 provider 注册表。

```python
class LLMAdapter(Protocol):
    name: str
    def chat(self, messages: list[dict], *, tools: list[dict] | None,
             temperature: float, max_tokens: int | None) -> LLMResponse

class OpenAICompatibleAdapter(LLMAdapter):
    # 所有 OpenAI 规范端点共用的实现：
    #   POST {base_url}/chat/completions
    #   Authorization: Bearer $api_key
    # 超时 + 重试（网络错误/429/5xx 重试 1 次，退避 1s）

class DeepSeekAdapter(OpenAICompatibleAdapter):
    # DeepSeek 默认配置：base_url=https://api.deepseek.com/v1
    #                  model=deepseek-v4-flash（固定，只使用该模型）
    #                  api_key 来自环境变量 DEEPSEEK_API_KEY
```

**Provider 注册表：**

| `llm.provider`（config.toml） | Adapter | 说明 |
|---|---|---|
| `deepseek`（默认，本项目固定使用） | `DeepSeekAdapter` | `base_url`、`model=deepseek-v4-flash` 从 config.toml 读取；Key 只从环境变量 `DEEPSEEK_API_KEY` 读取 |
| `openai` / `custom` | `OpenAICompatibleAdapter` | 保留适配能力（OpenAI 规范兼容端点），配置同样走 config.toml；不作为本项目默认路径 |

**设计要点：**

- 无论哪个 provider，`LLMResponse` 都规范化为：`content`、`tool_calls`（原生模式）、`reasoning`（兼容字段，如有）、`finish_reason`、`usage`、`raw_preview`；
- **主分支调用时不传 `tools` 参数**（已确认，决策完全来自文本协议）；`tools` 字段仅供 feature 分支使用；
- 换 provider/参数只改 `config.toml` 或环境变量，不改代码。

### 5.5 决策协议与解析（主分支，自研）

System prompt 规定输出协议（完整模板见附录 A）：

```
需要调用工具时：
THOUGHT: <思考过程>
TOOL: {"name": "<工具名>", "args": {<合法 JSON>}}

直接回答时：
THOUGHT: <思考过程>
ANSWER: <给用户的最终回答>
```

**解析规则（OutputParser）：**

1. 用分块正则提取 `THOUGHT / TOOL / ANSWER` 三段；
2. `TOOL` 存在 → 解析 JSON → 校验 `name` 已注册、`args` 为对象 → 产出 `ToolCallDecision(name, args, thought)`；
3. 否则 `ANSWER` 存在 → `FinalAnswerDecision(text, thought)`；
4. 两者同时出现 → **优先 TOOL**（视为"说明 + 调用"，结果回灌后继续 loop）；
5. 无法解析 → 回灌一条"格式错误 + 原文"消息，重试 1 次；仍失败 → **降级**：原文视为 ANSWER 直接返回，trace 标记 `parse_fallback`。

**思考过程的使用：** 存入消息 `meta.thought`，进入 trace；检查点摘要内的 THOUGHT 被丢弃（省 token，不影响正确性）。

### 5.6 原生 function calling（独立 git 分支）

分支：`feature/native-function-calling`（基于 main 创建）。

抽象接口保证分支差异最小：

```python
class DecisionEngine:
    def build_llm_request(self, system: str, tools: list[dict], history) -> dict
    def parse(self, resp: LLMResponse) -> Decision
```

| 关注点 | main（TextProtocolEngine） | feature（FunctionCallingEngine） |
|---|---|---|
| tools 传入 | 工具 schema 写入 system prompt | 作为 `tools` 参数传入 |
| 决策输出 | 文本协议 | `message.tool_calls[]` |
| 思考过程 | 文本 THOUGHT | `resp.reasoning`（兼容字段，如有） |
| tool 结果回灌 | `user` 消息，内容 `[工具结果] name(args) => ...` | 标准 `assistant(tool_calls) + tool(tool_call_id)` 消息对 |
| 历史持久化 | 相同 canonical 结构，仅 wire 映射不同 | 同左 |

AgentLoop、Registry、Session、Context、存储、API 在分支间**零改动**。合并策略：feature 分支演示验收后可决定是否合入 main（合入时引擎按配置选择，默认仍走文本协议）。

### 5.7 Session 管理（单用户，无鉴权）

- 系统从始至终只有一个使用者，**无用户表、无登录/注册/鉴权**，API 不携带任何用户标识；
- 会话以 `session_id`（UUID，服务端生成）为唯一维度；"窗口" = 一个 session；
- 会话历史、todo、轮次统计**全部按 session 隔离**；
- **不做归档/过期**（已确认）：session 永久可用，可随时续聊；仅提供 `DELETE` 级联删除（历史、runs、tool_calls、todos，SQLite 外键 `ON DELETE CASCADE`）；
- 同一 session 并发写：进程内 per-session 锁串行化，不同 session 可并行；
- 所有历史均持久化到 SQLite（§6），服务重启不丢。

**验收场景（题目原例）：**
创建 session1（查天气+记待办）、session2（写周报+记待办）；交替发送消息后：
- session1 的 `/messages` 与 `/todos` 只含窗口 1 内容；
- session2 续写周报时上下文完整，且看不到 session1 的待办。

### 5.8 Context 构建与基础压缩（确定性，缓存友好）

**Context 组成（优先级从高到低）：**

| 内容 | 来源 | 处理 |
|---|---|---|
| System：角色 + 输出协议（主分支）+ 工具 schema | 每次动态生成 | 永不裁剪 |
| 冻结的历史摘要（`role=summary` 消息） | 检查点压缩产生，落 SQLite | 检查点之间复用同一行，**内容不变** |
| 检查点之后的原始轮次 | SQLite | 只在末尾追加 |
| 最新用户消息 | 请求 | 永远完整，位于末尾 |

**单轮在 OpenAI 消息中的形态（主分支）：**

```
user:        "查一下北京天气"
assistant:   "THOUGHT: ...\nTOOL: {...}"        # 含 meta.thought / meta.tool_request
user:        "[工具结果] weather({'city':'北京'}) => 晴, 25℃"   # role=user 回灌
assistant:   "THOUGHT: ...\nANSWER: 北京今天晴，25℃。"
```

**检查点压缩（缓存友好）：**

| 配置键 | 默认 | 语义 |
|---|---|---|
| `agent.max_tool_rounds_per_run` | 5 | 单次请求内部工具循环硬上限 |
| `agent.context_compress_start_turns` | 6 | 从第 6 轮开始压缩（首个检查点） |
| `agent.context_compress_interval` | 6 | 之后每 6 轮压缩一次 |
| `agent.context_token_budget` | 8000 | 超预算时的应急压缩（估算 token，字符数/4） |
| `agent.tool_result_max_chars` | 2000 | 单条工具结果最大长度（头尾截断） |

压缩规则（确定性，**不额外调用 LLM**）：

1. **只攒不压**：检查点之间的轮次不重新压缩，只把新轮次追加在冻结摘要之后——前缀逐 token 不变，prompt 缓存连续命中；
2. **检查点轮**（第 6、12、18… 轮）把当前轮之前的所有轮次折叠成一条新的冻结摘要（旧摘要行替换删除），当前轮原文保留——缓存只在这一轮断一次；
3. 摘要内部按稳定性排序：**前面是稳定的逐轮旧对话摘要，最末尾才是易变的 `[动态数据]`**（最近天气/检索、待办快照）：

   ```
   [历史摘要]
   - 用户: "北京天气"；调用 weather: 晴 25℃；回复: "北京晴..."
   - 用户: "记待办"；调用 todo: todo#3 买牛奶；回复: "已记录"
   [动态数据]
   最近天气: 晴 25℃
   待办: todo#3 买牛奶(pending)；todo#4 写周报(pending)
   ```

4. 动态数据在检查点时快照并冻结；检查点之间待办的增删改出现在尾部原始轮次中，不影响前缀；
5. token 预算超限时做**应急压缩**（立即生成新摘要，允许断一次缓存，安全兜底）；
6. 超长工具结果截断，保留头尾并标注 `...（已截断）`；压缩后追问不得丢关键信息（如 todo_id）。

### 5.9 异常处理与错误模型

| 层 | 异常 | 处理 |
|---|---|---|
| HTTP | 参数校验失败 | 400 `INVALID_REQUEST`，Pydantic 明细 |
| | session 不存在 | 404 `SESSION_NOT_FOUND` |
| | run 不存在 | 404 `RUN_NOT_FOUND` |
| LLM | 网络错误/超时/429/5xx | 重试 1 次 → 仍失败 run 置 `failed`，返回 502 `LLM_ERROR`（session 状态保持可续） |
| 解析 | 协议不合法 | 回灌重试 1 次 → 降级原文为 ANSWER（trace 标记） |
| 工具 | 未注册 / 参数不符 Schema | `ToolResult{ok:false}` 回灌 LLM 修正 |
| | handler 抛异常 / 超时 | 捕获转 `ToolResult{ok:false}`，Runtime 不崩溃 |
| 循环 | 达 rounds 上限 | run 置 `max_rounds_reached`，返回固定说明 |
| 系统 | 未预期异常 | 500 `INTERNAL_ERROR`，日志记录完整堆栈，不泄漏内部细节 |

**统一错误响应体：**

```json
{"error": {"code": "SESSION_NOT_FOUND", "message": "会话不存在", "detail": {"session_id": "xxx"}}}
```

### 5.10 Trace 与执行日志

- **运行日志**：JSON lines 输出到 `logs/agent.log`，字段 `ts / level / session_id / run_id / event / message`；API key 等敏感信息永不入日志；
- **Trace 事件**：写入 SQLite `trace_events`，一次 run 一个 `trace_id(=run_id)`：

| 事件 | 记录内容 |
|---|---|
| `llm_request` | 消息结构预览、估算 token、是否带 tools |
| `llm_response` | 原始输出（截断）、finish_reason、usage、latency_ms |
| `parse_result` | 决策类型、工具名、思考过程、重试次数、是否降级 |
| `tool_execute` | 工具名、入参、状态、结果预览、latency_ms |
| `final_answer` | 最终回复内容 |
| `compression` | 触发原因、压缩前后估算 token |
| `error` | 错误码、阶段、详情 |

验收：`GET /runs/{run_id}` 返回完整事件序列，可离线回放任意一次交互。

### 5.11 配置文件：`config.toml`（可调参数集中入口）

优先级：**`config.toml` < 环境变量覆盖**（同名大写下划线环境变量优先，便于测试注入小参数）。API Key 等敏感项**只允许**环境变量，绝不写入 config.toml。

**默认 `config.toml`（随仓库提交）：**

```toml
[server]
host = "127.0.0.1"
port = 8000

[llm]
provider = "deepseek"                                  # deepseek | openai | custom
deepseek_base_url = "https://api.deepseek.com/v1"
deepseek_model = "deepseek-v4-flash"                   # 固定模型
llm_timeout_seconds = 60
llm_temperature = 0.0

[agent]
max_tool_rounds_per_run = 5                            # 单请求工具循环上限
context_compress_start_turns = 6                       # 从第 6 轮开始压缩（检查点）
context_compress_interval = 6                          # 之后每 6 轮压缩一次
context_token_budget = 8000                            # 超预算时的应急压缩（估算 token）
tool_result_max_chars = 2000                           # 工具结果截断阈值
tool_timeout_seconds = 10                              # 单次工具执行超时

[storage]
db_path = "data/agent.db"
log_file = "logs/agent.log"
log_level = "INFO"
```

**环境变量覆盖映射（可选）：**

| 环境变量 | 覆盖的配置 |
|---|---|
| `DEEPSEEK_API_KEY` | 敏感项，必填；不进 config.toml、不进日志 |
| `AGENT_HOST` / `AGENT_PORT` | `server.host` / `server.port` |
| `LLM_PROVIDER` / `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` | `llm.*`（模型默认固定 `deepseek-v4-flash`） |
| `LLM_TIMEOUT_SECONDS` / `LLM_TEMPERATURE` | `llm.*` |
| `MAX_TOOL_ROUNDS_PER_RUN` / `CONTEXT_COMPRESS_START_TURNS` / `CONTEXT_COMPRESS_INTERVAL` / `CONTEXT_TOKEN_BUDGET` / `TOOL_RESULT_MAX_CHARS` / `TOOL_TIMEOUT_SECONDS` | `agent.*` |
| `DB_PATH` / `LOG_LEVEL` / `LOG_FILE` | `storage.*` |

---

## 6. 数据模型（SQLite DDL，无用户表）

```sql
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE sessions (
  id          TEXT PRIMARY KEY,            -- UUID
  title       TEXT,                        -- 用户创建时提供，或首条消息截断
  status      TEXT NOT NULL DEFAULT 'active',   -- active（不做归档/过期，仅逻辑保留）
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

CREATE TABLE messages (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id    TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  run_id        TEXT REFERENCES runs(id) ON DELETE SET NULL,
  seq           INTEGER NOT NULL,          -- 会话内顺序
  role          TEXT NOT NULL,             -- system | user | assistant | tool | summary
  content       TEXT NOT NULL,             -- canonical 文本（主分支协议原文/回答）
  name          TEXT,                      -- role=tool 时的工具名
  meta_json     TEXT NOT NULL DEFAULT '{}',
  -- meta 示例: {"thought": "...", "decision_type": "tool_request|answer",
  --            "tool_request": {"name": "...", "args": {...}},
  --            "tool_result": {"ok": true, "truncated": false},
  --            "summary_of_turns": [3, 7]}
  created_at    TEXT NOT NULL,
  UNIQUE(session_id, seq)
);

CREATE TABLE runs (
  id               TEXT PRIMARY KEY,       -- 一次用户消息 = 一个 run
  session_id       TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  user_message_id  INTEGER REFERENCES messages(id),
  final_message_id INTEGER REFERENCES messages(id),
  status           TEXT NOT NULL,          -- running | completed | max_rounds_reached | failed
  rounds           INTEGER NOT NULL DEFAULT 0,
  usage_json       TEXT,                   -- {"prompt_tokens":..., ...}
  error_code       TEXT,
  created_at       TEXT NOT NULL,
  finished_at      TEXT
);

CREATE TABLE tool_calls (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id         TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  message_id     INTEGER REFERENCES messages(id),   -- 触发调用的 assistant 消息
  seq            INTEGER NOT NULL,                  -- run 内顺序
  name           TEXT NOT NULL,
  arguments_json TEXT NOT NULL,
  status         TEXT NOT NULL,                     -- success | error
  result_json    TEXT,                              -- 成功结果（长结果截断）
  error          TEXT,
  latency_ms     INTEGER,
  created_at     TEXT NOT NULL
);

CREATE TABLE todos (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  content     TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'pending',      -- pending | done
  due_date    TEXT,
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

CREATE TABLE trace_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id  TEXT NOT NULL,
  run_id      TEXT NOT NULL,
  seq         INTEGER NOT NULL,          -- run 内顺序
  step        TEXT NOT NULL,             -- llm_decision | tool_execute | final_answer | error | compression
  event       TEXT NOT NULL,
  detail_json TEXT NOT NULL,             -- 详情（敏感内容截断）
  latency_ms  INTEGER,
  tokens      INTEGER,
  created_at  TEXT NOT NULL
);

CREATE INDEX idx_messages_session_seq ON messages(session_id, seq);
CREATE INDEX idx_sessions_updated      ON sessions(updated_at DESC);
CREATE INDEX idx_runs_session          ON runs(session_id, created_at DESC);
```

> 说明：`messages` 与 `runs` 互相引用，建表顺序为 sessions → messages → runs；上表语义先行，实施时用初始化脚本按正确顺序创建。

---

## 7. API 设计（集成测试契约，v0.3 定稿）

- Base URL：`http://127.0.0.1:8000`（已确认）
- 前缀：`/api/v1`（已确认）；JSON UTF-8；时间均为 ISO-8601 UTC
- **单用户系统：无鉴权、无任何用户标识字段**
- 分页：`limit`（默认 50，最大 200）/ `offset`
- `POST /sessions/{id}/messages` 为**同步阻塞**（已确认）：一个 HTTP 请求完成整个 Agent loop 后返回；客户端读超时建议 ≥ 120s
- 启动：只使用 `flask run`；API 文档手写维护于 `docs/API.md`，本文档 §7 即其草案，集成测试以 `docs/API.md` 为准

### 7.1 端点总览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | 存活检查（含当前 LLM provider / model） |
| GET | `/api/v1/tools` | 已注册工具及 Schema |
| POST | `/api/v1/sessions` | 创建会话（新窗口） |
| GET | `/api/v1/sessions` | 列出会话 |
| GET | `/api/v1/sessions/{session_id}` | 会话详情 |
| DELETE | `/api/v1/sessions/{session_id}` | 删除会话（级联） |
| GET | `/api/v1/sessions/{session_id}/messages` | 分页拉取历史消息 |
| POST | `/api/v1/sessions/{session_id}/messages` | 发送消息，同步执行 Agent loop |
| GET | `/api/v1/sessions/{session_id}/runs` | 会话的 run 列表 |
| GET | `/api/v1/runs/{run_id}` | run 详情（含完整 trace） |
| GET | `/api/v1/sessions/{session_id}/todos` | 会话待办（集成测试断言用） |

### 7.2 请求/响应示例

**创建会话**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/sessions \
  -H "Content-Type: application/json" \
  -d '{"title": "窗口1：查天气记待办"}'
```

```json
201
{
  "id": "8f14e45fceea4c7c9d0a1b2c3d4e5f60",
  "title": "窗口1：查天气记待办",
  "status": "active",
  "created_at": "2026-01-01T08:00:00Z",
  "updated_at": "2026-01-01T08:00:00Z",
  "message_count": 0
}
```

**发送消息（核心端点）**

```bash
curl -X POST http://127.0.0.1:8000/api/v1/sessions/{session_id}/messages \
  -H "Content-Type: application/json" \
  -d '{"content": "查一下北京天气，然后把「买牛奶」记到待办"}'
```

```json
201
{
  "run_id": "f7c1a9e2...",
  "session_id": "8f14e45f...",
  "status": "completed",
  "rounds": 2,
  "final_answer": "北京今天晴，25℃，已帮你把「买牛奶」加入待办（todo#7）。",
  "final_message_id": 12,
  "tool_calls": [
    {
      "id": 1, "name": "weather", "seq": 1,
      "arguments": {"city": "北京"}, "status": "success",
      "result": {"city": "北京", "weather": "晴", "temperature": 25},
      "error": null, "latency_ms": 2
    },
    {
      "id": 2, "name": "todo", "seq": 2,
      "arguments": {"action": "add", "content": "买牛奶"}, "status": "success",
      "result": {"todo_id": 7, "content": "买牛奶", "status": "pending"},
      "error": null, "latency_ms": 1
    }
  ],
  "usage": {"prompt_tokens": 1260, "completion_tokens": 180, "total_tokens": 1440},
  "duration_ms": 4380,
  "error": null
}
```

`status` 枚举：`completed`（正常结束）、`max_rounds_reached`（轮次上限）、`failed`（LLM/系统错误）。

**历史消息**

```bash
curl "http://127.0.0.1:8000/api/v1/sessions/{session_id}/messages?limit=20&offset=0"
```

```json
200
{
  "total": 8, "limit": 20, "offset": 0,
  "items": [
    {"id": 9,  "run_id": "f7c1a9e2...", "role": "user",      "content": "查一下北京天气，然后把「买牛奶」记到待办", "name": null, "meta": {}, "created_at": "..."},
    {"id": 10, "run_id": "f7c1a9e2...", "role": "assistant", "content": "THOUGHT: ...\nTOOL: {\"name\":\"weather\",...}", "name": null, "meta": {"decision_type": "tool_request", "thought": "..."}, "created_at": "..."},
    {"id": 11, "run_id": "f7c1a9e2...", "role": "tool",      "content": "晴, 25℃", "name": "weather", "meta": {"tool_result": {"ok": true}}, "created_at": "..."},
    {"id": 12, "run_id": "f7c1a9e2...", "role": "assistant", "content": "THOUGHT: ...\nANSWER: 北京今天晴...", "name": null, "meta": {"decision_type": "answer"}, "created_at": "..."}
  ]
}
```

**run 详情（trace 回放）**

```json
200
{
  "id": "f7c1a9e2...", "session_id": "8f14e45f...",
  "status": "completed", "rounds": 2, "usage": {...}, "error": null,
  "created_at": "...", "finished_at": "...",
  "trace": [
    {"seq": 1, "step": "llm_decision", "event": "llm_request",  "detail": {"estimated_tokens": 1300}, "latency_ms": null, "tokens": null, "created_at": "..."},
    {"seq": 2, "step": "llm_decision", "event": "llm_response", "detail": {"finish_reason": "stop", "raw_preview": "THOUGHT..."}, "latency_ms": 2100, "tokens": 1260, "created_at": "..."},
    {"seq": 3, "step": "llm_decision", "event": "parse_result", "detail": {"decision_type": "tool_call", "tool": "weather"}, "created_at": "..."},
    {"seq": 4, "step": "tool_execute", "event": "tool_result", "detail": {"name": "weather", "ok": true}, "latency_ms": 2, "created_at": "..."},
    {"seq": 5, "step": "final_answer", "event": "final_answer", "detail": {"content": "北京今天晴..."}, "created_at": "..."}
  ]
}
```

**会话待办（隔离性断言）**

```json
200
{"session_id": "8f14e45f...", "total": 1, "items": [
  {"id": 7, "content": "买牛奶", "status": "pending", "due_date": null, "created_at": "...", "updated_at": "..."}
]}
```

**错误示例**

```json
404
{"error": {"code": "SESSION_NOT_FOUND", "message": "会话不存在", "detail": {"session_id": "xxx"}}}
```

**错误码清单**：`INVALID_REQUEST / SESSION_NOT_FOUND / RUN_NOT_FOUND / LLM_ERROR / LLM_TIMEOUT / MAX_ROUNDS_REACHED / TOOL_NOT_FOUND / TOOL_EXECUTION_FAILED / INTERNAL_ERROR`

---

## 8. 测试方案

分层：`unit`（无网络、无 IO）→ `integration`（Flask test_client + SQLite 临时库 + MockLLM）→ `e2e`（真实 DeepSeek `deepseek-v4-flash`，`@pytest.mark.e2e` 手动执行）。

**MockLLM 设计**：按脚本队列依次返回预设响应（如 `TOOL(weather) → TOOL(todo) → ANSWER`），或按函数断言入参后返回；支持注入超时/异常，以测异常路径。整个集成测试**不依赖真实 LLM**。

**用例矩阵（与题目逐条对应）：**

| # | 需求 | 测试用例（预期） |
|---|---|---|
| T1 | 四步循环 | MockLLM 依次返回 TOOL→ANSWER：断言 rounds=1、工具执行 1 次、返回最终答案 |
| T2 | 直接回复 | MockLLM 返回 ANSWER：断言 0 次工具调用、不进入工具执行 |
| T3 | 多轮循环 | 返回 TOOL→TOOL→ANSWER：断言 2 个 tool_calls、trace 顺序正确 |
| T4 | 三工具 | calculator（1+2*3=7、除零报错）、search（命中/无结果）、todo（add/list/done/update/delete）、weather（已知/未知城市） |
| T5 | 注册机制 | 注册表 list、重复注册冲突、LLM 请求中 schema 可见、未注册工具被拒并回灌 |
| T6 | 解析逻辑 | THOUGHT+TOOL、THOUGHT+ANSWER、坏 JSON、无标记文本降级、TOOL+ANSWER 并存取 TOOL |
| T7 | session 隔离 | 创建 session1/2 交替对话：messages/todos 互不污染；删除 session1 不影响 session2；重启后历史仍在（SQLite 持久化） |
| T8 | 续聊与追问 | ① 纯对话追问："那上海呢？"（前文查过北京）断言历史被携带；② 带工具追问："把刚才的待办改成明天"（todo#7 update 成功） |
| T9 | 轮次上限 | 环境变量覆盖 `MAX_TOOL_ROUNDS_PER_RUN=2` + 持续 TOOL：run 状态 `max_rounds_reached`，不死循环 |
| T10 | 基础压缩 | 12 轮长对话：断言第 6/12 轮检查点各压缩一次、第 7~11 轮前缀逐轮不变（缓存连续命中）、压缩后追问"我的待办有什么"仍正确（关键数据不丢） |
| T11 | 异常处理 | LLM 超时/5xx → 502 且会话可续；工具 handler 抛异常 → ToolResult 回灌；解析失败重试后降级 |
| T12 | trace/日志 | 完整 run 的 trace 事件序列与顺序断言；日志文件包含对应 run_id |
| T13 | API 契约 | 全部端点的请求/响应契约测试（对照 docs/API.md）+ curl 冒烟脚本 |
| T14 | 适配器 | provider 配置构造出正确的 base_url/model/key；MockTransport 断言请求头与请求体（DeepSeek 默认） |
| T15 | 配置文件 | `config.toml` 默认值读取正确；环境变量覆盖生效；敏感项（API Key）只接受环境变量 |

**集成测试示例场景（对应题目原例）：**

```python
s1 = create_session("窗口1")
s2 = create_session("窗口2")
send(s1, "查北京天气并记待办买牛奶")     # 断言 todo 进 s1
send(s2, "写周报并记待办写周报")         # 断言 todo 进 s2
assert todos(s1) == ["买牛奶"] and todos(s2) == ["写周报"]
send(s1, "我之前的待办是什么？")         # 追问，只看到窗口1内容
send(s2, "继续把周报写完")               # 续聊，上下文不含窗口1
```

---

## 9. Git 与 uv 工程约定

**Git**

- 分支：`main`（自研文本协议主路径）；`feature/native-function-calling`（OpenAI tool_calls，基于 main）；
- 提交规范：`feat/fix/docs/test/refactor/chore: 摘要`；
- 里程碑打 tag：`v0.1.0` 起；
- `.gitignore`：`.venv/ data/ logs/ __pycache__/ .env .pytest_cache/`；
- `uv.lock` 与 `config.toml`（默认值）提交入库；`.env.example` 提交，真实 `.env` 不提交。

**虚拟环境（项目根目录内）**

```bash
uv venv .venv          # 显式在项目根目录创建虚拟环境（uv sync 也会自动创建）
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate
```

**uv 工作流（启动只用 flask run）**

```bash
uv init --python 3.14            # 生成 pyproject.toml + .python-version
uv add flask httpx pydantic
uv add --dev pytest ruff
uv sync                          # 同步依赖到 .venv
uv run flask run --host 127.0.0.1 --port 8000   # 根目录 wsgi.py 自动发现 app
uv run pytest
```

> `wsgi.py` 位于项目根目录，内容为 `from app.main import create_app; app = create_app()`，因此裸 `flask run` 即可自动发现应用，无需 `--app` 参数。

**环境现状与 M0 任务**：当前机器 git 2.38 可用、无 uv、无 Python 3.14 → M0 需安装 uv，`uv python install 3.14`，并在项目根目录创建 `.venv`。

---

## 10. 里程碑

| 里程碑 | 内容 | 交付物 / 验收 |
|---|---|---|
| M0 工程初始化 | 安装 uv、`uv init`(3.14)、根目录 `.venv`、git init、分支、`config.toml`、`wsgi.py`、.gitignore、依赖锁定、Flask 空骨架 | `.venv` 可用；`uv run flask run` 能启动空应用；`uv run pytest` 在 3.14 下通过 |
| M1 存储与会话 | SQLite 建表/WAL、SessionManager、DAO、单元测试 | 会话 CRUD、持久化、隔离单测通过 |
| M2 工具系统 | Tool 接口、Registry、calculator/search/todo/weather、Schema 校验 | T4/T5 通过 |
| M3 LLM 与循环 | LLMAdapter（DeepSeek 默认，`deepseek-v4-flash`）+ 注册表、MockLLM、TextProtocolEngine + 解析器、AgentLoop | T1/T2/T3/T6/T9/T14/T15 通过（全离线） |
| M4 API 层 | Flask 路由、统一错误模型、手写 `docs/API.md`、test_client 集成测试 | T7/T8/T13 通过 |
| M5 上下文工程 | ContextBuilder、基础压缩、trace 表、结构化日志 | T10/T11/T12 通过 |
| M6 feature 分支 | `feature/native-function-calling`：FunctionCallingEngine + 分支测试 | 分支上 T1~T3 复用通过 |
| M7 收尾 | DeepSeek e2e 冒烟脚本、README、依赖清单审查（无 Agent 框架）、tag v0.1.0 | §3 验收表全绿 |

---

## 11. 风险

1. Python 3.14 生态兼容性（pydantic/httpx wheel）——M0 先行验证；若个别包缺 wheel，锁定次新兼容版本，不降 Python 大版本；
2. 文本协议模型的指令遵循不稳定（TOOL 拼写错误/JSON 不合法）——解析器容错 + 回灌重试 + 降级链兜底；
3. mock search/weather 知识库过小导致真实模型无法命中——知识库文案与工具 description 对齐，DeepSeek e2e 阶段校准；
4. 同步阻塞接口在 LLM 慢时占用连接——MVP 可接受，接口已预留 run_id 可平滑演进为异步任务模式；
5. DeepSeek 服务繁忙/限流——重试策略 + 明确 `LLM_ERROR` 响应；
6. `flask run` 内置服务器为单进程多线程开发服务器——本项目定位 MVP + 集成测试，可接受；不引入生产服务器（已确认）。

---

## 附录 A：主分支 System Prompt 模板（草案）

```
你是一个能调用工具完成任务的后台 Agent。你可以调用以下工具：

工具列表（JSON Schema）：
- calculator: 计算数学表达式，支持 + - * / % // ** 和括号。
  参数: {"expression": {"type": "string", "description": "如 1+2*3"}}
- search: 在内部知识库中检索文档片段。参数: {...}
- todo: 管理当前会话的待办（add/list/done/update/delete）。参数: {...}
- weather: 查询城市天气（mock 数据）。参数: {...}

你必须严格按以下格式输出，不要输出其它任何内容：

如果要调用工具：
THOUGHT: <说明你为什么要调用工具>
TOOL: {"name": "<工具名>", "args": {<严格合法的 JSON 对象>}}

如果可以直接回答用户：
THOUGHT: <你的简短思考>
ANSWER: <给用户的最终回答，自然语言>

规则：
1. 一次只输出一个 TOOL 或一个 ANSWER，不要同时输出两者。
2. TOOL 的 args 必须是合法 JSON，且只使用上面列出的工具与参数。
3. 拿到工具结果后，如果需要更多信息，继续输出 TOOL；否则输出 ANSWER。
```

## 附录 B：工具 Schema 示例

```json
{
  "name": "todo",
  "description": "管理当前会话的待办事项。action=add 新增；list 列出；done 完成；update 修改；delete 删除。",
  "parameters": {
    "type": "object",
    "properties": {
      "action": {"type": "string", "enum": ["add", "list", "done", "update", "delete"]},
      "content": {"type": "string", "description": "待办内容，add/update 时使用"},
      "todo_id": {"type": "integer", "description": "待办 id，done/update/delete 时使用"},
      "due_date": {"type": "string", "description": "截止日期 YYYY-MM-DD，可选"}
    },
    "required": ["action"]
  }
}
```
