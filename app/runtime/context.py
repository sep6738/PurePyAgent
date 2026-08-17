"""ContextBuilder：system + 工具 schema + 冻结历史摘要 + 原始尾部。

缓存友好的检查点压缩：
- 从 context_compress_start_turns（默认 6）轮开始压缩，之后每 context_compress_interval（默认 6）轮压缩一次；
- 检查点之间的每一轮**复用**同一条冻结的历史摘要，前缀完全不变，prompt 缓存可连续命中；
  只有检查点那一轮摘要整体更新一次，缓存只断一次；
- 摘要内容按稳定性排序：前面是稳定的逐轮旧对话摘要，末尾才是易变的 [动态数据]
  （最近天气/检索、待办快照），让易变内容只影响消息尾部的缓存前缀；
- token 预算超限时做应急压缩（会断一次缓存，属安全兜底）。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from app.config import AppConfig
from app.runtime.engine import DecisionEngine
from app.store.repo import MessageRecord, Repo


def estimate_tokens(messages: list[dict]) -> int:
    total = 0
    for message in messages:
        total += 4  # 每条消息固定开销（估算）
        content = message.get("content") or ""
        total += (len(content) + 3) // 4  # 中文按字符/4 粗估
    return total


def _truncate(text: str, limit: int) -> str:
    text = text.replace("\n", " ").strip()
    return text if len(text) <= limit else text[:limit] + "…"


@dataclass(frozen=True)
class ContextPayload:
    messages: list[dict]
    system_prompt: str
    estimated_tokens: int
    compressed: bool = False
    summary_preview: str = ""


class ContextBuilder:
    def __init__(self, repo: Repo, config: AppConfig, engine: DecisionEngine, tracer=None):
        self._repo = repo
        self._config = config
        self._engine = engine
        self._tracer = tracer

    def build(
        self,
        session_id: str,
        tool_schemas: list[dict],
        run_id: str | None = None,
    ) -> ContextPayload:
        system = self._engine.system_prompt(tool_schemas)
        messages, _ = self._repo.list_messages(session_id)
        runs, _ = self._repo.list_runs(session_id, limit=10_000, desc=False)

        full_wire = [{"role": "system", "content": system}] + [
            self._engine.map_message(m) for m in messages
        ]
        estimated = estimate_tokens(full_wire)
        run_count = len(runs)

        start = max(1, self._config.agent.context_compress_start_turns)
        interval = max(1, self._config.agent.context_compress_interval)
        is_checkpoint = run_count >= start and (run_count - start) % interval == 0
        budget_emergency = (
            run_count > 1 and estimated > self._config.agent.context_token_budget
        )

        summary_msg = self._repo.latest_summary_message(session_id)
        compressed_this_run = bool(
            summary_msg is not None and summary_msg.meta.get("compressed_at_run_id") == run_id
        )

        if (is_checkpoint or budget_emergency) and not compressed_this_run:
            if run_count <= 1:
                return ContextPayload(full_wire, system, estimated)
            by_run = self._group_by_run(messages)
            old_runs = runs[:-1]  # 当前轮永远保留原文，压缩此前全部轮次
            summary = self._build_summary(session_id, old_runs, by_run)
            self._repo.delete_summary_messages(session_id)
            summary_msg = self._repo.add_message(
                session_id,
                None,  # 摘要行不属于任何 run，避免被原始轮次过滤重复拾取
                "summary",
                summary,
                meta={
                    "summarized_runs": len(old_runs),
                    "summarized_through_run": old_runs[-1].id if old_runs else None,
                    "first_raw_run_id": runs[-1].id,
                    "compressed_at_run_id": run_id,
                    "reason": "budget" if budget_emergency and not is_checkpoint else "checkpoint",
                },
            )
            raw = [m for m in messages if m.run_id == runs[-1].id]
            wire = [{"role": "system", "content": system}] + [
                self._engine.map_message(summary_msg)
            ] + [self._engine.map_message(m) for m in raw]
            compressed_est = estimate_tokens(wire)
            if self._tracer is not None and run_id:
                self._tracer.event(
                    session_id,
                    run_id,
                    "compression",
                    "compression",
                    {
                        "before_tokens": estimated,
                        "after_tokens": compressed_est,
                        "old_runs_summarized": len(old_runs),
                        "kept_runs": 1,
                        "reason": summary_msg.meta.get("reason"),
                    },
                )
            return ContextPayload(
                messages=wire,
                system_prompt=system,
                estimated_tokens=compressed_est,
                compressed=True,
                summary_preview=summary,
            )

        if summary_msg is not None:
            # 非检查点：复用冻结摘要，仅追加之后的新消息，前缀与上一轮完全一致
            first_raw_run_id = summary_msg.meta.get("first_raw_run_id")
            raw = [
                m
                for m in messages
                if (first_raw_run_id and m.run_id == first_raw_run_id) or m.seq > summary_msg.seq
            ]
            wire = [{"role": "system", "content": system}] + [
                self._engine.map_message(summary_msg)
            ] + [self._engine.map_message(m) for m in raw]
            return ContextPayload(
                messages=wire,
                system_prompt=system,
                estimated_tokens=estimate_tokens(wire),
                compressed=True,
                summary_preview=summary_msg.content,
            )

        return ContextPayload(full_wire, system, estimated)

    @staticmethod
    def _group_by_run(messages: list[MessageRecord]) -> dict[str, list[MessageRecord]]:
        by_run: dict[str, list[MessageRecord]] = defaultdict(list)
        for message in messages:
            if message.run_id:
                by_run[message.run_id].append(message)
        return by_run

    def _build_summary(
        self,
        session_id: str,
        old_runs: list,
        by_run: dict[str, list[MessageRecord]],
    ) -> str:
        """稳定的逐轮摘要在前，易变的 [动态数据] 放到消息最末尾。"""
        lines: list[str] = []
        for run in old_runs:
            run_messages = by_run.get(run.id, [])
            user = next(
                (m for m in run_messages if m.role == "user" and not m.meta.get("system_feedback")),
                None,
            )
            tool_messages = [m for m in run_messages if m.role == "tool"]
            answer = next(
                (
                    m
                    for m in reversed(run_messages)
                    if m.role == "assistant" and m.meta.get("decision_type") == "answer"
                ),
                None,
            )
            parts: list[str] = []
            if user:
                parts.append(f"用户: {_truncate(user.content, 80)}")
            for tool in tool_messages:
                parts.append(f"调用 {tool.name}: {_truncate(tool.content, 60)}")
            if answer:
                parts.append(f"回复: {_truncate(answer.content, 80)}")
            lines.append("- " + "；".join(parts))

        # 易变数据集中放在末尾：最近 weather/search 结果，最后是待办快照
        dynamic_lines = list(self._recent_tool_snapshots(by_run))
        dynamic_lines.append(self._todo_snapshot(session_id))
        return "\n".join(lines) + "\n[动态数据]\n" + "\n".join(dynamic_lines)

    def _todo_snapshot(self, session_id: str) -> str:
        todos = self._repo.list_todos(session_id)
        if not todos:
            return "待办: 无"
        parts = [f"#{t.id} {_truncate(t.content, 40)}({t.status})" for t in todos[:20]]
        return "待办: " + "；".join(parts)

    def _recent_tool_snapshots(self, by_run: dict[str, list[MessageRecord]]) -> list[str]:
        """最近一次 weather / search 工具结果，作为跨轮追问的关键数据。"""
        snapshots: list[str] = []
        for tool_name, label in (("weather", "最近天气"), ("search", "最近检索")):
            candidates: list[MessageRecord] = []
            for msgs in by_run.values():
                candidates.extend(
                    m for m in msgs if m.role == "tool" and m.name == tool_name
                )
            if candidates:
                candidates.sort(key=lambda m: m.seq)
                latest = candidates[-1]
                snapshots.append(f"{label}: {_truncate(latest.content, 120)}")
        return snapshots
