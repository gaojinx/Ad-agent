"""业务指标主动巡检：按管理员配置的规则每天扫描 ad_stat，超标即写站内通知并外发 webhook。

与 data_alerts（数据质量：新鲜度 / 空表 / 行数突变）互补，本模块关注业务指标本身：
线索成本连续 2 天 > 120、ROI 连续 3 天 < 1.2 等。

规则存 MySQL 表 ``metric_alert_rule``（数据库不可用时退化为进程内存），
巡检结果与去重键存 ``config/metric_alert_state.json``（跨重启保持、可手工查看）。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import threading
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.config import get_settings
from app.core import anomalies, db
from app.core.meta_store import load_metrics_config

logger = logging.getLogger("ad_agent.metric_alerts")

_TABLE = "metric_alert_rule"
_STATE_FILE = Path(__file__).resolve().parents[2] / "config" / "metric_alert_state.json"
_STATE_LOCK = threading.Lock()
_MEMORY_LOCK = threading.Lock()
_ensured = False
_ensure_lock = threading.Lock()
_memory_rules: list[dict[str, Any]] | None = None

_MAX_HISTORY = 10
_ALERT_KEEP_LIMIT = 500
_MAX_CONSECUTIVE_DAYS = 14
_MAX_NAME_LEN = 80
_MAX_SCOPE_LEN = 128

METRICS: dict[str, dict[str, str]] = {
    "cpl": {"label": "线索成本", "unit": "元"},
    "roi": {"label": "投产比", "unit": ""},
    "ctr": {"label": "点击率", "unit": "%"},
    "cvr": {"label": "转化率", "unit": "%"},
    "cpm": {"label": "千次曝光成本", "unit": "元"},
    "cost": {"label": "消耗", "unit": "元"},
    "leads": {"label": "线索数", "unit": "条"},
    "conversion": {"label": "转化数", "unit": "个"},
    "revenue": {"label": "成交金额", "unit": "元"},
}
OPS: dict[str, str] = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤"}
SCOPES: dict[str, str] = {"all": "全部", "channel": "渠道", "plan": "计划"}
CHANNEL_LABELS: dict[str, str] = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
}
_DIRECT_METRICS = {"cost", "leads", "conversion", "revenue"}


class MetricAlertError(ValueError):
    """规则校验失败（可直接作为 400 响应）。"""


def _rw_engine():
    return db.get_rw_engine()


def _ro_engine():
    return db.get_read_engine()


def reset_memory_for_tests() -> None:
    """测试隔离：清空内存降级规则与建表标记。"""
    global _ensured, _memory_rules
    with _MEMORY_LOCK:
        _memory_rules = None
    with _ensure_lock:
        _ensured = False


def reset_state_for_tests() -> None:
    try:
        _STATE_FILE.unlink()
    except OSError:
        pass
    try:
        _defaults_seed_flag_path().unlink()
    except OSError:
        pass


def _defaults_seed_flag_path() -> Path:
    return _STATE_FILE.parent / "metric_alert_defaults_seeded.flag"


def _mark_defaults_seeded() -> None:
    """记录默认规则已初始化过：用户把规则全部删光后不再自动补回默认规则。"""
    try:
        flag = _defaults_seed_flag_path()
        if not flag.exists():
            flag.parent.mkdir(parents=True, exist_ok=True)
            flag.write_text("1", encoding="utf-8")
    except OSError as exc:  # pragma: no cover
        logger.warning("写巡检默认规则标记失败：%s", exc)


# ------------------------------------------------------------------ 规则存储


def ensure_schema() -> bool:
    """懒建规则表；失败时本进程走内存降级。"""
    global _ensured
    if _ensured:
        return True
    with _ensure_lock:
        if _ensured:
            return True
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                        "id VARCHAR(32) PRIMARY KEY, "
                        "name VARCHAR(80) NOT NULL, "
                        "metric VARCHAR(16) NOT NULL, "
                        "op VARCHAR(8) NOT NULL, "
                        "threshold DOUBLE NOT NULL, "
                        "scope_type VARCHAR(16) NOT NULL DEFAULT 'all', "
                        "scope_value VARCHAR(128) NOT NULL DEFAULT '', "
                        "consecutive_days INT NOT NULL DEFAULT 1, "
                        "enabled TINYINT NOT NULL DEFAULT 1, "
                        "created_at DATETIME NOT NULL, "
                        "updated_at DATETIME NOT NULL)"
                    )
                )
            _ensured = True
        except Exception as exc:  # noqa: BLE001 - DB 不可用走内存
            logger.warning("指标巡检规则表初始化失败，降级为进程内存：%s", exc)
        return _ensured


def _row_to_rule(row: Any) -> dict[str, Any]:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    return {
        "id": str(mapping.get("id") or ""),
        "name": str(mapping.get("name") or ""),
        "metric": str(mapping.get("metric") or ""),
        "op": str(mapping.get("op") or "gt"),
        "threshold": float(mapping.get("threshold") or 0),
        "scope_type": str(mapping.get("scope_type") or "all"),
        "scope_value": str(mapping.get("scope_value") or ""),
        "consecutive_days": int(mapping.get("consecutive_days") or 1),
        "enabled": bool(mapping.get("enabled")),
        "created_at": str(mapping.get("created_at") or ""),
        "updated_at": str(mapping.get("updated_at") or ""),
    }


def _now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def _auto_name(metric: str, op: str, threshold: float, scope_type: str, scope_value: str) -> str:
    label = METRICS[metric]["label"]
    suffix = "偏高" if op in ("gt", "gte") else "偏低"
    base = f"{label}{suffix}（{OPS[op]} {threshold:g}）"
    if scope_type != "all" and scope_value:
        base = f"{scope_value} · {base}"
    return base[: _MAX_NAME_LEN]


def _default_rules() -> list[dict[str, Any]]:
    """首次初始化时用 config/metrics.yaml 的阈值生成默认规则（可停用/修改/删除）。"""
    try:
        metrics = load_metrics_config()
    except Exception:  # noqa: BLE001
        return []
    now = _now().isoformat(sep=" ")
    rules: list[dict[str, Any]] = []
    for metric_key, metric in (metrics or {}).items():
        if metric_key not in METRICS:
            continue
        threshold = anomalies.to_float(metric.get("threshold"))
        op = str(metric.get("threshold_op") or "gt")
        if threshold is None or op not in OPS:
            continue
        rules.append(
            {
                "id": f"mr_{uuid.uuid4().hex[:10]}",
                "name": _auto_name(metric_key, op, threshold, "all", ""),
                "metric": metric_key,
                "op": op,
                "threshold": float(threshold),
                "scope_type": "all",
                "scope_value": "",
                "consecutive_days": 1,
                "enabled": True,
                "created_at": now,
                "updated_at": now,
            }
        )
    return rules


def _sort_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {"cpl": 0, "cvr": 1, "ctr": 2, "cpm": 3, "roi": 4}
    return sorted(
        rules,
        key=lambda item: (
            not item["enabled"],
            order.get(item["metric"], 9),
            item["created_at"],
            item["id"],
        ),
    )


def list_rules() -> list[dict[str, Any]]:
    """返回全部规则（首次为空时写入默认规则）。"""
    global _memory_rules
    if not ensure_schema():
        with _MEMORY_LOCK:
            if _memory_rules is None:
                _memory_rules = _default_rules()
            return _sort_rules([dict(rule) for rule in _memory_rules])
    try:
        with _ro_engine().connect() as conn:
            rows = conn.execute(
                text(
                    f"SELECT id, name, metric, op, threshold, scope_type, scope_value, "
                    f"consecutive_days, enabled, created_at, updated_at FROM {_TABLE}"
                )
            ).fetchall()
        rules = [_row_to_rule(row) for row in rows]
        if not rules:
            # 默认规则只在首次初始化时写入一次；管理员把规则删光后不再自动复活
            if _defaults_seed_flag_path().exists():
                return []
            defaults = _default_rules()
            if not defaults:
                return []
            with _rw_engine().begin() as conn:
                for rule in defaults:
                    conn.execute(
                        text(
                            f"INSERT INTO {_TABLE} (id, name, metric, op, threshold, scope_type, "
                            "scope_value, consecutive_days, enabled, created_at, updated_at) "
                            "VALUES (:id, :name, :metric, :op, :threshold, :scope_type, "
                            ":scope_value, :consecutive_days, :enabled, :created_at, :updated_at)"
                        ),
                        _rule_params(rule),
                    )
            _mark_defaults_seeded()
            rules = defaults
        else:
            _mark_defaults_seeded()
        return _sort_rules(rules)
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取指标巡检规则失败，回退内存：%s", exc)
        with _MEMORY_LOCK:
            if _memory_rules is None:
                _memory_rules = _default_rules()
            return _sort_rules([dict(rule) for rule in _memory_rules])


def _rule_params(rule: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": rule["id"],
        "name": rule["name"],
        "metric": rule["metric"],
        "op": rule["op"],
        "threshold": float(rule["threshold"]),
        "scope_type": rule["scope_type"],
        "scope_value": rule["scope_value"],
        "consecutive_days": int(rule["consecutive_days"]),
        "enabled": 1 if rule["enabled"] else 0,
        "created_at": rule["created_at"],
        "updated_at": rule["updated_at"],
    }


def _clean_payload(payload: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base or {})
    merged.update({key: value for key, value in (payload or {}).items() if value is not None})

    metric = str(merged.get("metric") or "").strip().lower()
    if metric not in METRICS:
        raise MetricAlertError(f"不支持的指标：{metric or '（空）'}")
    op = str(merged.get("op") or "gt").strip().lower()
    if op not in OPS:
        raise MetricAlertError(f"不支持的比较方式：{op}")
    threshold = anomalies.to_float(merged.get("threshold"))
    if threshold is None or not math.isfinite(threshold) or threshold <= 0:
        raise MetricAlertError("阈值必须是大于 0 的数字")
    days_raw = merged.get("consecutive_days", 1)
    try:
        consecutive_days = int(days_raw)
    except (TypeError, ValueError) as exc:
        raise MetricAlertError("连续天数必须是整数") from exc
    if not (1 <= consecutive_days <= _MAX_CONSECUTIVE_DAYS):
        raise MetricAlertError(f"连续天数需在 1 到 {_MAX_CONSECUTIVE_DAYS} 之间")
    scope_type = str(merged.get("scope_type") or "all").strip().lower()
    if scope_type not in SCOPES:
        raise MetricAlertError(f"不支持的对象范围：{scope_type}")
    scope_value = str(merged.get("scope_value") or "").strip()
    if scope_type == "all":
        scope_value = ""
    elif not scope_value:
        label = "渠道" if scope_type == "channel" else "计划名称"
        raise MetricAlertError(f"请填写要监控的{label}")
    elif len(scope_value) > _MAX_SCOPE_LEN:
        raise MetricAlertError(f"监控对象名称过长（最多 {_MAX_SCOPE_LEN} 个字符）")
    if scope_type == "channel":
        # 渠道码统一小写，展示时再映射中文
        scope_value = scope_value.lower()
    name = str(merged.get("name") or "").strip()
    if not name:
        name = _auto_name(metric, op, threshold, scope_type, scope_value)
    if len(name) > _MAX_NAME_LEN:
        raise MetricAlertError(f"规则名称最多 {_MAX_NAME_LEN} 个字符")
    enabled = merged.get("enabled", True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() not in {"0", "false", "off", "no"}
    return {
        "name": name,
        "metric": metric,
        "op": op,
        "threshold": float(threshold),
        "scope_type": scope_type,
        "scope_value": scope_value,
        "consecutive_days": consecutive_days,
        "enabled": bool(enabled),
    }


def create_rule(payload: dict[str, Any]) -> dict[str, Any]:
    global _memory_rules
    cleaned = _clean_payload(payload)
    now = _now().isoformat(sep=" ")
    rule = {"id": f"mr_{uuid.uuid4().hex[:10]}", **cleaned, "created_at": now, "updated_at": now}
    if not ensure_schema():
        with _MEMORY_LOCK:
            if _memory_rules is None:
                _memory_rules = _default_rules()
            _memory_rules.append(dict(rule))
        return rule
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (id, name, metric, op, threshold, scope_type, "
                    "scope_value, consecutive_days, enabled, created_at, updated_at) "
                    "VALUES (:id, :name, :metric, :op, :threshold, :scope_type, "
                    ":scope_value, :consecutive_days, :enabled, :created_at, :updated_at)"
                ),
                _rule_params(rule),
            )
    except Exception as exc:  # noqa: BLE001
        raise MetricAlertError(f"保存规则失败：{exc}") from exc
    return rule


def update_rule(rule_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    global _memory_rules
    if not ensure_schema():
        with _MEMORY_LOCK:
            if _memory_rules is None:
                _memory_rules = _default_rules()
            for rule in _memory_rules:
                if rule["id"] == rule_id:
                    cleaned = _clean_payload(payload, base=rule)
                    rule.update(cleaned)
                    rule["updated_at"] = _now().isoformat(sep=" ")
                    return dict(rule)
        raise MetricAlertError("规则不存在或已被删除")
    with _ro_engine().connect() as conn:
        row = conn.execute(
            text(
                f"SELECT id, name, metric, op, threshold, scope_type, scope_value, "
                f"consecutive_days, enabled, created_at, updated_at FROM {_TABLE} WHERE id = :id"
            ),
            {"id": rule_id},
        ).fetchone()
    if row is None:
        raise MetricAlertError("规则不存在或已被删除")
    existing = _row_to_rule(row)
    cleaned = _clean_payload(payload, base=existing)
    updated = {**existing, **cleaned, "updated_at": _now().isoformat(sep=" ")}
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"UPDATE {_TABLE} SET name = :name, metric = :metric, op = :op, "
                    "threshold = :threshold, scope_type = :scope_type, scope_value = :scope_value, "
                    "consecutive_days = :consecutive_days, enabled = :enabled, "
                    "updated_at = :updated_at WHERE id = :id"
                ),
                _rule_params(updated),
            )
    except Exception as exc:  # noqa: BLE001
        raise MetricAlertError(f"更新规则失败：{exc}") from exc
    return updated


def delete_rule(rule_id: str) -> bool:
    global _memory_rules
    if not ensure_schema():
        with _MEMORY_LOCK:
            if _memory_rules is None:
                _memory_rules = _default_rules()
            before = len(_memory_rules)
            _memory_rules = [rule for rule in _memory_rules if rule["id"] != rule_id]
            return len(_memory_rules) < before
    with _rw_engine().begin() as conn:
        result = conn.execute(text(f"DELETE FROM {_TABLE} WHERE id = :id"), {"id": rule_id})
    return bool(getattr(result, "rowcount", 0))


# ------------------------------------------------------------------ 规则描述与判定


def _fmt(metric: str, value: float | None, metrics_cfg: dict[str, Any] | None = None) -> str:
    return anomalies.format_metric_value(metric, value, metrics_cfg)


def describe_rule(rule: dict[str, Any]) -> str:
    """一行文字描述规则，用于列表与通知正文。"""
    metric = rule["metric"]
    label = METRICS.get(metric, {}).get("label", metric)
    scope_type = rule.get("scope_type", "all")
    scope_value = rule.get("scope_value", "")
    if scope_type == "channel":
        scope_text = f"渠道：{CHANNEL_LABELS.get(scope_value, scope_value)}"
    elif scope_type == "plan":
        scope_text = f"计划：{scope_value}"
    else:
        scope_text = "全部"
    days = int(rule.get("consecutive_days") or 1)
    threshold_text = _fmt(metric, float(rule["threshold"]), None)
    return (
        f"{label} {OPS.get(rule['op'], rule['op'])} {threshold_text}"
        f"，连续 {days} 天（范围：{scope_text}）"
    )


def _metric_value(metric_key: str, row: dict[str, Any]) -> float | None:
    if metric_key in _DIRECT_METRICS:
        return anomalies.to_float(row.get(metric_key))
    return anomalies._metric_value(metric_key, row)


def _breach(value: float, op: str, threshold: float) -> bool:
    if op == "gt":
        return value > threshold
    if op == "gte":
        return value >= threshold
    if op == "lt":
        return value < threshold
    return value <= threshold


def _sample_ok(metric_key: str, row: dict[str, Any], metrics_cfg: dict[str, Any]) -> bool:
    cfg = metrics_cfg.get(metric_key) or {}
    field = cfg.get("min_sample_field")
    minimum = anomalies.to_float(cfg.get("min_sample"))
    if not field or not minimum or minimum <= 0:
        return True
    value = anomalies.to_float(row.get(field))
    return value is not None and value >= minimum


def _object_name(scope_type: str, scope_value: str, row: dict[str, Any]) -> str:
    if scope_type == "channel":
        return CHANNEL_LABELS.get(scope_value, scope_value)
    if scope_type == "plan":
        return scope_value
    return "全部投放"


def _sum_row(bucket: dict[str, Any], row: dict[str, Any]) -> None:
    for key in ("cost", "impression", "click", "conversion", "leads", "revenue"):
        value = anomalies.to_float(row.get(key))
        if value is not None:
            bucket[key] = (bucket.get(key) or 0.0) + value


def _fetch_daily(start: dt.date, end: dt.date) -> list[dict[str, Any]]:
    sql = (
        "SELECT DATE_FORMAT(s.stat_date, '%Y-%m-%d') AS stat_date, "
        "COALESCE(p.channel, '') AS channel, COALESCE(p.plan_name, '未归属计划') AS plan_name, "
        "SUM(s.cost) AS cost, SUM(s.impression) AS impression, SUM(s.click) AS click, "
        "SUM(s.conversion) AS conversion, SUM(s.leads) AS leads, SUM(s.revenue) AS revenue "
        "FROM ad_stat s LEFT JOIN ad_plan p ON p.plan_id = s.plan_id "
        "WHERE s.stat_date BETWEEN :start AND :end "
        "GROUP BY s.stat_date, p.channel, p.plan_name"
    )
    _columns, rows = db.execute_select(
        sql,
        max_rows=20000,
        params={"start": start.isoformat(), "end": end.isoformat()},
    )
    return [dict(row) for row in rows]


def _latest_data_date() -> dt.date | None:
    _columns, rows = db.execute_select(
        "SELECT MAX(stat_date) AS anchor FROM ad_stat", max_rows=1
    )
    if not rows:
        return None
    anchor = rows[0].get("anchor")
    if not anchor:
        return None
    if isinstance(anchor, dt.datetime):
        return anchor.date()
    if isinstance(anchor, dt.date):
        return anchor
    try:
        return dt.date.fromisoformat(str(anchor)[:10])
    except ValueError:
        return None


def evaluate(
    date_end: dt.date | None = None,
    *,
    rules: list[dict[str, Any]] | None = None,
    metrics_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按规则评估到 date_end（默认取 ad_stat 最新数据日），返回超标清单。"""
    active = [rule for rule in (rules if rules is not None else list_rules()) if rule.get("enabled")]
    if metrics_cfg is None:
        try:
            metrics_cfg = load_metrics_config()
        except Exception:  # noqa: BLE001
            metrics_cfg = {}
    if date_end is None:
        date_end = _latest_data_date()
    result: dict[str, Any] = {
        "data_date": date_end.isoformat() if date_end else "",
        "breaches": [],
        "rule_count": len(active),
        "error": "",
    }
    if not active:
        return result
    if date_end is None:
        result["error"] = "暂无投放数据，无法巡检"
        return result

    max_days = max(int(rule.get("consecutive_days") or 1) for rule in active)
    start = date_end - dt.timedelta(days=max_days - 1)
    try:
        rows = _fetch_daily(start, date_end)
    except Exception as exc:  # noqa: BLE001
        logger.warning("指标巡检取数失败：%s", exc)
        result["error"] = f"取数失败：{exc}"
        return result

    # 逐规则聚合对象 × 日期（all 全部合并；channel 按渠道；plan 按计划名）
    breaches: list[dict[str, Any]] = []
    for rule in active:
        metric = rule["metric"]
        op = rule["op"]
        threshold = float(rule["threshold"])
        scope_type = rule.get("scope_type") or "all"
        scope_value = str(rule.get("scope_value") or "")
        consecutive = int(rule.get("consecutive_days") or 1)

        objects: dict[str, dict[str, dict[str, Any]]] = {}
        for row in rows:
            channel = str(row.get("channel") or "")
            plan_name = str(row.get("plan_name") or "")
            if scope_type == "channel" and channel.lower() != scope_value.lower():
                continue
            if scope_type == "plan" and plan_name != scope_value:
                continue
            day = str(row.get("stat_date") or "")[:10]
            if not day:
                continue
            bucket = objects.setdefault(day, {})
            _sum_row(bucket.setdefault("__total__", {}), row)

        name = _object_name(scope_type, scope_value, {})
        day_values: dict[str, float | None] = {}
        for day in sorted(objects):
            total = objects[day]["__total__"]
            if not _sample_ok(metric, total, metrics_cfg):
                day_values[day] = None
                continue
            day_values[day] = _metric_value(metric, total)

        # 从 date_end 起向前数连续超标天数（缺数据/样本不足即中断）
        streak = 0
        cursor = date_end
        while cursor >= start:
            value = day_values.get(cursor.isoformat())
            if value is None or not _breach(value, op, threshold):
                break
            streak += 1
            cursor -= dt.timedelta(days=1)
        if streak < consecutive:
            continue
        latest_value = day_values.get(date_end.isoformat())
        label = METRICS.get(metric, {}).get("label", metric)
        threshold_text = _fmt(metric, threshold, metrics_cfg)
        value_text = _fmt(metric, latest_value, metrics_cfg)
        trend = "高于" if op in ("gt", "gte") else "低于"
        message = (
            f"{name}的{label}为 {value_text}，已连续 {streak} 天{trend}阈值 {threshold_text}"
            f"（{rule['name']}）"
        )
        breaches.append(
            {
                "rule_id": rule["id"],
                "rule_name": rule["name"],
                "metric": metric,
                "metric_label": label,
                "op": op,
                "threshold": threshold,
                "threshold_text": threshold_text,
                "scope_type": scope_type,
                "scope_value": scope_value,
                "object_name": name,
                "data_date": date_end.isoformat(),
                "streak": streak,
                "value": round(latest_value, 4) if latest_value is not None else None,
                "value_text": value_text,
                "message": message,
            }
        )
    result["breaches"] = breaches
    return result


