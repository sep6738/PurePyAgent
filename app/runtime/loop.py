"""AgentLoop：自研四步主循环（输入 → 决策 → 工具执行 → 回灌再决策 → 输出）。

一次 run 的终止条件：
1. 解析出最终答案（ANSWER）；
2. 工具执行轮次达到 max_tool_rounds_per_run；
3. LLM 不可恢复异常（LLMError/LLMTimeoutError，向上抛出，由 API 层转 502）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Callable
from uuid import uuid4

from app.config import AppConfig
from app.errors import AgentError
from app.llm.base import LLMAdapter, LLMResponse
from app.runtime.context import ContextBuilder
from app.runtime.engine import Decision, DecisionEngine, FinalAnswerDecision, ToolCallDecision
from app.runtime.registry import ToolRegistry
from app.runtime.text_engine import ParseError
from app.runtime.trace import Tracer
from app.store.repo import Repo, ToolCallRecord
from app.tools.base import ToolContext, ToolResult

MAX_ROUNDS_MESSAGE = "本次任务步骤过多，已超出最大工具调用轮次（{max_rounds}），请简化需求后重试。"


@dataclass(frozen=True)
class RunResult:
    run_id: str
    session_id: str
    status: str  # completed | max_rounds_reached | failed
    rounds: int
    final_answer: str
    final_message_id: int | None
    tool_calls: list[ToolCallRecord]
    usage: dict
    error_code: str | None
    duration_ms: int


class AgentLoop:
    def __init__(
        self,
        repo: Repo,
        registry: ToolRegistry,
        llm: LLMAdapter | Callable[[], LLMAdapter],
        engine: DecisionEngine,
        config: AppConfig,
        tracer: Tracer | None = None,
    ):
        self._repo = repo
        self._registry = registry
        self._llm = llm
        self._engine = engine
        self._config = config
        self._tracer = tracer
        self._context = ContextBuilder(repo, config, engine, tracer=tracer)

    def run(self, session_id: str, user_input: str) -> RunResult:
        started = time.perf_counter()
        session = self._repo.get_session(session_id)
        run_id = uuid4().hex
        self._repo.create_run(run_id, session_id)

        user_message = self._repo.add_message(session_id, run_id, "user", user_input)
        self._repo.set_run_user_message(run_id, user_message.id)
        if session.title is None:
            self._repo.set_session_title(session_id, user_input[:30])
        self._repo.touch_session(session_id)

        rounds = 0
        parse_failures = 0
        usage: dict = {}
        tool_schemas = self._registry.schemas_for_llm()
        extra_payload = self._engine.extra_payload(tool_schemas)

        while rounds < self._config.agent.max_tool_rounds_per_run:
            payload = self._context.build(session_id, tool_schemas, run_id=run_id)
            self._trace(
                session_id,
                run_id,
                "llm_decision",
                "llm_request",
                {
                    "message_count": len(payload.messages),
                    "estimated_tokens": payload.estimated_tokens,
                    "compressed": payload.compressed,
                },
                tokens=payload.estimated_tokens,
            )

            t0 = time.perf_counter()
            try:
                response = self._call_llm(payload.messages, extra_payload)
            except AgentError as exc:
                self._repo.finish_run(
                    run_id,
                    "failed",
                    rounds=rounds,
                    usage=usage,
                    error_code=exc.code,
                )
                self._trace(
                    session_id,
                    run_id,
                    "error",
                    "llm_error",
                    {"code": exc.code, "message": exc.message},
                )
                raise
            llm_latency = int((time.perf_counter() - t0) * 1000)
            usage = response.usage.to_dict()
            self._trace(
                session_id,
                run_id,
                "llm_decision",
                "llm_response",
                {
                    "finish_reason": response.finish_reason,
                    "raw_preview": response.raw_preview[:500],
                },
                latency_ms=llm_latency,
                tokens=usage.get("total_tokens"),
            )

            try:
                decision = self._engine.parse(response)
                parse_failures = 0
            except ParseError as exc:
                parse_failures += 1
                self._trace(
                    session_id,
                    run_id,
                    "llm_decision",
                    "parse_result",
                    {"decision_type": "parse_error", "error": str(exc), "attempt": parse_failures},
                )
                if parse_failures >= 2:
                    return self._finish_fallback(session_id, run_id, rounds, usage, started, exc)
                self._repo.add_message(
                    session_id,
                    run_id,
                    "user",
                    (
                        "[系统提示] 你的输出无法解析，请严格按照 THOUGHT/TOOL/ANSWER 协议重新输出。\n"
                        f"错误：{exc}\n原文：\n{exc.raw[:1000]}"
                    ),
                    meta={"system_feedback": "parse_error"},
                )
                continue

            self._trace(
                session_id,
                run_id,
                "llm_decision",
                "parse_result",
                self._decision_detail(decision),
            )

            if isinstance(decision, FinalAnswerDecision):
                return self._finish_answer(
                    session_id, run_id, rounds, usage, started, decision
                )

            rounds += 1
            self._execute_tool(session_id, run_id, rounds, decision)

        # 达到工具轮次上限：不再调用 LLM，直接返回固定说明
        answer = MAX_ROUNDS_MESSAGE.format(max_rounds=self._config.agent.max_tool_rounds_per_run)
        assistant = self._repo.add_message(
            session_id,
            run_id,
            "assistant",
            answer,
            meta={"decision_type": "answer", "max_rounds_reached": True},
        )
        self._repo.finish_run(
            run_id,
            "max_rounds_reached",
            final_message_id=assistant.id,
            rounds=rounds,
            usage=usage,
            error_code="MAX_ROUNDS_REACHED",
        )
        self._trace(
            session_id,
            run_id,
            "final_answer",
            "max_rounds_reached",
            {"rounds": rounds},
        )
        return self._result(session_id, run_id, started)

    # ---------- 内部步骤 ----------

    def _call_llm(self, messages: list[dict], extra_payload: dict) -> LLMResponse:
        llm = self._llm() if callable(self._llm) else self._llm
        try:
            return llm.chat(
                messages,
                tools=extra_payload.get("tools"),
                temperature=self._config.llm.llm_temperature,
            )
        except AgentError:
            raise

    def _execute_tool(
        self,
        session_id: str,
        run_id: str,
        seq: int,
        decision: ToolCallDecision,
    ) -> None:
        name = decision.name
        args = decision.args
        thought = decision.thought
        request_lines = []
        if thought:
            request_lines.append(f"THOUGHT: {thought}")
        request_lines.append(
            f"TOOL: {json.dumps({'name': name, 'args': args}, ensure_ascii=False)}"
        )
        assistant = self._repo.add_message(
            session_id,
            run_id,
            "assistant",
            "\n".join(request_lines),
            meta={
                "decision_type": "tool_request",
                "thought": thought,
                "tool_request": {"name": name, "args": args},
            },
        )

        t0 = time.perf_counter()
        if not self._registry.has(name):
            result = ToolResult.failure(f"工具未注册: {name}")
        else:
            result = self._registry.execute(
                name,
                args,
                ToolContext(session_id=session_id, repo=self._repo),
                timeout_seconds=self._config.agent.tool_timeout_seconds,
            )
        latency = int((time.perf_counter() - t0) * 1000)

        text = result.error or json.dumps(result.data, ensure_ascii=False)
        max_chars = self._config.agent.tool_result_max_chars
        truncated = len(text) > max_chars
        stored_text = text[:max_chars] + ("\n...（已截断）" if truncated else "")
        self._repo.add_message(
            session_id,
            run_id,
            "tool",
            stored_text,
            name=name,
            meta={
                "tool_result": {"ok": result.ok, "args": args},
                "truncated": truncated,
            },
        )
        self._repo.add_tool_call(
            run_id=run_id,
            message_id=assistant.id,
            seq=seq,
            name=name,
            arguments=args,
            status="success" if result.ok else "error",
            result=result.data if result.ok else None,
            error=result.error,
            latency_ms=latency,
        )
        self._trace(
            session_id,
            run_id,
            "tool_execute",
            "tool_result",
            {
                "name": name,
                "args": args,
                "ok": result.ok,
                "result_preview": stored_text[:300],
            },
            latency_ms=latency,
        )

    def _finish_answer(
        self,
        session_id: str,
        run_id: str,
        rounds: int,
        usage: dict,
        started: float,
        decision: FinalAnswerDecision,
    ) -> RunResult:
        content = decision.content
        if decision.thought:
            content = f"THOUGHT: {decision.thought}\nANSWER: {content}"
        assistant = self._repo.add_message(
            session_id,
            run_id,
            "assistant",
            content,
            meta={
                "decision_type": "answer",
                "thought": decision.thought,
                "fallback": decision.fallback,
            },
        )
        self._repo.finish_run(
            run_id,
            "completed",
            final_message_id=assistant.id,
            rounds=rounds,
            usage=usage,
        )
        self._trace(
            session_id,
            run_id,
            "final_answer",
            "final_answer",
            {"content": decision.content[:300]},
        )
        return self._result(session_id, run_id, started)

    def _finish_fallback(
        self,
        session_id: str,
        run_id: str,
        rounds: int,
        usage: dict,
        started: float,
        exc: ParseError,
    ) -> RunResult:
        """两次解析失败：降级为把 LLM 原文当作最终答案返回（trace 标记 parse_fallback）。"""
        content = (exc.raw or "").strip() or "抱歉，我没有生成有效回复，请重试。"
        assistant = self._repo.add_message(
            session_id,
            run_id,
            "assistant",
            content,
            meta={"decision_type": "answer", "parse_fallback": True},
        )
        self._repo.finish_run(
            run_id,
            "completed",
            final_message_id=assistant.id,
            rounds=rounds,
            usage=usage,
            error_code="PARSE_FALLBACK",
        )
        self._trace(
            session_id,
            run_id,
            "final_answer",
            "parse_fallback",
            {"content": content[:300]},
        )
        return self._result(session_id, run_id, started)

    def _decision_detail(self, decision: Decision) -> dict:
        if isinstance(decision, FinalAnswerDecision):
            return {
                "decision_type": "answer",
                "thought": decision.thought,
                "content_preview": decision.content[:200],
            }
        return {
            "decision_type": "tool_call",
            "tool": decision.name,
            "args": decision.args,
            "thought": decision.thought,
        }

    def _result(self, session_id: str, run_id: str, started: float) -> RunResult:
        run = self._repo.get_run(run_id)
        final_message = self._repo.get_message(run.final_message_id) if run.final_message_id else None
        return RunResult(
            run_id=run_id,
            session_id=session_id,
            status=run.status,
            rounds=run.rounds,
            final_answer=final_message.content if final_message else "",
            final_message_id=run.final_message_id,
            tool_calls=self._repo.list_tool_calls(run_id),
            usage=run.usage,
            error_code=run.error_code,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    def _trace(self, session_id, run_id, step, event, detail, latency_ms=None, tokens=None):
        if self._tracer is not None:
            self._tracer.event(
                session_id,
                run_id,
                step,
                event,
                detail,
                latency_ms=latency_ms,
                tokens=tokens,
            )
