"""OpenAI 规范适配器 + DeepSeek 专用适配器（默认 provider）。

- OpenAICompatibleAdapter：所有 OpenAI 规范端点共用（POST {base}/chat/completions）。
- DeepSeekAdapter：固定模型 deepseek-v4-flash 的默认配置。
- build_adapter(config)：provider 注册表，作为专门的配置入口。
"""

from __future__ import annotations

import json
import time

import httpx

from app.config import LLMConfig
from app.errors import ConfigError, LLMError, LLMTimeoutError
from app.llm.base import LLMResponse, LLMUsage


def _usage(data: dict) -> LLMUsage:
    u = data.get("usage") or {}
    return LLMUsage(
        prompt_tokens=int(u.get("prompt_tokens") or 0),
        completion_tokens=int(u.get("completion_tokens") or 0),
        total_tokens=int(u.get("total_tokens") or 0),
    )


class OpenAICompatibleAdapter:
    """OpenAI Chat Completions 规范实现：网络错误/429/5xx 重试 1 次。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self._client = httpx.Client(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                resp = self._client.post("/chat/completions", json=payload)
            except httpx.TimeoutException as exc:
                last_error = LLMTimeoutError(f"LLM 请求超时: {exc}")
            except httpx.HTTPError as exc:
                last_error = LLMError(f"LLM 网络错误: {type(exc).__name__}: {exc}")
            else:
                if resp.status_code in {429, 500, 502, 503, 504}:
                    body = resp.text[:300]
                    last_error = LLMError(f"LLM 服务返回 HTTP {resp.status_code}: {body}")
                elif resp.status_code >= 400:
                    raise LLMError(
                        f"LLM 服务返回 HTTP {resp.status_code}: {resp.text[:300]}"
                    )
                else:
                    return self._parse(resp)
            if attempt == 0:
                time.sleep(1.0)
        raise last_error or LLMError("LLM 调用失败")

    def _parse(self, resp: httpx.Response) -> LLMResponse:
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError(f"LLM 响应不是合法 JSON: {exc}") from exc
        try:
            choice = data["choices"][0]
            message = choice.get("message") or {}
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"LLM 响应结构异常: {data!r}"[:500]) from exc

        content = message.get("content") or ""
        tool_calls = message.get("tool_calls") or None
        raw_preview = (content or json.dumps(tool_calls, ensure_ascii=False))[:2000]
        return LLMResponse(
            content=content,
            reasoning=message.get("reasoning_content") or "",
            finish_reason=choice.get("finish_reason"),
            usage=_usage(data),
            tool_calls=tool_calls,
            raw_preview=raw_preview,
        )


class DeepSeekAdapter(OpenAICompatibleAdapter):
    """DeepSeek 默认适配器：模型固定 deepseek-v4-flash，key 走 DEEPSEEK_API_KEY。"""

    def __init__(
        self,
        api_key: str,
        model: str = "deepseek-v4-flash",
        base_url: str = "https://api.deepseek.com/v1",
        timeout_seconds: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ):
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            model=model,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )


def build_adapter(cfg: LLMConfig, transport: httpx.BaseTransport | None = None):
    """Provider 配置入口：由 config.toml 的 llm.provider 选择适配器。"""
    provider = cfg.provider
    if provider == "deepseek":
        if not cfg.deepseek_api_key:
            raise ConfigError("缺少环境变量 DEEPSEEK_API_KEY")
        return DeepSeekAdapter(
            api_key=cfg.deepseek_api_key,
            model=cfg.deepseek_model,
            base_url=cfg.deepseek_base_url,
            timeout_seconds=cfg.llm_timeout_seconds,
            transport=transport,
        )
    if provider == "openai":
        if not cfg.openai_api_key:
            raise ConfigError("缺少环境变量 OPENAI_API_KEY")
        return OpenAICompatibleAdapter(
            base_url=cfg.openai_base_url,
            api_key=cfg.openai_api_key,
            model=cfg.openai_model,
            timeout_seconds=cfg.llm_timeout_seconds,
            transport=transport,
        )
    if provider == "custom":
        if not (cfg.custom_base_url and cfg.custom_model and cfg.custom_api_key):
            raise ConfigError(
                "provider=custom 需要 CUSTOM_LLM_BASE_URL / CUSTOM_LLM_MODEL / CUSTOM_LLM_API_KEY"
            )
        return OpenAICompatibleAdapter(
            base_url=cfg.custom_base_url,
            api_key=cfg.custom_api_key,
            model=cfg.custom_model,
            timeout_seconds=cfg.llm_timeout_seconds,
            transport=transport,
        )
    raise ConfigError(f"不支持的 LLM_PROVIDER: {provider!r}（支持 deepseek/openai/custom）")