# ------------------------------------------------------------------ 状态 / 通知 / 巡检


def _load_state() -> dict[str, Any]:
    try:
        raw = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
    except OSError as exc:  # pragma: no cover
        logger.warning("写指标巡检状态失败：%s", exc)


def _admin_owners() -> list[str]:
    """告警接收人：启用中的管理员/超级管理员；未启用鉴权时落到本地账号。"""
    try:
        settings = get_settings()
        if not settings.auth_enabled:
            return ["local"]
        from app.core import auth

        users = auth.list_users()
        owners = [
            user.id
            for user in users
            if user.role in auth.ADMIN_ROLES and getattr(user, "status", "active") == "active"
        ]
        return owners or ["local"]
    except Exception:  # pragma: no cover - 鉴权表不可用时仍写本地通知
        return ["local"]


def run_check(
    today: dt.date | None = None,
    *,
    notify: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """执行一次指标巡检；notify=True 时把新超标写入管理员站内通知并外发 webhook。"""
    today = today or dt.date.today()
    day_text = today.isoformat()
    with _STATE_LOCK:
        state = _load_state()
        if not force and state.get("last_check_date") == day_text:
            last = state.get("last_result")
            if isinstance(last, dict):
                return {**last, "skipped": True}
            return {"checked_at": "", "today": day_text, "data_date": "", "breaches": [], "notified": 0, "skipped": True}

        evaluation = evaluate()
        checked_at = dt.datetime.now().isoformat(timespec="seconds")
        data_date = evaluation.get("data_date") or day_text
        breaches: list[dict[str, Any]] = evaluation.get("breaches") or []
        error = evaluation.get("error") or ""

        alerted = state.get("alerted") if isinstance(state.get("alerted"), dict) else {}
        cutoff = (today - dt.timedelta(days=14)).isoformat()
        alerted = {key: value for key, value in alerted.items() if str(key).split(":")[0] >= cutoff}

        new_breaches: list[dict[str, Any]] = []
        for breach in breaches:
            dedupe_key = f"{data_date}:{breach['rule_id']}:{breach['scope_type']}:{breach['object_name']}"
            if dedupe_key in alerted:
                breach["alerted"] = False
                continue
            breach["alerted"] = True
            alerted[dedupe_key] = breach["message"][:120]
            new_breaches.append(breach)

        notified = 0
        if notify and new_breaches:
            from app.core import notices

            owners = _admin_owners()
            for breach in new_breaches:
                title = f"指标提醒：{breach['object_name']} · {breach['metric_label']} {breach['value_text']}"
                detail = f"{breach['message']}（数据日 {breach['data_date']}）"
                rule_id = str(breach.get("rule_id") or "")
                for owner in owners:
                    try:
                        # M06：点击通知定位到自动化页的指标巡检，并带上对象名
                        notices.add_notice(
                            owner,
                            "anomaly",
                            title[:200],
                            detail[:500],
                            entity_type="metric_alert",
                            entity_id=rule_id,
                            route=(
                                "/automation?tab=alerts"
                                + (f"&object={breach.get('object_name', '')}" if breach.get("object_name") else "")
                            ),
                        )
                        notified += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("指标巡检通知写入失败：%s", exc)
                if not owners:
                    notified += 1

        if len(alerted) > _ALERT_KEEP_LIMIT:
            for key in sorted(alerted)[: len(alerted) - _ALERT_KEEP_LIMIT]:
                alerted.pop(key, None)

        last_result = {
            "checked_at": checked_at,
            "today": day_text,
            "data_date": data_date,
            "breaches": breaches,
            "notified": notified,
            "new_count": len(new_breaches),
            "rule_count": evaluation.get("rule_count", 0),
            "error": error,
        }
        history = state.get("history") if isinstance(state.get("history"), list) else []
        history = [
            {
                "checked_at": checked_at,
                "data_date": data_date,
                "breach_count": len(breaches),
                "notified": notified,
                "messages": [breach["message"] for breach in breaches[:5]],
                "error": error,
            },
            *history,
        ][:_MAX_HISTORY]
        state.update(
            {
                "last_check_date": day_text,
                "last_result": last_result,
                "alerted": alerted,
                "history": history,
            }
        )
        _save_state(state)
        return {**last_result, "skipped": False}


def maybe_run_daily() -> dict[str, Any] | None:
    """调度循环每天调用一次；已检查过返回 None。"""
    try:
        state = _load_state()
        if state.get("last_check_date") == dt.date.today().isoformat():
            return None
        return run_check(dt.date.today(), notify=True)
    except Exception as exc:  # noqa: BLE001 - 调度循环不应中断
        logger.warning("指标巡检每日检查失败：%s", exc)
        return None


def overview() -> dict[str, Any]:
    """规则列表 + 最近巡检结果 + 历史（前端管理面板用）。"""
    rules = list_rules()
    state = _load_state()
    last_result = state.get("last_result") if isinstance(state.get("last_result"), dict) else None
    history = state.get("history") if isinstance(state.get("history"), list) else []
    return {
        "rules": [{**rule, "description": describe_rule(rule)} for rule in rules],
        "last_result": last_result,
        "history": history,
        "metrics": [{"value": key, "label": meta["label"], "unit": meta["unit"]} for key, meta in METRICS.items()],
        "ops": [{"value": key, "label": label} for key, label in OPS.items()],
        "scopes": [{"value": key, "label": label} for key, label in SCOPES.items()],
        "channels": [{"value": key, "label": label} for key, label in CHANNEL_LABELS.items()],
    }


def prompt_block() -> str:
    """生成注入问数 / 报告提示词的巡检规则说明；没有规则时返回空串。"""
    try:
        rules = list_rules()
    except Exception:  # noqa: BLE001 - 规则说明仅增强提示词
        return ""
    if not rules:
        return ""
    lines = [
        "【管理员设置的指标异常巡检规则（用户问预警/巡检规则，或问某个指标是否触发异常时按此对照，不要臆造规则）】"
    ]
    for rule in rules[:12]:
        status = "启用" if rule.get("enabled", True) else "停用"
        lines.append(
            f"- {rule.get('name') or '巡检规则'}：{describe_rule(rule)}（{status}）"
        )
    return "\n".join(lines)
