# PurePyAgent API 文档（v0.1）

> 纯后端、单用户、无鉴权。集成测试以本文档为准。
> 完整设计见 `docs/design.md`（v0.3）。

## 1. 约定

- Base URL：`http://127.0.0.1:8000`
- 前缀：`/api/v1`（`/healthz` 除外）
- 请求/响应：`application/json; charset=utf-8`
- 时间：ISO-8601 UTC（`2026-01-01T08:00:00.000Z`）
- 分页：`limit`（默认 50，最大 200）/ `offset`（默认 0）
- `POST /api/v1/sessions/{id}/messages` 为**同步阻塞**：一个 HTTP 请求执行完整 Agent loop 后返回；客户端读超时建议 ≥ 120s
- 无鉴权、无用户标识；会话以 `session_id`（UUID）为唯一维度
- 启动：`uv run flask run --host 127.0.0.1 --port 8000`

## 2. 端点总览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | 存活检查（provider / model / 工具数） |
| GET | `/api/v1/tools` | 已注册工具及参数 Schema |
| POST | `/api/v1/sessions` | 创建会话（新窗口） |
| GET | `/api/v1/sessions` | 会话列表（分页） |
| GET | `/api/v1/sessions/{session_id}` | 会话详情 |
| DELETE | `/api/v1/sessions/{session_id}` | 删除会话（级联删除消息/runs/工具调用/待办/trace） |
| GET | `/api/v1/sessions/{session_id}/messages` | 历史消息（分页） |
| POST | `/api/v1/sessions/{session_id}/messages` | 发送消息，同步执行 Agent loop |
| GET | `/api/v1/sessions/{session_id}/runs` | 会话 run 列表（分页） |
| GET | `/api/v1/runs/{run_id}` | run 详情（含完整 trace 回放） |
| GET | `/api/v1/sessions/{session_id}/todos` | 会话待办（集成测试断言用） |

## 3. 通用对象

**Session**

```json
{
  "id": "8f14e45f...",
  "title": "窗口1",
  "status": "active",
  "created_at": "2026-01-01T08:00:00.000Z",
  "updated_at": "2026-01-01T08:00:00.000Z",
  "message_count": 4
}
```

**Message**

```json
{
  "id": 10,
  "run_id": "f7c1a9e2...",
  "role": "assistant",
  "content": "THOUGHT: ...\nTOOL: {...}",
  "name": null,
  "meta": {"decision_type": "tool_request", "thought": "..."},
  "created_at": "2026-01-01T08:00:01.000Z"
}
```

`role`：`user` / `assistant` / `tool`（此时 `name` 为工具名）/ `summary`。
`meta`：结构化信息——`decision_type: tool_request|answer`、`thought`、`tool_request`、`tool_result`、`parse_fallback`、`truncated` 等。

**ToolCall**

```json
{
  "id": 1,
  "name": "weather",
  "seq": 1,
  "arguments": {"city": "北京"},
  "status": "success",
  "result": {"city": "北京", "weather": "晴", "temperature": 25},
  "error": null,
  "latency_ms": 2
}
```

## 4. 端点示例

### 4.1 存活检查

```bash
curl http://127.0.0.1:8000/healthz
```

```json
200
{"status": "ok", "provider": "deepseek", "model": "deepseek-v4-flash", "tools": 4}
```

### 4.2 工具列表

```bash
curl http://127.0.0.1:8000/api/v1/tools
```

```json
200
{
  "total": 4,
  "items": [
    {"name": "calculator", "description": "计算数学表达式...", "parameters": {...}},
    {"name": "search", "description": "在内部知识库中检索...", "parameters": {...}},
    {"name": "todo", "description": "管理当前会话的待办...", "parameters": {...}},
    {"name": "weather", "description": "查询城市当前天气（mock 数据）...", "parameters": {...}}
  ]
}
```

### 4.3 创建会话

```bash
curl -X POST http://127.0.0.1:8000/api/v1/sessions \
  -H "Content-Type: application/json" \
  -d '{"title": "窗口1：查天气记待办"}'
```

