"""LLM 客户端封装：OpenAI 兼容协议、指数退避重试、JSON 修复。"""

from __future__ import annotations

import json
import time
from functools import lru_cache
from string import Template
from typing import Any

from app.config import get_settings


@lru_cache
def load_prompt(name: str) -> Template:
    path = get_settings().prompts_dir / f"{name}.md"
    return Template(path.read_text(encoding="utf-8"))


def render_prompt(name: str, **kwargs: Any) -> str:
    return load_prompt(name).substitute(**kwargs)


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出中提取第一个完整 JSON 对象，容忍 ```json 包裹与前后废话。"""
    if not text:
        raise ValueError("模型输出为空")

    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]

    start = cleaned.find("{")
    if start < 0:
        raise ValueError("模型输出中未找到 JSON 对象")

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(cleaned)):
        char = cleaned[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return json.loads(cleaned[start : index + 1])

    raise ValueError("模型输出的 JSON 不完整")


def _retry_after_seconds(exc: Exception, cap: float = 10.0) -> float | None:
    """读取 429 响应的 Retry-After（秒），无头信息时返回 None。"""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    value = headers.get("retry-after") or headers.get("Retry-After")
    if value is None:
        return None
    try:
        return min(max(float(value), 0.0), cap)
    except (TypeError, ValueError):
        return None


class LLMClient:
    def __init__(self) -> None:
        self._client: Any = None
        self.last_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    @property
    def available(self) -> bool:
        return get_settings().llm_configured

    def reset(self) -> None:
        """运行时切换 base_url / api_key / model 后释放旧客户端。"""
        self._client = None

    def _get_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            settings = get_settings()
            self._client = OpenAI(
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key,
                timeout=settings.llm_timeout_sec,
                # SDK 层不再重试，避免与应用层 3 次退避叠加放大请求数
                max_retries=0,
            )
        return self._client

    def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        temperature: float = 0.1,
        max_tokens: int | None = None,
    ) -> str:
        """调用模型，失败时最多重试 3 次（1s/2s/4s 指数退避）。"""
        settings = get_settings()
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                kwargs: dict[str, Any] = {
                    "model": settings.llm_model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                }
                if json_mode and attempt == 0:
                    # 部分 OpenAI 兼容网关不支持 response_format，首次失败后自动降级为纯文本 JSON
                    kwargs["response_format"] = {"type": "json_object"}
                if max_tokens is not None:
                    kwargs["max_tokens"] = max_tokens
                response = self._get_client().chat.completions.create(**kwargs)
                usage = getattr(response, "usage", None)
                if usage is not None:
                    self.last_usage = {
                        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
                    }
                content = response.choices[0].message.content or ""
                if not content.strip():
                    raise ValueError("模型返回空内容")
                return content
            except Exception as exc:  # 网络、限流、鉴权等统一重试后降级
                last_error = exc
                if attempt < 2:
                    wait = _retry_after_seconds(exc)
                    time.sleep(wait if wait is not None else 2**attempt)
        raise RuntimeError(f"LLM 调用失败：{last_error}")


llm_client = LLMClient()
