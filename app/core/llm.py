"""LLM 客户端封装：OpenAI 兼容协议、指数退避重试、JSON 修复。"""

from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from string import Template
from typing import Any

from app.config import active_model_profile, get_settings


@lru_cache
def load_prompt(name: str) -> Template:
    path = get_settings().prompts_dir / f"{name}.md"
    return Template(path.read_text(encoding="utf-8"))


def render_prompt(name: str, **kwargs: Any) -> str:
    return load_prompt(name).substitute(**kwargs)


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    return cleaned


def extract_json(text: str) -> dict[str, Any]:
    """从模型输出中提取第一个完整 JSON 对象，容忍 ```json 包裹与前后废话。"""
    if not text:
        raise ValueError("模型输出为空")

    cleaned = _strip_code_fence(text)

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


_FIELD_RE = re.compile(r'"(sql|answer|conclusion|suggestions)"\s*:\s*', re.I)


def _scan_json_string(text: str, index: int) -> tuple[str, int, bool]:
    """从 index 处的引号开始读取字符串，返回 (值, 结束位置, 是否正常闭合)。"""
    out: list[str] = []
    escaped = False
    position = index + 1
    mapping = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/"}
    while position < len(text):
        char = text[position]
        if escaped:
            out.append(mapping.get(char, char))
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            return "".join(out), position + 1, True
        else:
            out.append(char)
        position += 1
    return "".join(out), position, False


def extract_json_any(text: str) -> dict[str, Any]:
    """优先按完整 JSON 解析；失败时从被截断的输出中尽量抢救字段。

    - sql 必须完整闭合才采用，避免执行半截 SQL；
    - answer/conclusion 允许截断，报告仍可展示前半句；
    - suggestions 只取已完整闭合的字符串项。
    """
    try:
        return extract_json(text)
    except Exception as exc:
        first_error = exc

    cleaned = _strip_code_fence(text)
    result: dict[str, Any] = {}
    for match in _FIELD_RE.finditer(cleaned):
        key = match.group(1).lower()
        position = match.end()
        if key == "suggestions":
            if position >= len(cleaned) or cleaned[position] != "[":
                continue
            tail = cleaned[position:]
            items: list[str] = []
            for item in re.finditer(r'"((?:[^"\\]|\\.)*)"', tail):
                try:
                    items.append(json.loads(f'"{item.group(1)}"'))
                except json.JSONDecodeError:
                    items.append(item.group(1))
                if len(items) >= 2:
                    break
            if items:
                result["suggestions"] = items
            continue
        if position >= len(cleaned) or cleaned[position] != '"':
            continue
        value, _, closed = _scan_json_string(cleaned, position)
        value = value.strip()
        if key == "sql":
            if closed and value:
                result["sql"] = value
        elif value:
            result[key] = value

    if not result:
        raise ValueError(f"模型输出无法解析：{first_error}")
    return result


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


def _response_meta(response: Any) -> dict[str, Any]:
    """提取与失败定位相关的响应元信息（是否截断、思考 token 占比）。"""
    choices = getattr(response, "choices", None) or []
    choice = choices[0] if choices else None
    usage = getattr(response, "usage", None)
    details = getattr(usage, "completion_tokens_details", None)
    return {
        "finish_reason": getattr(choice, "finish_reason", None),
        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "reasoning_tokens": int(getattr(details, "reasoning_tokens", 0) or 0),
    }


def _meta_note(meta: dict[str, Any]) -> str:
    parts = [f"{key}={value}" for key, value in (meta or {}).items() if value not in (None, "")]
    return f"（{', '.join(parts)}）" if parts else ""


class LLMClient:
    def __init__(self) -> None:
        self._client: Any = None
        self.last_usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        # 最近一次响应的 finish_reason / token 构成，供失败时定位原因
        self.last_meta: dict[str, Any] = {}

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
        history: list[dict[str, Any]] | None = None,
    ) -> str:
        """调用模型，失败时最多重试 3 次（1s/2s/4s 指数退避）。

        history 为可选的多轮消息（role 只认 user/assistant），插在 system 之后、
        本轮 user 之前；不传时行为与单轮完全一致。
        """
        settings = get_settings()
        # 思考模型（如 LongCat）的 reasoning token 计入 max_tokens 且显著增加延迟，
        # 关闭优先级：模型档位 thinking 字段 > LLM_THINKING 环境变量 >
        # LongCat 系模型默认 disabled（其 API 默认开思考）；其他网关不传该参数保持兼容
        thinking = str(
            active_model_profile(settings).get("thinking") or settings.llm_thinking or ""
        ).strip().lower()
        if not thinking and "longcat" in str(settings.llm_model).lower():
            thinking = "disabled"
        last_error: Exception | None = None
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for item in history or []:
            role = str(item.get("role", ""))
            content = str(item.get("content", "") or "").strip()
            if role in {"user", "assistant"} and content:
                messages.append({"role": role, "content": content[:2000]})
        messages.append({"role": "user", "content": user})
        for attempt in range(3):
            self.last_meta = {}
            try:
                kwargs: dict[str, Any] = {
                    "model": settings.llm_model,
                    "messages": messages,
                    "temperature": temperature,
                }
                if thinking in {"enabled", "disabled"}:
                    kwargs["extra_body"] = {"thinking": {"type": thinking}}
                if json_mode and attempt == 0:
                    # 部分 OpenAI 兼容网关不支持 response_format，首次失败后自动降级为纯文本 JSON
                    kwargs["response_format"] = {"type": "json_object"}
                if max_tokens is not None:
                    # 开思考时给 4 倍余量，避免 reasoning 占满 max_tokens 截断正文
                    kwargs["max_tokens"] = max_tokens * 4 if thinking == "enabled" else max_tokens
                response = self._get_client().chat.completions.create(**kwargs)
                usage = getattr(response, "usage", None)
                if usage is not None:
                    self.last_usage = {
                        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
                    }
                self.last_meta = _response_meta(response)
                content = response.choices[0].message.content or ""
                if not content.strip():
                    meta_note = _meta_note(self.last_meta)
                    if self.last_meta.get("finish_reason") == "length":
                        # 推理模型把 max_tokens 全用在 reasoning 上，正文为空
                        raise ValueError(f"模型推理占满 max_tokens，正文为空{meta_note}")
                    raise ValueError(f"模型返回空内容{meta_note}")
                return content
            except Exception as exc:  # 网络、限流、鉴权等统一重试后降级
                last_error = exc
                if attempt < 2:
                    wait = _retry_after_seconds(exc)
                    time.sleep(wait if wait is not None else 2**attempt)
        raise RuntimeError(f"LLM 调用失败：{last_error}")


llm_client = LLMClient()
