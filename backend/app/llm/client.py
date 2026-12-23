"""OpenAI 兼容的大模型客户端（DeepSeek / 通义 / 智谱 / Ollama / LiteLLM 均可）。

- chat_completion：同步、带重试，用于定时报表、标题生成等后台任务
- stream_chat：异步流式，用于聊天 SSE
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import AsyncIterator, Iterable

import httpx

from ..config import get_settings

logger = logging.getLogger("app.llm")


class LLMError(Exception):
    """大模型调用失败（网络、鉴权、限流、响应异常等）。"""


def _chat_url() -> str:
    base = get_settings().llm_base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _headers() -> dict:
    settings = get_settings()
    return {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }


def friendly_http_error(status_code: int, body: bytes | str) -> str:
    text = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else (body or "")
    message = text[:200]
    try:
        data = json.loads(text)
        message = (data.get("error") or {}).get("message") or data.get("message") or message
    except (ValueError, AttributeError):
        pass
    message = str(message)[:300]
    if status_code == 401:
        return "LLM 鉴权失败（401），请检查 LLM_API_KEY"
    if status_code == 402:
        return "LLM 账户余额不足（402）"
    if status_code == 429:
        return f"LLM 请求触发限流（429）：{message}"
    return f"LLM 调用失败（HTTP {status_code}）：{message}"


def _is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or status_code >= 500


def chat_completion(
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    timeout: float | None = None,
    client: httpx.Client | None = None,
    sleep=time.sleep,
) -> dict:
    """同步调用（带指数退避重试）。返回 content / model / tokens / latency_ms。"""
    settings = get_settings()
    if not settings.llm_api_key:
        raise LLMError("未配置 LLM_API_KEY，无法调用大模型")
    model = model or settings.llm_default_model
    payload: dict = {"model": model, "messages": messages, "temperature": temperature, "stream": False}
    if max_tokens:
        payload["max_tokens"] = max_tokens

    timeout = timeout or settings.llm_timeout_seconds
    attempts = 1 + max(0, settings.llm_max_retries)
    last_error = "未知错误"
    started = time.perf_counter()

    owns_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(timeout, connect=10.0))
    try:
        for attempt in range(attempts):
            try:
                resp = http.post(_chat_url(), headers=_headers(), json=payload)
                if resp.status_code >= 400:
                    last_error = friendly_http_error(resp.status_code, resp.content)
                    if _is_retryable_status(resp.status_code) and attempt < attempts - 1:
                        logger.warning("LLM 调用失败将重试 attempt=%s: %s", attempt + 1, last_error)
                        sleep(min(0.8 * (2**attempt), 4.0))
                        continue
                    raise LLMError(last_error)
                data = resp.json()
                choices = data.get("choices") or []
                content = ""
                if choices:
                    content = ((choices[0].get("message") or {}).get("content")) or ""
                if not content.strip():
                    finish = choices[0].get("finish_reason") if choices else None
                    details = (data.get("usage") or {}).get("completion_tokens_details") or {}
                    if finish == "length" and details.get("reasoning_tokens"):
                        raise LLMError(
                            f"LLM 推理过程耗尽了 max_tokens（reasoning_tokens={details.get('reasoning_tokens')}），未产出正文；请调大 max_tokens"
                        )
                    raise LLMError("LLM 返回了空内容")
                usage = data.get("usage") or {}
                return {
                    "content": content,
                    "model": data.get("model") or model,
                    "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                    "completion_tokens": int(usage.get("completion_tokens") or 0),
                    "reasoning_tokens": int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0),
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                }
            except httpx.TimeoutException as exc:
                last_error = f"LLM 请求超时（{timeout}s）"
                if attempt < attempts - 1:
                    logger.warning("LLM 超时重试 attempt=%s", attempt + 1)
                    sleep(min(0.8 * (2**attempt), 4.0))
                    continue
                raise LLMError(last_error) from exc
            except httpx.HTTPError as exc:
                last_error = f"LLM 网络错误：{exc.__class__.__name__}"
                if attempt < attempts - 1:
                    logger.warning("LLM 网络错误重试 attempt=%s: %s", attempt + 1, exc)
                    sleep(min(0.8 * (2**attempt), 4.0))
                    continue
                raise LLMError(last_error) from exc
    finally:
        if owns_client:
            http.close()
    raise LLMError(last_error)


async def stream_chat(
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float = 0.6,
    max_tokens: int | None = None,
) -> AsyncIterator[dict]:
    """异步流式调用。产出事件：
    {"type": "delta", "content": str}
    {"type": "reasoning", "content": str}
    {"type": "usage", "prompt_tokens": int, "completion_tokens": int, "model": str}
    """
    settings = get_settings()
    if not settings.llm_api_key:
        raise LLMError("未配置 LLM_API_KEY，无法调用大模型")
    model = model or settings.llm_default_model
    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens
    timeout = httpx.Timeout(settings.llm_timeout_seconds, connect=10.0)

    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            async with client.stream("POST", _chat_url(), headers=_headers(), json=payload) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    raise LLMError(friendly_http_error(resp.status_code, body))
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                        yield {
                            "type": "usage",
                            "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                            "completion_tokens": int(usage.get("completion_tokens") or 0),
                            "model": chunk.get("model") or model,
                        }
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("reasoning_content"):
                            yield {"type": "reasoning", "content": delta["reasoning_content"]}
                        if delta.get("content"):
                            yield {"type": "delta", "content": delta["content"]}
        except httpx.TimeoutException as exc:
            raise LLMError(f"LLM 请求超时（{settings.llm_timeout_seconds}s）") from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM 网络错误：{exc.__class__.__name__}") from exc


def list_models() -> dict:
    settings = get_settings()
    return {"models": settings.models, "default": settings.llm_default_model}


def describe_messages(messages: Iterable[dict]) -> int:
    """粗略估算字符数（仅用于日志）。"""
    return sum(len(m.get("content", "")) for m in messages)
