"""单轮积分预算闸门（contextvar）。

预扣结算把「本轮最多可消耗的计费 tokens」放进 ContextVar：
每次 LLM 调用按 prompt 估算 + 已消耗把 ``max_tokens`` 截断到剩余预算内，
响应后按实际 usage 扣减预算。这样低余额账号也能继续对话，
同时不会出现超过预扣额/余额的「白用」；预算耗尽时直接拒绝本轮后续模型调用。

只在单轮执行上下文内生效；未激活（单机模式/超管/后台任务）时所有函数均为透传。
"""

from __future__ import annotations

import math
import threading
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Iterator

# 一次模型调用至少需要预留的加权 token 数（低于该值直接提示额度不足）
MIN_CALL_BUDGET_TOKENS = 64
# 未显式指定 max_tokens 时，预算模式下默认给单次输出设置的上限
DEFAULT_BUDGET_MAX_TOKENS = 4096


class TurnBudgetExceeded(RuntimeError):
    """本轮积分预算不足以继续发起 LLM 调用。"""


@dataclass
class TurnBudget:
    limit_tokens: int
    remaining_tokens: int
    used_tokens: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def remaining(self) -> int:
        with self._lock:
            return self.remaining_tokens

    def consume_weighted(self, weighted_tokens: int) -> None:
        if weighted_tokens <= 0:
            return
        with self._lock:
            self.remaining_tokens -= weighted_tokens
            self.used_tokens += weighted_tokens


_budget_var: ContextVar[TurnBudget | None] = ContextVar("ad_agent_turn_budget", default=None)


def activate_turn_budget(tokens: int) -> Token | None:
    """激活本轮预算（单位：计费 tokens，已含模型权重）；tokens<=0 表示不限，返回 None。"""
    limit = max(0, int(tokens or 0))
    if limit <= 0:
        return None
    return _budget_var.set(TurnBudget(limit_tokens=limit, remaining_tokens=limit))


def deactivate_turn_budget(token: Token | None) -> None:
    if token is None:
        return
    try:
        _budget_var.reset(token)
    except ValueError:
        # 跨线程/跨 context 重置失败时兜底清空，避免预算泄漏到后续调用
        _budget_var.set(None)


def current_turn_budget() -> TurnBudget | None:
    return _budget_var.get()


@contextmanager
def turn_budget(tokens: int) -> Iterator[TurnBudget | None]:
    """with 语法快捷入口，供 /context/compact 等独立入口使用。"""
    token = activate_turn_budget(tokens)
    budget = current_turn_budget() if token is not None else None
    try:
        yield budget
    finally:
        deactivate_turn_budget(token)


def estimate_text_tokens(text: Any) -> int:
    """保守估算文本 tokens：中文等非 ASCII 按 1 token/字，ASCII 按 4 字符/token。"""
    raw = str(text or "")
    if not raw:
        return 0
    ascii_count = sum(1 for ch in raw if ord(ch) < 128)
    non_ascii = len(raw) - ascii_count
    return non_ascii + (ascii_count + 3) // 4 + 1


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    total = 4 * len(messages) + 8
    for item in messages:
        total += estimate_text_tokens(item.get("content"))
    return max(1, total)


def cap_max_tokens(
    messages: list[dict[str, Any]],
    weight: float,
    requested_total: int | None,
    *,
    extra_prompt_tokens: int = 0,
) -> int | None:
    """按当前预算截断单次调用的 max_tokens（requested_total 已包含思考倍率）。

    extra_prompt_tokens 用于图片等无法按文本估算的输入（如视觉模型的图片 token 预估）。
    返回截断后的 max_tokens；未激活预算时原样返回 requested_total。
    预算连 prompt 都覆盖不了时抛 TurnBudgetExceeded。
    """
    budget = _budget_var.get()
    if budget is None:
        return requested_total
    safe_weight = max(0.1, min(float(weight or 1.0), 20.0))
    prompt_est = estimate_messages_tokens(messages) + max(0, int(extra_prompt_tokens or 0))
    prompt_weighted = int(math.ceil(prompt_est * safe_weight))
    remaining = budget.remaining()
    allowed_weighted = remaining - prompt_weighted
    min_needed = int(math.ceil(MIN_CALL_BUDGET_TOKENS * safe_weight))
    if allowed_weighted < min_needed:
        raise TurnBudgetExceeded(
            "本轮可用积分额度不足，已停止继续调用模型；请联系超级管理员分配积分"
        )
    allowed_raw = int(allowed_weighted / safe_weight)
    if allowed_raw < MIN_CALL_BUDGET_TOKENS:
        raise TurnBudgetExceeded(
            "本轮可用积分额度不足，已停止继续调用模型；请联系超级管理员分配积分"
        )
    if requested_total is None:
        return min(DEFAULT_BUDGET_MAX_TOKENS, allowed_raw)
    return max(MIN_CALL_BUDGET_TOKENS, min(int(requested_total), allowed_raw))


def record_turn_usage(usage: dict[str, Any] | None, weight: float) -> None:
    """把一次模型调用的实际/估算 usage 从本轮预算中扣除。"""
    budget = _budget_var.get()
    if budget is None or not isinstance(usage, dict):
        return
    total = int(usage.get("total_tokens") or 0)
    if total <= 0:
        total = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
    if total <= 0:
        return
    safe_weight = max(0.1, min(float(weight or 1.0), 20.0))
    budget.consume_weighted(int(math.ceil(total * safe_weight)))
