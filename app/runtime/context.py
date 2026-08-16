"""ContextBuilder：system + 工具 schema + 历史窗口 + 确定性摘要压缩。

压缩规则：
- 完整保留最近 context_keep_turns 个 run 的消息；
- 更早的 run 折叠为 [历史摘要]，并附加 [关键数据]（todo 快照、最近 weather/search 结果），
  保证压缩后追问不丢 todo_id 等关键信息；
- 触发条件：估算 token 超过 context_token_budget，或 run 数超过窗口。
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

        full = [{"role": "system", "content": system}] + [
            self._engine.map_message(m) for m in messages
        ]
        estimated = estimate_tokens(full)
        keep = max(0, self._config.agent.context_keep_turns)

        need_compress = len(runs) > keep or estimated > self._config.agent.context_token_budget
        if not need_compress:
            return ContextPayload(full, system, estimated)
        # 单轮且仅因预算触发时无法压缩（至少保留当前轮），直接返回完整上下文
        if len(runs) <= 1:
            return ContextPayload(full, system, estimated)

        by_run: dict[str, list[MessageRecord]] = defaultdict(list)
        for message in messages:
            if message.run_id:
                by_run[message.run_id].append(message)

        # 候选窗口：轮数超窗 → 从配置窗口开始；仅预算超限 → 至少把最旧一轮折叠，
        # 然后逐轮缩小窗口，直到满足预算或只剩最近 1 轮。
        start_keep = min(keep, len(runs)) if len(runs) > keep else len(runs) - 1
        chosen = None
        for candidate_keep in range(max(1, start_keep), 0, -1):
            compressed_messages, summary = self._compose(
                session_id, runs, messages, by_run, candidate_keep, system
            )
            candidate_est = estimate_tokens(compressed_messages)
            if candidate_est <= self._config.agent.context_token_budget or candidate_keep == 1:
                chosen = (
                    compressed_messages,
                    summary,
                    candidate_est,
                    len(runs) - candidate_keep,
                    candidate_keep,
                )
                break
        if chosen is None:  # 理论不可达（candidate_keep==1 必选），兜底为完整上下文
            return ContextPayload(full, system, estimated)

        compressed_messages, summary, compressed_est, old_count, kept_count = chosen
        if self._tracer is not None and run_id:
            self._tracer.event(
                session_id,
                run_id,
                "compression",
                "compression",
                {
                    "before_tokens": estimated,
                    "after_tokens": compressed_est,
                    "old_runs_summarized": old_count,
                    "kept_runs": kept_count,
                },
            )
        return ContextPayload(
            messages=compressed_messages,
            system_prompt=system,
            estimated_tokens=compressed_est,
            compressed=True,
            summary_preview=summary,
        )

    def _compose(
        self,
        session_id: str,
        runs: list,
        messages: list[MessageRecord],
        by_run: dict[str, list[MessageRecord]],
        keep_count: int,
        system: str,
    ) -> tuple[list[dict], str]:
        keep_ids = {run.id for run in runs[-keep_count:]} if keep_count else set()
        kept = [m for m in messages if m.run_id in keep_ids]
        old_runs = [r for r in runs if r.id not in keep_ids]
        summary = self._build_summary(session_id, old_runs, by_run)
        compressed_messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"[历史摘要]\n{summary}"},
        ] + [self._engine.map_message(m) for m in kept]
        return compressed_messages, summary

    def _build_summary(
        self,
        session_id: str,
        old_runs: list,
        by_run: dict[str, list[MessageRecord]],
    ) -> str:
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

        key_lines = [self._todo_snapshot(session_id)]
        key_lines.extend(self._recent_tool_snapshots(by_run))
        return "\n".join(lines) + "\n[关键数据]\n" + "\n".join(key_lines)

    def _todo_snapshot(self, session_id: str) -> str:
        todos = self._repo.list_todos(session_id)
        if not todos:
            return "待办: 无"
        parts = [f"#{t.id} {_truncate(t.content, 40)}({t.status})" for t in todos[:20]]
        return "待办: " + "；".join(parts)

    def _recent_tool_snapshots(self, by_run: dict[str, list[MessageRecord]]) -> list[str]:
        """保留最近一次 weather / search 工具结果，作为跨轮追问的关键数据。"""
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
