"""LLM 客户端封装：OpenAI 兼容协议、指数退避重试、JSON 修复。"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from functools import lru_cache
from string import Template
from typing import Any, Callable

import httpx

from app.config import (
    active_model_profile,
    fallback_model_profile,
    get_settings,
    normalize_model_capabilities,
)
from app.core import llm_budget
from app.core.llm_budget import TurnBudgetExceeded

# prompt 内容指纹：{name: blake2b 前 16 位}——trace 日志与评估报告用来判断提示词是否变更
_PROMPT_HASHES: dict[str, str] = {}


def _profile_credit_weight(profile: dict[str, Any] | None) -> float:
    """模型计费权重（与 credits.model_credit_weight 同口径，默认 1.0）。"""
    try:
        weight = float((profile or {}).get("credit_weight") or 1.0)
    except (TypeError, ValueError):
        weight = 1.0
    if weight != weight:  # NaN
        weight = 1.0
    return max(0.1, min(weight, 20.0))


@lru_cache
def load_prompt(name: str) -> Template:
    path = get_settings().prompts_dir / f"{name}.md"
    raw = path.read_text(encoding="utf-8")
    _PROMPT_HASHES[name] = hashlib.blake2b(raw.encode("utf-8"), digest_size=8).hexdigest()
    return Template(raw)


def prompt_hash(name: str) -> str:
    """单个 prompt 的内容指纹（首次调用时自动加载）。"""
    load_prompt(name)
    return _PROMPT_HASHES.get(name, "")


def prompt_hashes_snapshot() -> dict[str, str]:
    """全部已加载 prompt 的指纹快照（trace_log 与评估报告用）。"""
    return dict(_PROMPT_HASHES)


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


def _reasoning_meta(response: Any, thinking: str, elapsed: float) -> dict[str, Any]:
    """提取本次思考过程：深度思考才有 reasoning_content，快速模式只留耗时。

    思考文本只用于前端折叠展示，过长没有意义，按 4000 字截断。
    """
    choices = getattr(response, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    text = str(getattr(message, "reasoning_content", "") or "").strip()
    details = getattr(getattr(response, "usage", None), "completion_tokens_details", None)
    return {
        "mode": "deep" if thinking == "enabled" else "fast",
        "text": text[:4000],
        "chars": len(text),
        "tokens": int(getattr(details, "reasoning_tokens", 0) or 0),
        "seconds": round(elapsed, 2),
    }


class ModelListError(Exception):
    """模型列表获取失败；message 直接面向设置页展示，避免泄露服务端响应细节。"""


def _model_capability_hints(payload: Any) -> dict[str, list[str]]:
    """从 /models 返回的元数据中提取模型能力提示（OpenRouter 等网关会带模态字段）。

    只读取能力/模态相关字段，不扫描 id/name，避免模型名里的 vision 等字样干扰；
    服务商没有返回元数据时返回空字典，由前端按模型名规则兜底。
    """
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = next(
            (
                payload[key]
                for key in ("data", "models", "result", "items")
                if isinstance(payload.get(key), list)
            ),
            [],
        )
    else:
        items = []

    meta_fields = (
        "capabilities",
        "modalities",
        "input_modalities",
        "output_modalities",
        "supported_modalities",
        "supported_input_types",
        "architecture",
        "features",
    )
    flag_fields = (
        ("supports_vision", "vision"),
        ("vision", "vision"),
        ("supports_image", "vision"),
        ("image_input", "vision"),
        ("supports_video", "video"),
        ("video_input", "video"),
    )

    def _collect_tokens(node: Any, tokens: set[str]) -> None:
        if isinstance(node, str):
            for part in re.split(r"[^a-z0-9]+", node.lower()):
                if part:
                    tokens.add(part)
        elif isinstance(node, dict):
            for key, value in node.items():
                key_lower = str(key).lower()
                if isinstance(value, bool):
                    if value and key_lower in {"vision", "image", "video", "text", "multimodal"}:
                        tokens.add(key_lower)
                    continue
                _collect_tokens(value, tokens)
        elif isinstance(node, (list, tuple, set)):
            for item in node:
                _collect_tokens(item, tokens)

    hints: dict[str, list[str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
        if not model_id:
            continue
        tokens: set[str] = set()
        for field in meta_fields:
            if field in item:
                _collect_tokens(item[field], tokens)
        for field, capability in flag_fields:
            value = item.get(field)
            if value is True:
                tokens.add(capability)
            elif isinstance(value, str) and value.strip():
                _collect_tokens(value, tokens)
        if not tokens:
            continue
        caps: set[str] = set()
        if any(token == "text" or token.startswith("text") for token in tokens):
            caps.add("text")
        if any(
            token in {"vision", "visual", "vl", "multimodal", "image"}
            or "image" in token
            for token in tokens
        ):
            caps.add("vision")
        if any("video" in token for token in tokens):
            caps.update(("vision", "video"))
        if not caps:
            continue
        # 对话模型默认具备文本能力（即使元数据只列了 input_modalities=image）
        caps.add("text")
        hints[model_id] = normalize_model_capabilities(sorted(caps))
    return hints


def _model_ids(payload: Any) -> list[str]:
    """兼容 OpenAI 标准 data 列表及少数网关的 models/result 结构。"""
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = next(
            (
                payload[key]
                for key in ("data", "models", "result", "items")
                if isinstance(payload.get(key), list)
            ),
            [],
        )
    else:
        items = []

    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if isinstance(item, str):
            value = item
        elif isinstance(item, dict):
            value = item.get("id") or item.get("name") or item.get("model")
        else:
            value = getattr(item, "id", None)
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return sorted(result, key=str.lower)


def _fetch_models_payload(base_url: str, api_key: str, *, timeout: float) -> Any:
    url = base_url.strip().rstrip("/")
    if not url.lower().endswith("/models"):
        url = f"{url}/models"

    headers = {"Accept": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise ModelListError("鉴权失败，请检查 API Key") from exc
        if status == 404:
            raise ModelListError("该服务没有提供 /models 接口，请手动填写模型名") from exc
        if status == 429:
            raise ModelListError("请求过于频繁，请稍后再试") from exc
        if status >= 500:
            raise ModelListError(f"模型服务暂时不可用（HTTP {status}）") from exc
        raise ModelListError(f"获取模型列表失败（HTTP {status}）") from exc
    except httpx.RequestError as exc:
        raise ModelListError("无法连接 Base URL，请检查地址与网络") from exc
    except ValueError as exc:
        raise ModelListError("服务返回的不是合法 JSON，无法解析模型列表") from exc


def list_available_models_catalog(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 15.0,
) -> tuple[list[str], dict[str, list[str]]]:
    """读取 /models：返回可用模型 ID 与服务商元数据中的能力提示。"""
    payload = _fetch_models_payload(base_url, api_key, timeout=timeout)
    ids = _model_ids(payload)[:500]
    allowed = set(ids)
    hints = {
        name: caps
        for name, caps in _model_capability_hints(payload).items()
        if name in allowed
    }
    return ids, hints


def list_available_models(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 15.0,
) -> list[str]:
    """读取 OpenAI 兼容服务的 /models，返回可用模型 ID。"""
    models, _hints = list_available_models_catalog(base_url, api_key, timeout=timeout)
    return models


class LLMClient:
    def __init__(self) -> None:
        self._client: Any = None
        self._alt_clients: dict[tuple[str, str, int], Any] = {}
        # 客户端缓存（懒创建/淘汰/重置）互斥：并发线程同时懒建会重复建连接池，
        # 迭代期间被别的线程插入会抛 dict changed size
        self._clients_lock = threading.Lock()
        # 每次调用结果按线程隔离：并发请求（多会话 / 定时任务 / IM）互不串账。
        # 访问器仍是 last_usage / last_meta / last_call_model / last_reasoning 属性，
        # 节点在调用返回后立即读取同一线程内的快照。
        self._local = threading.local()

    def _state(self) -> Any:
        state = self._local
        if not hasattr(state, "usage"):
            state.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            state.meta = {}
            state.call_model = {}
            state.reasoning = {}
        return state

    @property
    def last_usage(self) -> dict[str, int]:
        return self._state().usage

    @last_usage.setter
    def last_usage(self, value: dict[str, int]) -> None:
        self._state().usage = value

    @property
    def last_meta(self) -> dict[str, Any]:
        return self._state().meta

    @last_meta.setter
    def last_meta(self, value: dict[str, Any]) -> None:
        self._state().meta = value

    @property
    def last_call_model(self) -> dict[str, Any]:
        return self._state().call_model

    @last_call_model.setter
    def last_call_model(self, value: dict[str, Any]) -> None:
        self._state().call_model = value

    @property
    def last_reasoning(self) -> dict[str, Any]:
        return self._state().reasoning

    @last_reasoning.setter
    def last_reasoning(self, value: dict[str, Any]) -> None:
        self._state().reasoning = value

    @property
    def available(self) -> bool:
        return get_settings().llm_configured

    def reset(self) -> None:
        """运行时切换 base_url / api_key / model 后丢弃旧客户端引用。

        不主动 close：其他线程可能正拿着同一客户端在流式请求中，close 掉底层
        连接池会让在途请求中途失败；旧客户端失去引用后由 GC 回收连接。
        """
        with self._clients_lock:
            self._client = None
            self._alt_clients = {}

    def _get_client(self, profile: dict[str, Any] | None = None) -> Any:
        if profile is None:
            with self._clients_lock:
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

        settings = get_settings()
        base_url = str(profile.get("base_url") or "").strip()
        api_key = str(profile.get("api_key") or "").strip()
        timeout = int(profile.get("timeout_sec") or settings.llm_timeout_sec)
        is_active = (
            str(profile.get("name") or "") == settings.llm_active_model
            and base_url == settings.llm_base_url
        )
        if is_active and not api_key:
            api_key = str(settings.llm_api_key or "").strip()
        # 只有地址、密钥、超时都与当前激活配置一致时才复用主客户端；
        # 逐条测试允许临时改 Key 或超时，不能被旧客户端掩盖。
        if (
            is_active
            and api_key == str(settings.llm_api_key or "").strip()
            and timeout == settings.llm_timeout_sec
        ):
            return self._get_client(None)
        key = (base_url, api_key, timeout)
        with self._clients_lock:
            client = self._alt_clients.get(key)
            if client is None:
                from openai import OpenAI

                # 限制备用客户端缓存条数：管理员反复试不同 Key/地址时不会无限累积连接池。
                # 淘汰只丢引用不 close：被淘汰客户端可能仍在别的线程请求中
                if len(self._alt_clients) >= 8:
                    self._alt_clients.pop(next(iter(self._alt_clients)), None)
                client = OpenAI(
                    base_url=base_url,
                    api_key=api_key,
                    timeout=timeout,
                    max_retries=0,
                )
                self._alt_clients[key] = client
            return client

    @staticmethod
    def _profile_values(
        profile: dict[str, Any] | None, settings: Any
    ) -> tuple[str, str, str, int, str]:
        if profile is None:
            thinking = str(
                active_model_profile(settings).get("thinking") or settings.llm_thinking or ""
            ).strip().lower()
            return (
                settings.llm_base_url,
                settings.llm_api_key,
                settings.llm_model,
                settings.llm_timeout_sec,
                thinking,
            )

        name = str(profile.get("name") or "")
        is_active = name == settings.llm_active_model
        base_url = str(
            profile.get("base_url") or (settings.llm_base_url if is_active else "")
        ).strip()
        api_key = str(
            profile.get("api_key") or (settings.llm_api_key if is_active else "")
        ).strip()
        model = str(profile.get("model") or (settings.llm_model if is_active else "")).strip()
        timeout = int(profile.get("timeout_sec") or settings.llm_timeout_sec)
        thinking = str(
            profile.get("thinking") or (settings.llm_thinking if is_active else "") or ""
        ).strip().lower()
        return base_url, api_key, model, timeout, thinking

    def _call_profile(
        self,
        profile: dict[str, Any] | None,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool,
        temperature: float,
        max_tokens: int | None,
        attempts: int = 3,
        thinking_override: str | None = None,
    ) -> str:
        settings = get_settings()
        base_url, api_key, model, _timeout, thinking = self._profile_values(profile, settings)
        if not (base_url and api_key and model):
            raise RuntimeError("模型配置不完整（Base URL / API Key / 模型名）")
        # 思考模型（如 LongCat）的 reasoning token 计入 max_tokens 且显著增加延迟，
        # 关闭优先级：单次请求覆盖（深度思考）> 模型档位 thinking 字段 >
        # LLM_THINKING 环境变量 > LongCat 系模型默认 disabled（其 API 默认开思考）；
        # 其他网关不传该参数保持兼容
        override = str(thinking_override or "").strip().lower()
        if override in {"enabled", "disabled"} and "longcat" in model.lower():
            thinking = override
        if not thinking and "longcat" in model.lower():
            thinking = "disabled"

        weight = _profile_credit_weight(profile)
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            self.last_meta = {}
            try:
                kwargs: dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                }
                if thinking in {"enabled", "disabled"}:
                    kwargs["extra_body"] = {"thinking": {"type": thinking}}
                if json_mode and attempt == 0:
                    # 部分 OpenAI 兼容网关不支持 response_format，首次失败后自动降级为纯文本 JSON
                    kwargs["response_format"] = {"type": "json_object"}
                requested_total = None
                if max_tokens is not None:
                    # 开思考时给 4 倍余量，避免 reasoning 占满 max_tokens 截断正文
                    requested_total = max_tokens * 4 if thinking == "enabled" else max_tokens
                # 单轮预算闸门：按 prompt 估算 + 剩余额度截断 max_tokens，低余额不白用
                capped_total = llm_budget.cap_max_tokens(messages, weight, requested_total)
                if capped_total is not None:
                    kwargs["max_tokens"] = capped_total
                started = time.perf_counter()
                response = self._get_client(profile).chat.completions.create(**kwargs)
                elapsed = time.perf_counter() - started
                usage = getattr(response, "usage", None)
                content = response.choices[0].message.content or ""
                if usage is not None:
                    self.last_usage = {
                        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
                    }
                else:
                    # 部分网关不回 usage：按 prompt + 输出做保守估算，避免零扣费
                    prompt_est = llm_budget.estimate_messages_tokens(messages)
                    completion_est = max(
                        0, llm_budget.estimate_text_tokens(content) - 1
                    ) if content else 0
                    self.last_usage = {
                        "prompt_tokens": prompt_est,
                        "completion_tokens": completion_est,
                        "total_tokens": prompt_est + completion_est,
                    }
                if (self.last_usage.get("total_tokens") or 0) <= 0:
                    self.last_usage["total_tokens"] = int(
                        self.last_usage.get("prompt_tokens", 0) or 0
                    ) + int(self.last_usage.get("completion_tokens", 0) or 0)
                llm_budget.record_turn_usage(self.last_usage, weight)
                self.last_meta = _response_meta(response)
                if not content.strip():
                    meta_note = _meta_note(self.last_meta)
                    if self.last_meta.get("finish_reason") == "length":
                        # 推理模型把 max_tokens 全用在 reasoning 上，正文为空
                        raise ValueError(f"模型推理占满 max_tokens，正文为空{meta_note}")
                    raise ValueError(f"模型返回空内容{meta_note}")
                self.last_reasoning = _reasoning_meta(response, thinking, elapsed)
                return content
            except TurnBudgetExceeded:
                raise
            except Exception as exc:  # 网络、限流、鉴权等统一重试后降级
                last_error = exc
                if attempt < max(1, attempts) - 1:
                    wait = _retry_after_seconds(exc)
                    time.sleep(wait if wait is not None else 2**attempt)
        raise RuntimeError(str(last_error))

    @staticmethod
    def _fit_history(
        profile: dict[str, Any] | None,
        history: list[dict[str, Any]],
        system: str,
        user: str,
    ) -> list[dict[str, Any]]:
        """按候选模型的上下文窗口从最新往前保留历史。

        兜底模型窗口可能比主模型小（如 128K vs 512K），不做裁剪会把
        主模型的完整上下文原样发过去、整轮超窗失败；这里从最新一条
        往前累计估算 token，超出预算即丢弃更早的历史，保证兜底接管后
        会话仍带着最近的上下文连续作答。
        """
        window = int((profile or {}).get("context_window") or 0)
        if not window or not history:
            return list(history)

        def est(text: str) -> int:
            # 中英混排经验值：约 1.5 字符 / token
            return (len(text) * 2) // 3 + 1

        # 预留 system + 本轮 user + 回答空间；小窗口模型按比例预留，避免挤光历史
        reserve_answer = min(4096, max(512, int(window * 0.2)))
        reserved = est(system) + est(user) + reserve_answer
        budget = max(0, int(window * 0.8) - reserved)
        kept: list[dict[str, Any]] = []
        total = 0
        for item in reversed(history):
            cost = est(str(item.get("content", "") or ""))
            if kept and total + cost > budget:
                break
            kept.append(item)
            total += cost
        kept.reverse()
        return kept

    def chat(
        self,
        system: str,
        user: str,
        *,
        json_mode: bool = False,
        temperature: float = 0.1,
        max_tokens: int | None = None,
        history: list[dict[str, Any]] | None = None,
        profile: dict[str, Any] | None = None,
        allow_fallback: bool = True,
        thinking: str | None = None,
    ) -> str:
        """调用模型；主模型重试后仍失败时自动切换兜底模型，上下文完整带过去。

        profile 可指定一套模型配置（联网 / 视觉等角色），不传则用当前激活模型。
        allow_fallback=False 用于逐条测试配置，避免兜底成功掩盖当前配置失败。
        history 为可选的多轮消息（role 只认 user/assistant），插在 system 之后、
        本轮 user 之前；不传时行为与单轮完全一致。
        thinking 为本轮请求级覆盖（"enabled"/"disabled"），优先级高于档位与环境变量，
        只影响 LongCat 系模型；不传时完全走原有全局配置。
        """
        settings = get_settings()
        history = [
            item
            for item in (history or [])
            if str(item.get("role", "")) in {"user", "assistant"}
            and str(item.get("content", "") or "").strip()
        ]
        self.last_call_model = {}
        self.last_reasoning = {}
        self.last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        primary = profile if profile is not None else active_model_profile(settings)
        candidates: list[dict[str, Any] | None] = [primary]
        fallback = fallback_model_profile(settings) if allow_fallback else None
        primary_name = str((primary or {}).get("name") or "")
        fallback_name = str((fallback or {}).get("name") or "")
        has_fallback = fallback is not None and bool(fallback_name) and fallback_name != primary_name
        if has_fallback:
            candidates.append(fallback)

        last_error: Exception | None = None
        for index, candidate in enumerate(candidates):
            is_fallback = index > 0
            messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
            for item in self._fit_history(candidate, history, system, user):
                messages.append({"role": item["role"], "content": str(item["content"])[:2000]})
            messages.append({"role": "user", "content": user})
            # 主模型有兜底时减到 2 次尝试：瞬时抖动仍能重试，快速失败让兜底尽早接管
            attempts = 2 if (has_fallback and not is_fallback) else 3
            try:
                content = self._call_profile(
                    candidate,
                    messages,
                    json_mode=json_mode,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    attempts=attempts,
                    thinking_override=thinking,
                )
                model_id = self._profile_values(candidate, settings)[2]
                self.last_call_model = {
                    "name": str((candidate or {}).get("name") or "") or str(settings.llm_active_model or ""),
                    "model": model_id,
                    "fallback": is_fallback,
                }
                return content
            except TurnBudgetExceeded:
                raise
            except Exception as exc:
                last_error = exc
                continue
        raise RuntimeError(f"LLM 调用失败：{last_error}")

    def _stream_profile(
        self,
        profile: dict[str, Any] | None,
        messages: list[dict[str, Any]],
        *,
        on_delta: Callable[[str, str], None],
        json_mode: bool,
        temperature: float,
        max_tokens: int | None,
        thinking_override: str | None = None,
    ) -> str:
        """单候选流式调用：逐 token 回调 on_delta("reasoning"|"content", text)。"""
        settings = get_settings()
        base_url, api_key, model, _timeout, thinking = self._profile_values(profile, settings)
        if not (base_url and api_key and model):
            raise RuntimeError("模型配置不完整（Base URL / API Key / 模型名）")
        override = str(thinking_override or "").strip().lower()
        if override in {"enabled", "disabled"} and "longcat" in model.lower():
            thinking = override
        if not thinking and "longcat" in model.lower():
            thinking = "disabled"

        weight = _profile_credit_weight(profile)
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        if thinking in {"enabled", "disabled"}:
            kwargs["extra_body"] = {"thinking": {"type": thinking}}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        requested_total = None
        if max_tokens is not None:
            requested_total = max_tokens * 4 if thinking == "enabled" else max_tokens
        capped_total = llm_budget.cap_max_tokens(messages, weight, requested_total)
        if capped_total is not None:
            kwargs["max_tokens"] = capped_total

        started = time.perf_counter()
        stream = self._get_client(profile).chat.completions.create(**kwargs)
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage_seen = False
        for chunk in stream:
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                usage_seen = True
                self.last_usage = {
                    "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
                    "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
                    "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
                }
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            delta = getattr(choices[0], "delta", None)
            if delta is None:
                continue
            reasoning = getattr(delta, "reasoning_content", None) or (
                getattr(delta, "model_extra", None) or {}
            ).get("reasoning_content")
            if reasoning:
                reasoning_parts.append(str(reasoning))
                on_delta("reasoning", str(reasoning))
            piece = getattr(delta, "content", None)
            if piece:
                content_parts.append(str(piece))
                on_delta("content", str(piece))
        elapsed = time.perf_counter() - started
        content = "".join(content_parts)
        if usage_seen and (self.last_usage.get("total_tokens") or 0) > 0:
            llm_budget.record_turn_usage(self.last_usage, weight)
        else:
            # 流式响应部分网关不回 usage：按 prompt + 实际输出做保守估算，避免整轮零扣费
            prompt_est = llm_budget.estimate_messages_tokens(messages)
            completion_est = llm_budget.estimate_text_tokens(
                content + "".join(reasoning_parts)
            )
            self.last_usage = {
                "prompt_tokens": prompt_est,
                "completion_tokens": max(0, completion_est - 1) if completion_est else 0,
                "total_tokens": prompt_est + (max(0, completion_est - 1) if completion_est else 0),
            }
            llm_budget.record_turn_usage(self.last_usage, weight)
        if reasoning_parts:
            self.last_reasoning = {
                "mode": thinking or "enabled",
                "text": "".join(reasoning_parts)[:4000],
                "chars": len("".join(reasoning_parts)),
                "tokens": 0,
                "seconds": round(elapsed, 2),
            }
        if not content.strip():
            raise ValueError(f"模型返回空内容{_meta_note(self.last_meta)}")
        return content

    def chat_stream(
        self,
        system: str,
        user: str,
        *,
        on_delta: Callable[[str, str], None],
        json_mode: bool = False,
        temperature: float = 0.1,
        max_tokens: int | None = None,
        history: list[dict[str, Any]] | None = None,
        profile: dict[str, Any] | None = None,
        allow_fallback: bool = True,
        thinking: str | None = None,
    ) -> str:
        """流式调用模型：边收边回调，返回完整文本。

        与 chat() 的区别只有传输方式：主模型已吐出内容后中断，不再重试
        （会造成正文重复），直接返回已收到的部分，由调用方按完整性校验处理；
        一个字都没吐出来时仍原样走重试和兜底模型。
        """
        settings = get_settings()
        history = [
            item
            for item in (history or [])
            if str(item.get("role", "")) in {"user", "assistant"}
            and str(item.get("content", "") or "").strip()
        ]
        self.last_call_model = {}
        self.last_reasoning = {}
        self.last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        primary = profile if profile is not None else active_model_profile(settings)
        candidates: list[dict[str, Any] | None] = [primary]
        fallback = fallback_model_profile(settings) if allow_fallback else None
        primary_name = str((primary or {}).get("name") or "")
        fallback_name = str((fallback or {}).get("name") or "")
        if fallback is not None and fallback_name and fallback_name != primary_name:
            candidates.append(fallback)

        last_error: Exception | None = None
        for index, candidate in enumerate(candidates):
            is_fallback = index > 0
            messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
            for item in self._fit_history(candidate, history, system, user):
                messages.append({"role": item["role"], "content": str(item["content"])[:2000]})
            messages.append({"role": "user", "content": user})
            emitted = False

            def tracked(kind: str, text: str, _emit=on_delta) -> None:
                nonlocal emitted
                if text:
                    emitted = True
                _emit(kind, text)

            try:
                content = self._stream_profile(
                    candidate,
                    messages,
                    on_delta=tracked,
                    json_mode=json_mode,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    thinking_override=thinking,
                )
            except TurnBudgetExceeded:
                raise
            except Exception as exc:
                last_error = exc
                # 已经吐过字的流不能换模型重来，否则前端会看到两段正文
                if emitted:
                    return ""
                continue
            model_id = self._profile_values(candidate, settings)[2]
            self.last_call_model = {
                "name": str((candidate or {}).get("name") or "")
                or str(settings.llm_active_model or ""),
                "model": model_id,
                "fallback": is_fallback,
            }
            return content
        raise RuntimeError(f"LLM 调用失败：{last_error}")


llm_client = LLMClient()
