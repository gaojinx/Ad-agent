"""追问点击事件：记录用户点了哪条推荐追问，并按标签聚合用于优化推荐排序。

存储：logs/followup_clicks.jsonl（追加写，单行一条 JSON；超过 5MB 轮转为 .1 只保留一份）。
聚合：按最近 N 天统计总点击、各标签/问题点击排行；label_weights() 带 60 秒缓存，
供 followups._unique() 把历史点击率高的标签优先排在前面。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_META_LOCK = threading.Lock()
_WEIGHTS_CACHE: dict[str, Any] = {"ts": 0.0, "weights": {}}
_WEIGHTS_TTL = 60.0
_MAX_FILE_BYTES = 5 * 1024 * 1024
_MAX_QUESTION_LEN = 300
_MAX_LABEL_LEN = 40


def _events_file() -> Path:
    return Path(get_settings().log_dir) / "followup_clicks.jsonl"


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size > _MAX_FILE_BYTES:
            path.replace(path.with_suffix(".jsonl.1"))
    except OSError:
        pass


def record_click(
    *,
    user_id: str = "",
    request_id: str = "",
    question: str = "",
    label: str = "",
    index: int = 0,
    total: int = 0,
) -> bool:
    clean_question = str(question or "").strip()[:_MAX_QUESTION_LEN]
    if not clean_question:
        return False
    event = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "user_id": str(user_id or "")[:64],
        "request_id": str(request_id or "")[:64],
        "question": clean_question,
        "label": str(label or "").strip()[:_MAX_LABEL_LEN],
        "index": max(0, int(index or 0)),
        "total": max(0, int(total or 0)),
    }
    path = _events_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            _rotate_if_needed(path)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return True
    except OSError as exc:
        logger.debug("followup click write failed: %s", exc)
        return False


def _iter_events(cutoff: str):
    path = _events_file()
    files = [path.with_suffix(".jsonl.1"), path]
    for candidate in files:
        if not candidate.exists():
            continue
        try:
            with candidate.open("r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(item, dict):
                        continue
                    at = str(item.get("at") or "")
                    if cutoff and at < cutoff:
                        continue
                    yield item
        except OSError:
            continue


def aggregate(days: int = 14, top_n: int = 6) -> dict[str, Any]:
    days = max(1, min(int(days or 14), 90))
    today = date.today()
    day_list = [(today - timedelta(days=offset)).isoformat() for offset in range(days)]
    cutoff = f"{day_list[-1]}T00:00:00"
    total = 0
    labels: Counter[str] = Counter()
    questions: Counter[str] = Counter()
    by_day: Counter[str] = Counter()
    for item in _iter_events(cutoff):
        total += 1
        label = str(item.get("label") or "").strip()
        question = str(item.get("question") or "").strip()
        if label:
            labels[label] += 1
        if question:
            questions[question] += 1
        day = str(item.get("at") or "")[:10]
        if day in day_list:
            by_day[day] += 1
    return {
        "days": days,
        "clicks": total,
        "top_labels": [
            {"label": label, "count": count, "share": round(count / total, 4) if total else 0.0}
            for label, count in labels.most_common(max(1, top_n))
        ],
        "top_questions": [
            {"question": question, "count": count}
            for question, count in questions.most_common(max(1, top_n))
        ],
        "daily": [{"date": day, "clicks": by_day.get(day, 0)} for day in day_list],
    }


def label_weights() -> dict[str, int]:
    """返回最近 30 天各追问标签的点击次数（60 秒缓存），用于推荐排序。"""
    now = time.time()
    with _META_LOCK:
        if now - float(_WEIGHTS_CACHE["ts"]) < _WEIGHTS_TTL:
            return dict(_WEIGHTS_CACHE["weights"])
    weights: dict[str, int] = {}
    cutoff = (date.today() - timedelta(days=30)).isoformat() + "T00:00:00"
    try:
        for item in _iter_events(cutoff):
            label = str(item.get("label") or "").strip()
            if label:
                weights[label] = weights.get(label, 0) + 1
    except Exception as exc:  # noqa: BLE001
        logger.debug("followup label weights failed: %s", exc)
        weights = {}
    with _META_LOCK:
        _WEIGHTS_CACHE["ts"] = now
        _WEIGHTS_CACHE["weights"] = weights
    return dict(weights)


def clear_cache() -> None:
    with _META_LOCK:
        _WEIGHTS_CACHE["ts"] = 0.0
        _WEIGHTS_CACHE["weights"] = {}


def aggregate_for_ops(days: int = 7, allowed_user_ids: set[str] | None = None) -> dict[str, Any]:
    """运营看板用：按时间窗口聚合点击，可选按 allowed_user_ids 过滤账号范围。

    返回 by_user（user_id -> 点击次数）与 daily（YYYY-MM-DD -> 次数），以及标签/问题排行。
    无 user_id 的历史事件归到 __local__。
    """
    days = max(1, min(int(days or 7), 90))
    today = date.today()
    day_list = [(today - timedelta(days=offset)).isoformat() for offset in range(days)]
    cutoff = f"{day_list[-1]}T00:00:00"
    allowed = (
        {str(item).strip() for item in allowed_user_ids if str(item).strip()}
        if allowed_user_ids is not None
        else None
    )
    total = 0
    labels: Counter[str] = Counter()
    questions: Counter[str] = Counter()
    by_day: Counter[str] = Counter()
    by_user: Counter[str] = Counter()
    for item in _iter_events(cutoff):
        uid = str(item.get("user_id") or "").strip() or "__local__"
        if allowed is not None and uid not in allowed:
            continue
        total += 1
        label = str(item.get("label") or "").strip()
        question = str(item.get("question") or "").strip()
        if label:
            labels[label] += 1
        if question:
            questions[question] += 1
        day = str(item.get("at") or "")[:10]
        if day in day_list:
            by_day[day] += 1
        by_user[uid] += 1
    return {
        "clicks": total,
        "by_user": dict(by_user),
        "daily": {day: by_day.get(day, 0) for day in day_list},
        "top_labels": [
            {"label": label, "count": count, "share": round(count / total, 4) if total else 0.0}
            for label, count in labels.most_common(6)
        ],
        "top_questions": [
            {"question": question, "count": count}
            for question, count in questions.most_common(6)
        ],
    }