```json
201
{
  "id": "8f14e45f...",
  "title": "窗口1：查天气记待办",
  "status": "active",
  "created_at": "2026-01-01T08:00:00.000Z",
  "updated_at": "2026-01-01T08:00:00.000Z",
  "message_count": 0
}
```

### 4.4 发送消息（核心，同步阻塞）

请求体：`{"content": "..."}`（1~4000 字符）。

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
  "final_answer": "THOUGHT: ...\nANSWER: 北京今天晴，25℃，已帮你把「买牛奶」加入待办（todo#7）。",
  "final_message_id": 12,
  "tool_calls": [
    {"id": 1, "name": "weather", "seq": 1, "arguments": {"city": "北京"},
     "status": "success", "result": {"city": "北京", "weather": "晴", "temperature": 25},
     "error": null, "latency_ms": 2},
    {"id": 2, "name": "todo", "seq": 2, "arguments": {"action": "add", "content": "买牛奶"},
     "status": "success", "result": {"todo_id": 7, "content": "买牛奶", "status": "pending"},
     "error": null, "latency_ms": 1}
  ],
  "usage": {"prompt_tokens": 1260, "completion_tokens": 180, "total_tokens": 1440},
  "duration_ms": 4380,
  "error": null
}
```

`status`：`completed`（正常）/ `max_rounds_reached`（工具轮次上限）/ `failed`（LLM/系统错误）。
`final_answer` 为 assistant 消息原文（含 `THOUGHT:` 前缀时与协议一致）。

### 4.5 历史消息

```bash
curl "http://127.0.0.1:8000/api/v1/sessions/{session_id}/messages?limit=20&offset=0"
```

```json
200
{"total": 8, "limit": 20, "offset": 0, "items": [ ...Message 对象数组... ]}
```

### 4.6 run 详情（trace 回放）

```bash
curl http://127.0.0.1:8000/api/v1/runs/{run_id}
```

```json
200
{
  "id": "f7c1a9e2...", "session_id": "8f14e45f...",
  "user_message_id": 9, "final_message_id": 12,
  "status": "completed", "rounds": 2,
  "usage": {"prompt_tokens": 1260, "completion_tokens": 180, "total_tokens": 1440},
  "error_code": null, "created_at": "...", "finished_at": "...",
  "trace": [
    {"id": 1, "run_id": "f7c1a9e2...", "seq": 1, "step": "llm_decision",
     "event": "llm_request", "detail": {"message_count": 2, "estimated_tokens": 1300, "compressed": false},
     "latency_ms": null, "tokens": 1300, "created_at": "..."}
  ]
}
```

trace `event`：`llm_request / llm_response / parse_result / tool_result / final_answer / parse_fallback / max_rounds_reached / error`。

### 4.7 会话待办

```bash
curl http://127.0.0.1:8000/api/v1/sessions/{session_id}/todos
```

```json
200
{
  "session_id": "8f14e45f...",
  "total": 1,
  "items": [
    {"id": 7, "content": "买牛奶", "status": "pending", "due_date": null,
     "created_at": "...", "updated_at": "..."}
  ]
}
```

## 5. 错误响应

统一格式：

```json
{"error": {"code": "SESSION_NOT_FOUND", "message": "会话不存在", "detail": {"session_id": "xxx"}}}
```

| HTTP | code | 场景 |
|---|---|---|
| 400 | `INVALID_REQUEST` | 请求体/参数校验失败（detail.errors 含明细） |
| 404 | `SESSION_NOT_FOUND` | session_id 不存在 |
| 404 | `RUN_NOT_FOUND` | run_id 不存在 |
| 502 | `LLM_ERROR` | DeepSeek 网络错误/4xx/重试后仍失败 |
| 504 | `LLM_TIMEOUT` | DeepSeek 请求超时 |
| 500 | `INTERNAL_ERROR` | 未预期异常 / 配置错误（如缺 `DEEPSEEK_API_KEY`） |

## 6. 集成测试要点

- 创建两个 session 分别发送消息：`/todos`、`/messages` 完全隔离，可随时续聊；
- `max_rounds_reached`：run 正常返回 201，`status=max_rounds_reached`；
- LLM 失败：返回 502，session 仍可访问，run 状态 `failed`；
- 删除会话后，其下所有资源端点返回 404。
