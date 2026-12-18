"""报告结果缓存：同一份数据 + 等价问句 + 同一模型时复用上一次生成的报告。

设计边界：
- 缓存命中只跳过「LLM 写报告」这一步；SQL 取数、校验、行数/日期口径每次照常执行，
  所以数据更新后指纹变化会自然失效，不会拿旧数字编新答案。
- key = 归一化问句 + 数据指纹（日期区间/行/异常/环比/列/模型/形态/偏好文本/知识文档）。
- 进程内 TTL + LRU；配置了 Redis 时同时写 Redis，多 worker 共享。
- 只缓存成功生成的报告（answer 完整），不缓存模板降级结果。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from typing import Any

logger = logging.getLogger(__name__)

_PREFIX = "adcache:report:"
_LOCK = threading.Lock()
# key -> (expire_at, payload)
_STORE: "OrderedDict[str, tuple[float, dict[str, Any]]]" = OrderedDict()
# 近似匹配用：指纹 -> [(归一化问句, key, expire_at)]，用于处理「帮我看看…」这类同义改写
_INDEX: dict[str, list[tuple[str, str, float]]] = {}

_PUNCT_RE = re.compile(r"[\s，。、；：？！,.;:?!\"'“”‘’（）()\[\]【】<>《》~·\-—_]+")
_PREFIXES = (
    "麻烦帮我",
    "麻烦",
    "请帮我",
    "请你",
    "请问",
    "请",
    "帮我",
    "帮忙",
    "我想知道",
    "我想看",
    "想知道",
    "给我看看",
    "给我",
    "看看",
    "看下",
    "查一下",
    "查询一下",
    "查下",
    "查询",
    "统计一下",
    "统计",
)
_SUFFIXES = ("可以吗", "好吗", "怎么样", "如何", "是什么", "是多少", "有多少", "吗", "呢", "呀", "啊", "吧")


def normalize_question(question: str) -> str:
    """归一化问句：去标点空格、寒暄前缀与疑问尾缀，保留业务实体词。"""
    text = str(question or "").strip().lower()
    text = _PUNCT_RE.sub("", text)
    changed = True
    while changed and text:
        changed = False
        for prefix in _PREFIXES:
            if text.startswith(prefix) and len(text) > len(prefix) + 1:
                text = text[len(prefix) :]
                changed = True
                break
    changed = True
    while changed and len(text) > 3:
        changed = False
        for suffix in _SUFFIXES:
            if text.endswith(suffix) and len(text) > len(suffix) + 1:
                text = text[: -len(suffix)]
                changed = True
                break
    return text


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _similar(a: str, b: str) -> bool:
    """近似判定：完全相等，或字二元组 Jaccard ≥ 0.86 且长度接近。"""
    if a == b:
        return True
    if not a or not b or abs(len(a) - len(b)) > max(3, len(a) // 4):
        return False
    ga, gb = _bigrams(a), _bigrams(b)
    if not ga or not gb:
        return False
    return len(ga & gb) / len(ga | gb) >= 0.86


def build_key(
    *,
    question: str,
    rows: Any,
    anomalies: Any = None,
    period_changes: Any = None,
    date_start: str = "",
    date_end: str = "",
    model: str = "",
    shape: str = "",
    thinking: str = "",
    preferences: str = "",
    knowledge_names: list[str] | None = None,
    columns: Any = None,
) -> tuple[str, str]:
    """返回 (指纹, 归一化问句)。指纹相同代表数据/模型/形态一致。"""
    payload = {
        "rows": rows,
        "anomalies": anomalies or [],
        "period": period_changes or [],
        "ds": date_start,
        "de": date_end,
        "model": model,
        "shape": shape,
        "thinking": thinking,
        "pref": preferences or "",
        "kn": sorted(knowledge_names or []),
        "cols": columns or [],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    fingerprint = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
    return fingerprint, normalize_question(question)


def _redis() -> Any | None:
    try:
        from app.core import shared_state

        return shared_state.get_redis()
    except Exception:
        return None


def get(fingerprint: str, norm_question: str) -> dict[str, Any] | None:
    """读取缓存：先精确 key，再同指纹下近似问句。"""
    if not norm_question:
        return None
    now = time.time()
    exact_key = hashlib.sha1(f"{fingerprint}:{norm_question}".encode("utf-8")).hexdigest()
    with _LOCK:
        hit = _STORE.get(exact_key)
        if hit and hit[0] > now:
            _STORE.move_to_end(exact_key)
            return dict(hit[1])
        if hit:
            _STORE.pop(exact_key, None)
        best_key = ""
        for q, key, expire in _INDEX.get(fingerprint, []):
            if expire > now and _similar(norm_question, q):
                best_key = key
                break
        if best_key:
            near = _STORE.get(best_key)
            if near and near[0] > now:
                _STORE.move_to_end(best_key)
                return dict(near[1])
    client = _redis()
    if client is not None:
        try:
            raw = client.get(f"{_PREFIX}{fingerprint}:{norm_question}")
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data
        except Exception as exc:  # noqa: BLE001
            logger.debug("report cache redis get failed: %s", exc)
    return None


def put(
    fingerprint: str,
    norm_question: str,
    payload: dict[str, Any],
    ttl_sec: int,
    max_items: int = 256,
) -> None:
    if not norm_question or not payload:
        return
    ttl = max(30, int(ttl_sec or 600))
    now = time.time()
    expire = now + ttl
    key = hashlib.sha1(f"{fingerprint}:{norm_question}".encode("utf-8")).hexdigest()
    with _LOCK:
        _STORE[key] = (expire, dict(payload))
        _STORE.move_to_end(key)
        # 清理过期 + 超量淘汰最久未用
        expired = [k for k, (exp, _) in _STORE.items() if exp <= now]
        for k in expired:
            _STORE.pop(k, None)
        while len(_STORE) > max(1, int(max_items or 256)):
            old_key, _ = _STORE.popitem(last=False)
            for fp in list(_INDEX):
                _INDEX[fp] = [item for item in _INDEX[fp] if item[1] != old_key]
                if not _INDEX[fp]:
                    _INDEX.pop(fp, None)
        bucket = [item for item in _INDEX.get(fingerprint, []) if item[1] != key and item[2] > now]
        bucket.insert(0, (norm_question, key, expire))
        _INDEX[fingerprint] = bucket[:12]
    client = _redis()
    if client is not None:
        try:
            client.setex(
                f"{_PREFIX}{fingerprint}:{norm_question}",
                ttl,
                json.dumps(payload, ensure_ascii=False),
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("report cache redis set failed: %s", exc)


def clear() -> None:
    """清空进程内缓存（测试/重建时用；Redis 条目靠 TTL 过期）。"""
    with _LOCK:
        _STORE.clear()
        _INDEX.clear()


def stats() -> dict[str, int]:
    now = time.time()
    with _LOCK:
        alive = sum(1 for exp, _ in _STORE.values() if exp > now)
        return {"entries": alive, "max": len(_STORE)}
