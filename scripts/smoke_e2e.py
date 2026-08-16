"""DeepSeek 真实环境 e2e 冒烟脚本（需先 flask run 并设置 DEEPSEEK_API_KEY）。

用法：uv run python scripts/smoke_e2e.py
"""

from __future__ import annotations

import os
import sys

import httpx

BASE = os.environ.get("AGENT_BASE_URL", "http://127.0.0.1:8000")


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=120.0) as client:
        health = client.get("/healthz")
        print("healthz:", health.status_code, health.json())
        if health.status_code != 200:
            return 1

        session = client.post("/api/v1/sessions", json={"title": "e2e 冒烟"})
        if session.status_code != 201:
            print("创建会话失败:", session.text)
            return 1
        session_id = session.json()["id"]

        content = "计算 1+2*3，查一下北京天气，然后把「买牛奶」记到待办"
        resp = client.post(
            f"/api/v1/sessions/{session_id}/messages", json={"content": content}
        )
        body = resp.json()
        print(f"send({resp.status_code}): status={body.get('status')} rounds={body.get('rounds')}")
        print("final_answer:", body.get("final_answer"))
        print("tool_calls:", [c["name"] for c in body.get("tool_calls", [])])
        if resp.status_code != 201:
            return 1

        todos = client.get(f"/api/v1/sessions/{session_id}/todos").json()
        print("todos:", todos)
        trace = client.get(f"/api/v1/runs/{body['run_id']}").json()
        print("trace events:", [(t["step"], t["event"]) for t in trace["trace"]])
        return 0 if body.get("status") == "completed" and todos["total"] >= 1 else 1


if __name__ == "__main__":
    sys.exit(main())
