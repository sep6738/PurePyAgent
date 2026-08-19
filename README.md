# PurePyAgent

从零实现的最小可用 Agent（纯后端、单用户）。**不使用任何 Agent 框架**，核心 Agent Runtime（四步主循环、工具注册与调度、LLM 输出解析、session、context）全部自研。

## 技术栈

- Python 3.14（uv 管理，虚拟环境在项目根目录 `.venv/`）
- Flask（只使用 `flask run` 启动）
- SQLite（标准库 sqlite3，WAL 模式，无用户表）
- DeepSeek `deepseek-v4-flash`（OpenAI 规范协议，httpx 直连，适配器模式）
- 主分支：自研 `THOUGHT / TOOL / ANSWER` 文本协议解析（**不传 tools 参数**）
- `feature/native-function-calling` 分支：OpenAI 原生 function calling

## 功能

- 四步 Agent 主循环：输入 → 决策 → 执行工具 → 回灌结果再决策 → 输出
- 工具注册机制（name / description / JSON Schema），LLM 基于 Schema 自主决策
- 4 个工具：`calculator`（自研解析，禁用 eval）、`search`（mock）、`todo`（per-session）、`weather`（mock）
- 多窗口独立 session，可随时续聊，历史持久化
- context 管理：最大轮次限制、追问（纯对话/带工具）、确定性摘要压缩、长结果截断
- 异常分层处理；工具调用 trace + JSON lines 运行日志
- 手写 API 文档 `docs/API.md`

## 核心提交的文件
- session记录：dsh-session-session-7292f3a3-132e-4569-bebd-06828c5fd188.zip
- 演示视频：bandicam 2026-08-18 17-20-46-044.mp4
- 题目回答：题目回答.txt
- 测试用例：./test
- 测试报告：./reports

## 快速开始

```bash
# 1. 安装 uv 与 Python 3.14（本机已有 3.14 时可跳过）
uv python install 3.14

# 2. 创建虚拟环境并同步依赖（生成根目录 .venv）
uv sync

# 3. 配置 DeepSeek Key（复制 .env.example 为 .env 或直接设置环境变量）
set DEEPSEEK_API_KEY=sk-xxx            # Windows PowerShell: $env:DEEPSEEK_API_KEY="sk-xxx"

# 4. 启动（只使用 flask run）
uv run flask run --host 127.0.0.1 --port 8000
```

健康检查：

```bash
curl http://127.0.0.1:8000/healthz
# {"status":"ok","provider":"deepseek","model":"deepseek-v4-flash","tools":4}
```

## API（详见 docs/API.md）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | 存活检查 |
| GET | `/api/v1/tools` | 已注册工具及 Schema |
| POST | `/api/v1/sessions` | 创建会话（新窗口） |
| GET | `/api/v1/sessions` | 会话列表 |
| GET / DELETE | `/api/v1/sessions/{id}` | 详情 / 删除（级联） |
| GET | `/api/v1/sessions/{id}/messages` | 历史消息 |
| POST | `/api/v1/sessions/{id}/messages` | 发送消息（同步阻塞至 loop 完成） |
| GET | `/api/v1/sessions/{id}/runs` | run 列表 |
| GET | `/api/v1/runs/{run_id}` | run 详情 + trace 回放 |
| GET | `/api/v1/sessions/{id}/todos` | 会话待办 |

## 配置

所有可调参数集中在根目录 `config.toml`（端口、模型、循环上限、上下文窗口、token 预算、超时、存储路径等），环境变量可覆盖。敏感项 `DEEPSEEK_API_KEY` 只允许环境变量。

## 测试

```bash
uv run pytest          # 单元 + 离线集成测试（MockLLM，不依赖网络与真实 LLM）
uv run ruff check .    # lint
```

### 真实 DeepSeek e2e（可选，需要 API Key）

设置临时环境变量（Key 只进环境变量，不写入任何文件）：

```powershell
$env:DEEPSEEK_API_KEY="sk-xxx"     # Windows PowerShell
uv run pytest -m e2e -v            # 5 个真实场景，约 30~60s
```

未设置 `DEEPSEEK_API_KEY` 时，e2e 用例自动 skip，不影响 `uv run pytest` 的离线全绿。

真实场景覆盖：多工具链（calculator+weather+todo）、纯对话记忆追问、带工具追问改待办（依赖 todo_id 回传）、双窗口隔离与续聊、search 知识库检索。

服务已启动时也可用冒烟脚本走一遍完整 HTTP 链路：

```bash
uv run python scripts/smoke_e2e.py
```

## Git 分支

- `main`：自研文本协议解析（题目主路径，不传 OpenAI `tools` 参数）
- `feature/native-function-calling`：OpenAI 原生 function calling（引擎可切换，默认 native）

## 目录

```
app/api/       Flask 路由（会话/消息/工具）
app/runtime/   自研 Agent Runtime（loop/engine/text_engine/registry/context/session/trace）
app/llm/       DeepSeek 适配器 + MockLLM
app/store/     SQLite（DDL/DAO）
app/tools/     calculator/search/todo/weather
tests/         unit / integration
docs/          design.md（设计定稿）/ API.md（接口契约）
```
