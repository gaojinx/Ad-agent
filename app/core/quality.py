"""回答质量看板：反馈原因分类 + 运行轨迹（logs/trace-*.jsonl）聚合。

数据源：
- MySQL suggestion_feedback：好评/点踩总数、点踩原因原文（按关键词归类）、最近点踩样例；
- logs/trace-YYYYMMDD.jsonl：每轮请求的节点耗时、总耗时、降级（模板兜底）、重试、缓存命中、回答形态。
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.config import get_settings
from app.core import db, followup_events

logger = logging.getLogger(__name__)

MAX_TRACE_RECORDS = 30000

# 点踩原因分类（按顺序匹配，第一个命中的生效）
REASON_CATEGORIES: list[tuple[str, str, tuple[str, ...]]] = [
    ("accuracy", "数字/结论不对", ("数字", "不对", "算错", "错误", "漏", "不准", "错了", "偏差", "对不上", "口径", "编", "幻觉", "乱说")),
    ("relevance", "答非所问", ("答非所问", "没回答", "没有回答", "跑题", "不是我问", "无关", "没答到", "没看懂", "理解错")),
    ("verbose", "太长/啰嗦", ("太长", "啰嗦", "太长", "冗长", "精简", "简明", "太啰嗦", "废话多")),
    ("vague", "建议空泛", ("空泛", "太泛", "笼统", "没用", "不具体", "套话", "没有可执行", "不落地", "泛泛")),
    ("format", "模板感/排版差", ("模板", "排版", "格式", "生硬", "千篇一律", "像机器", "格式乱", "难看")),
    ("slow", "响应太慢", ("太慢", "慢", "卡", "等太久", "半天", "超时")),
]

_CATEGORY_LABEL = {key: label for key, label, _ in REASON_CATEGORIES}
_CATEGORY_LABEL["other"] = "其他"
_CATEGORY_LABEL["none"] = "未填写原因"


def categorize_reason(reason: str) -> str:
    """把自由文本的点踩原因归到固定类别；空原因归 none。"""
    text = str(reason or "").strip().lower()
    if not text:
        return "none"
    for key, _, words in REASON_CATEGORIES:
        if any(word in text for word in words):
            return key
    return "other"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, int(round(pct / 100 * len(ordered) + 0.4999)))
    index = min(len(ordered) - 1, max(0, rank - 1))
    return round(ordered[index], 1)


def _trace_files(days: int) -> list[Path]:
    settings = get_settings()
    log_dir = Path(settings.log_dir)
    if not log_dir.exists():
        return []
    today = datetime.now()
    files: list[Path] = []
    for offset in range(max(1, days)):
        day = today - timedelta(days=offset)
        candidate = log_dir / f"trace-{day:%Y%m%d}.jsonl"
        if candidate.exists():
            files.append(candidate)
    return files


def _iter_records(days: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in _trace_files(days):
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if isinstance(item, dict):
                        records.append(item)
                        if len(records) >= MAX_TRACE_RECORDS:
                            return records
        except OSError:
            continue
    return records


def _gen_report_entry(record: dict[str, Any]) -> dict[str, Any]:
    trace = record.get("trace")
    if not isinstance(trace, list):
        return {}
    for entry in reversed(trace):
        if isinstance(entry, dict) and entry.get("node") == "gen_report":
            return entry
    return {}


def _record_flags(record: dict[str, Any]) -> dict[str, bool]:
    gen = _gen_report_entry(record)
    source = str(gen.get("source") or "")
    note = str(gen.get("note") or gen.get("summary") or "")
    eval_fast = source == "template" and ("评估快速模式" in note or "跳过 LLM" in note)
    fallback = bool(record.get("fallback_used")) or (source == "template" and not eval_fast)
    cache_hit = bool(record.get("cache_hit")) or source == "cache" or any(
        isinstance(e, dict) and e.get("source") == "cache" for e in (record.get("trace") or [])
    )
    return {"fallback": fallback, "cache_hit": cache_hit, "eval_fast": eval_fast}


def _trace_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    turns = len(records)
    latencies: list[float] = []
    fallback = retry = cache_hits = eval_fast = 0
    shapes: Counter[str] = Counter()
    intents: Counter[str] = Counter()
    node_times: dict[str, list[float]] = defaultdict(list)
    vision_count = vision_fail = vision_reused = vision_triggered = 0
    vision_ms: list[float] = []
    vision_tokens: list[int] = []
    for record in records:
        try:
            latency = float(record.get("latency_ms") or 0)
        except (TypeError, ValueError):
            latency = 0.0
        if latency > 0:
            latencies.append(latency)
        flags = _record_flags(record)
        fallback += int(flags["fallback"])
        cache_hits += int(flags["cache_hit"])
        eval_fast += int(flags["eval_fast"])
        try:
            retry += int(int(record.get("retry_count") or 0) > 0)
        except (TypeError, ValueError):
            pass
        shape = str(record.get("answer_shape") or "").strip()
        if shape:
            shapes[shape] += 1
        intent = str(record.get("intent") or "").strip()
        if intent:
            intents[intent] += 1
        for entry in record.get("trace") or []:
            if not isinstance(entry, dict):
                continue
            node = str(entry.get("node") or "").strip()
            elapsed = entry.get("elapsed_ms")
            if not node or elapsed is None:
                continue
            try:
                value = float(elapsed)
            except (TypeError, ValueError):
                continue
            if value >= 0:
                node_times[node].append(value)
            if node == "vision_recheck":
                vision_count += 1
                vision_ms.append(value)
                if str(entry.get("status") or "") != "success":
                    vision_fail += 1
                try:
                    vision_reused += int(entry.get("reused") or 0)
                    vision_triggered += int(entry.get("triggered") or 0)
                except (TypeError, ValueError):
                    pass
                tokens = entry.get("tokens")
                if isinstance(tokens, dict):
                    try:
                        total = int(tokens.get("total_tokens") or 0)
                        if total <= 0:
                            total = int(tokens.get("prompt_tokens") or 0) + int(
                                tokens.get("completion_tokens") or 0
                            )
                        vision_tokens.append(max(0, total))
                    except (TypeError, ValueError):
                        pass
    rate = lambda n: round(n / turns, 4) if turns else 0.0  # noqa: E731
    nodes = []
    for node, values in node_times.items():
        nodes.append(
            {
                "node": node,
                "count": len(values),
                "avg_ms": round(sum(values) / len(values), 1) if values else 0.0,
                "p95_ms": _percentile(values, 95),
            }
        )
    nodes.sort(key=lambda item: item["avg_ms"], reverse=True)
    return {
        "turns": turns,
        "avg_ms": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
        "p50_ms": _percentile(latencies, 50),
        "p95_ms": _percentile(latencies, 95),
        "fallback_count": fallback,
        "fallback_rate": rate(fallback),
        "retry_count": retry,
        "retry_rate": rate(retry),
        "cache_hits": cache_hits,
        "cache_hit_rate": rate(cache_hits),
        "eval_fast_count": eval_fast,
        "shapes": dict(shapes.most_common()),
        "intents": dict(intents.most_common()),
        "nodes": nodes[:14],
        "vision_recheck": {
            "count": vision_count,
            "updated": max(0, vision_count - vision_fail),
            "triggered": vision_triggered,
            "reused": vision_reused,
            "failure_count": vision_fail,
            "failure_rate": round(vision_fail / vision_count, 4) if vision_count else 0.0,
            "avg_ms": round(sum(vision_ms) / len(vision_ms), 1) if vision_ms else 0.0,
            "avg_tokens": round(sum(vision_tokens) / len(vision_tokens), 1)
            if vision_tokens
            else 0.0,
        },
    }


def _feedback_metrics(days: int) -> dict[str, Any]:
    from app.core import feedback as feedback_store

    out: dict[str, Any] = {
        "enabled": False,
        "good": 0,
        "bad": 0,
        "total": 0,
        "good_rate": None,
        "bad_rate": None,
        "reasons": [],
        "recent_bad": [],
    }
    if not feedback_store._ensure_table():
        return out
    since = (datetime.now() - timedelta(days=max(1, days))).strftime("%Y-%m-%d %H:%M:%S")
    good = bad = 0
    rows: list[Any] = []
    try:
        with db.get_read_engine().connect() as conn:
            counts = (
                conn.execute(
                    text(
                        "SELECT SUM(rating = 'good') AS good, SUM(rating = 'bad') AS bad "
                        "FROM suggestion_feedback WHERE created_at >= :since"
                    ),
                    {"since": since},
                )
                .mappings()
                .first()
            )
            good = int((counts or {}).get("good") or 0)
            bad = int((counts or {}).get("bad") or 0)
            rows = (
                conn.execute(
                    text(
                        "SELECT reason FROM suggestion_feedback "
                        "WHERE rating = 'bad' AND created_at >= :since ORDER BY id DESC LIMIT 2000"
                    ),
                    {"since": since},
                )
                .scalars()
                .all()
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("quality feedback metrics failed: %s", exc)
        return out
    bucket: Counter[str] = Counter()
    for reason in rows:
        bucket[categorize_reason(str(reason or ""))] += 1
    total_bad = sum(bucket.values()) or 1
    reasons = [
        {
            "key": key,
            "label": _CATEGORY_LABEL[key],
            "count": bucket.get(key, 0),
            "ratio": round(bucket.get(key, 0) / total_bad, 4) if bucket else None,
        }
        for key in [*[k for k, _, _ in REASON_CATEGORIES], "other", "none"]
    ]
    recent_bad: list[dict[str, Any]] = []
    try:
        recent = feedback_store.list_records(rating="bad", limit=5)
        for item in recent.get("items", []):
            recent_bad.append(
                {
                    "id": item["id"],
                    "request_id": item["request_id"],
                    "question": item["question"],
                    "answer": item["answer"],
                    "reason": item["reason"],
                    "reason_category": categorize_reason(item["reason"]),
                    "reason_label": _CATEGORY_LABEL[categorize_reason(item["reason"])],
                    "owner_name": item["owner_name"],
                    "created_at": item["created_at"],
                }
            )
    except Exception:  # noqa: BLE001
        recent_bad = []
    total = good + bad
    return {
        "enabled": True,
        "good": good,
        "bad": bad,
        "total": total,
        "good_rate": round(good / total, 4) if total else None,
        "bad_rate": round(bad / total, 4) if total else None,
        "reasons": reasons,
        "recent_bad": recent_bad,
    }


def quality_report(days: int = 7) -> dict[str, Any]:
    """回答质量看板聚合数据。days 取 1~31，默认最近 7 天。"""
    days = max(1, min(int(days or 7), 31))
    records = _iter_records(days)
    trace = _trace_metrics(records)
    trace["enabled"] = bool(records) or bool(_trace_files(1))
    feedback = _feedback_metrics(days)
    try:
        from app.core import answer_cache

        cache = answer_cache.stats()
    except Exception:  # noqa: BLE001
        cache = {"entries": 0, "max": 0}
    followups = followup_events.aggregate(days)
    turns = int(trace.get("turns") or 0)
    followups["per_turn_rate"] = round(followups.get("clicks", 0) / turns, 4) if turns else None
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "days": days,
        "feedback": feedback,
        "trace": trace,
        "cache": cache,
        "followups": followups,
        "labels": {
            "shapes": {
                "lookup": "直接取值",
                "overview": "总览",
                "compare": "对比",
                "diagnosis": "异常诊断",
                "trend": "趋势",
                "entity": "对象明细",
            },
            "nodes": {
                "understand": "理解问题",
                "vision_recheck": "重新识别画面",
                "route": "路由",
                "recall": "记忆召回",
                "gen_sql": "生成 SQL",
                "validate_sql": "校验 SQL",
                "execute_sql": "执行查询",
                "detect_anomaly": "异常检测",
                "period_change": "环比变化",
                "baseline": "基线对照",
                "answer_shape": "回答形态",
                "gen_report": "生成报告",
                "trace_log": "记录轨迹",
            },
        },
    }


_SLOW_ADVICE = {
    "gen_report": "报告生成耗时偏高：可开启报告结果缓存，或在设置里换更快的回答模型；同一口径的数据追问会直接命中缓存。",
    "gen_sql": "SQL 生成耗时偏高：问题里写清时间范围、指标和对象能减少模型反复思考，也可切换更快的模型。",
    "validate_sql": "SQL 校验/重试耗时偏高：可能是模型生成 SQL 后校验失败重试，可检查口径提示词或切换模型。",
    "execute_sql": "查询执行耗时偏高：检查 ad_stat 的日期/平台/对象索引，或缩小查询的时间范围与维度。",
    "recall": "上下文与知识检索耗时偏高：可减少注入的知识库文档数量，或精简长期偏好条目。",
    "memory": "长期记忆检索耗时偏高：可清理过期的记忆与偏好条目。",
    "knowledge": "知识库检索耗时偏高：可减少知识库文档数量或缩短单篇长度。",
}


def _slow_hint(latency_ms: float, trace: list[dict[str, Any]]) -> str:
    """给单轮耗时超过阈值的请求生成一句慢点提示（耗时占比最高的节点 + 对应优化建议）。"""
    timed = [entry for entry in trace if float(entry.get("elapsed_ms") or 0) > 0]
    top = max(timed, key=lambda entry: float(entry.get("elapsed_ms") or 0), default=None)
    top_ms = float(top.get("elapsed_ms") or 0) if top else 0.0
    if latency_ms < 8000 and top_ms < 5000:
        return ""
    node = str(top.get("node") or "") if top else ""
    share = round(top_ms / latency_ms * 100) if latency_ms > 0 else 0
    label = {
        "understand": "理解问题", "route": "路由", "recall": "记忆召回", "gen_sql": "生成 SQL",
        "validate_sql": "校验 SQL", "execute_sql": "执行查询", "detect_anomaly": "异常检测",
        "period_change": "环比变化", "baseline": "基线对照", "answer_shape": "回答形态",
        "gen_report": "生成报告", "trace_log": "记录轨迹",
    }.get(node, node or "模型调用")
    advice = _SLOW_ADVICE.get(node, "该节点耗时偏高：多为模型等待或偶发限流，可换更快的模型或稍后重试。")
    return (
        f"本轮总耗时 {round(latency_ms / 1000, 1)} 秒，主要耗时在「{label}」"
        f"{round(top_ms / 1000, 1)} 秒（占 {share}%）。建议：{advice}"
    )


def trace_detail(request_id: str) -> dict[str, Any]:
    """按追踪码查某一轮的节点耗时明细（最近 3 天轨迹日志）。"""
    key = str(request_id or "").strip()[:64]
    if not key:
        return {"found": False, "request_id": "", "trace": []}
    files = _trace_files(3)
    # 轨迹日志按天追加，倒序找最新的匹配项
    for path in files:
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                lines = handle.readlines()[-6000:]
        except OSError:
            continue
        for line in reversed(lines):
            if key not in line:
                continue
            try:
                record = json.loads(line)
            except (TypeError, ValueError):
                continue
            if not isinstance(record, dict) or str(record.get("request_id") or "") != key:
                continue
            flags = _record_flags(record)
            trace: list[dict[str, Any]] = []
            for entry in record.get("trace") or []:
                if not isinstance(entry, dict):
                    continue
                trace.append(
                    {
                        "node": str(entry.get("node") or ""),
                        "elapsed_ms": round(float(entry.get("elapsed_ms") or 0), 1),
                        "status": str(entry.get("status") or ""),
                        "summary": str(entry.get("summary") or ""),
                        "note": str(entry.get("note") or ""),
                        "source": str(entry.get("source") or ""),
                        "shape": str(entry.get("shape") or ""),
                        "model_name": str(entry.get("model_name") or ""),
                        "tokens": entry.get("tokens") if isinstance(entry.get("tokens"), dict) else {},
                    }
                )
            report = str(record.get("report") or "")
            latency_value = round(float(record.get("latency_ms") or 0), 1)
            slow_node = max(trace, key=lambda entry: entry["elapsed_ms"], default={})
            return {
                "found": True,
                "request_id": key,
                "question": str(record.get("question") or ""),
                "intent": str(record.get("intent") or ""),
                "answer_shape": str(record.get("answer_shape") or ""),
                "model": str(record.get("model") or ""),
                "latency_ms": latency_value,
                "slow_hint": _slow_hint(latency_value, trace),
                "slow_node": str(slow_node.get("node") or ""),
                "slow_node_ms": round(float(slow_node.get("elapsed_ms") or 0), 1),
                "row_count": int(record.get("row_count") or 0),
                "anomaly_count": int(record.get("anomaly_count") or 0),
                "retry_count": int(record.get("retry_count") or 0),
                "sql": str(record.get("sql") or ""),
                "usage": record.get("usage") if isinstance(record.get("usage"), dict) else {},
                "fallback": flags["fallback"],
                "cache_hit": flags["cache_hit"],
                "eval_fast": flags["eval_fast"],
                "report_preview": report[:600],
                "trace": trace,
            }
    return {"found": False, "request_id": key, "trace": []}
