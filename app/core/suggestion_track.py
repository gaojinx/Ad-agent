"""建议级采纳与执行闭环（M02）。

- 回答卡片里的建议（followups 生成的追问）与看板预算建议共用同一张表：
  按 suggestion_id 唯一，重复动作覆盖更新（adopted / ignored / tracked）；
- 采纳时记录：采纳人 / 采纳时间 / 目标对象（计划名等） / 验证指标与基线值；
- 设为跟踪任务（回访 3 / 7 天）后由调度器每日巡检：
  到期按同一目标重算指标并回填 before → after，写站内通知；
- 反馈页按建议明细展示（状态 / 采纳人 / 回访结果），不再用一条整记录覆盖多条建议。

数据落 MySQL 表 suggestion_action（旧库懒建表；不可用时静默降级为无记录，
不影响主链路）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import threading
from typing import Any

from sqlalchemy import text

from app.core import db, notices

logger = logging.getLogger(__name__)

_TABLE = "suggestion_action"
STATUSES = {"adopted", "ignored", "tracked"}
REVISIT_DAYS = (0, 3, 7)
_METRIC_TERMS = (
    ("线索成本", "cpl"),
    ("线索单价", "cpl"),
    ("投产比", "roi"),
    ("roi", "roi"),
    ("消耗", "cost"),
    ("花费", "cost"),
    ("点击率", "ctr"),
    ("ctr", "ctr"),
    ("转化率", "cvr"),
    ("cvr", "cvr"),
    ("线索", "leads"),
)
# 指标单位（回访通知展示用）
_METRIC_UNITS = {
    "cpl": "元",
    "cost": "元",
    "cpc": "元",
    "roi": "",
    "ctr": "",
    "cvr": "",
    "leads": "",
}

_ensure_lock = threading.Lock()
_ensured = False


def _ensure_table() -> bool:
    """懒建表（本地/旧库缺表时自动补齐；失败后本进程不再重试）。"""
    global _ensured
    if _ensured:
        return True
    with _ensure_lock:
        if _ensured:
            return True
        try:
            with db.get_rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                        "id BIGINT AUTO_INCREMENT PRIMARY KEY, "
                        "suggestion_id VARCHAR(48) NOT NULL, "
                        "request_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "owner_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "question VARCHAR(500) NOT NULL DEFAULT '', "
                        "label VARCHAR(120) NOT NULL DEFAULT '', "
                        "suggestion_text VARCHAR(500) NOT NULL DEFAULT '', "
                        "origin VARCHAR(16) NOT NULL DEFAULT 'chat', "
                        "status VARCHAR(16) NOT NULL DEFAULT 'adopted', "
                        "adopter VARCHAR(64) NOT NULL DEFAULT '', "
                        "adopted_at DATETIME NULL, "
                        "target_object VARCHAR(128) NOT NULL DEFAULT '', "
                        "metric VARCHAR(32) NOT NULL DEFAULT '', "
                        "metric_before VARCHAR(32) NOT NULL DEFAULT '', "
                        "date_start DATE NULL, "
                        "date_end DATE NULL, "
                        "revisit_days INT NOT NULL DEFAULT 0, "
                        "revisit_at DATE NULL, "
                        "revisit_done DATETIME NULL, "
                        "metric_after VARCHAR(32) NOT NULL DEFAULT '', "
                        "revisit_summary VARCHAR(400) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP, "
                        "UNIQUE KEY uk_suggestion (suggestion_id), "
                        "INDEX idx_owner_created (owner_id, created_at), "
                        "INDEX idx_revisit (status, revisit_at))"
                    )
                )
            _ensured = True
            return True
        except Exception:  # noqa: BLE001 - 建库失败静默降级，不影响主链路
            logger.warning("建议跟踪表创建失败，本次动作不入库", exc_info=True)
            return False


def _resolve_suggestion_id(payload: dict[str, Any]) -> str:
    """suggestion_id 缺失时按「标签 + 问题」内容哈希补齐（与 followups 同口径）。"""
    raw = str(payload.get("suggestion_id") or "").strip()
    raw = f"sg_{raw[3:]}" if raw.startswith("sg_") else ""
    digest = hashlib.sha256(
        f"{payload.get('label') or ''}|{payload.get('suggestion_text') or payload.get('question') or ''}".encode(
            "utf-8"
        )
    ).hexdigest()[:12]
    return raw or f"sg_{digest}"


def guess_metric(suggestion_text: str) -> str:
    """从建议文本猜验证指标：线索成本→cpl、投产比→roi、消耗→cost 等。"""
    lowered = str(suggestion_text or "").lower()
    for term, metric in _METRIC_TERMS:
        if term in lowered:
            return metric
    return "cost"


def _target_from_text(suggestion_text: str) -> str:
    """「计划 XXX」/「XXX」引号里的对象名 → 目标对象（计划名等）。"""
    import re

    for pattern in (r"[「“]([^」”]{2,40})[」”]", r"计划\s*([^，。,\s]{2,40})"):
        match = re.search(pattern, str(suggestion_text or ""))
        if match:
            return match.group(1).strip()
    return ""


def _window_aggregate(target: str, start: dt.date, end: dt.date) -> dict[str, Any] | None:
    """目标计划在窗口内的原始量聚合（与预算建议同口径：ad_plan 按计划名匹配）。"""
    if not target:
        return None
    try:
        _, rows = db.execute_select(
            "SELECT SUM(s.cost) AS cost, SUM(s.impression) AS impression, "
            "SUM(s.click) AS click, SUM(s.leads) AS leads, "
            "SUM(s.conversion) AS conversion, SUM(s.revenue) AS revenue "
            "FROM ad_stat s JOIN ad_plan p ON p.plan_id = s.plan_id "
            "WHERE p.plan_name = :target "
            "AND s.stat_date BETWEEN :start AND :end",
            params={"target": target, "start": start.isoformat(), "end": end.isoformat()},
            max_rows=1,
        )
        return dict(rows[0]) if rows else None
    except Exception:  # noqa: BLE001 - 数据库不可用时返回空，基线留空待回访补齐
        return None


def _derive_metric(agg: dict[str, Any], metric: str) -> float | None:
    """从原始量推导指标值（与 dashboard._derive 同公式）。"""
    try:
        cost = float(agg.get("cost") or 0)
        impression = float(agg.get("impression") or 0)
        click = float(agg.get("click") or 0)
        leads = float(agg.get("leads") or 0)
        conversion = float(agg.get("conversion") or 0)
        revenue = float(agg.get("revenue") or 0)
    except (TypeError, ValueError):
        return None
    if metric == "cpl":
        return round(cost / leads, 2) if leads else None
    if metric == "roi":
        return round(revenue / cost, 2) if cost else None
    if metric == "ctr":
        return round(click / impression, 4) if impression else None
    if metric == "cvr":
        return round(conversion / click, 4) if click else None
    if metric == "leads":
        return leads
    return round(cost, 2)


def _fmt_metric(value: float | None, metric: str) -> str:
    if value is None:
        return "无数据"
    unit = _METRIC_UNITS.get(metric, "")
    if metric in ("ctr", "cvr"):
        return f"{value * 100:.2f}%"
    return f"{value}{unit}"


def _latest_stat_date() -> dt.date | None:
    try:
        _, rows = db.execute_select("SELECT MAX(stat_date) AS latest FROM ad_stat", max_rows=1)
        raw = rows[0].get("latest", rows) if rows else None
        return dt.date.fromisoformat(str(raw)[:10]) if raw else None
    except Exception:  # noqa: BLE001
        return None


def _parse_date(value: Any) -> dt.date | None:
    raw = str(value or "")[:10]
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def record_action(payload: dict[str, Any], *, owner_id: str = "", adopter: str = "") -> dict[str, Any]:
    """记录 / 更新一条建议动作（按 suggestion_id 覆盖），返回对外记录。"""
    clean = _clean_payload(payload, owner_id=owner_id, adopter=adopter)
    if not _ensure_table():
        return {"ok": False, "reason": "建议跟踪表不可用，动作未记录"}
    now = dt.datetime.now()
    revisit_days = int(clean.get("revisit_days") or 0)
    revisit_days = revisit_days if revisit_days in REVISIT_DAYS else 0
    revisit_at = (
        (now + dt.timedelta(days=revisit_days)).date() if revisit_days and clean["status"] != "ignored" else None
    )
    adopted_at = now if clean["status"] != "ignored" else None
    # 基线指标：有目标对象时按建议窗口聚合一次，回访时对比同口径窗口
    target = clean["target_object"]
    metric = clean["metric"] or guess_metric(clean["suggestion_text"])
    metric_before = ""
    start = _parse_date(clean.get("date_start"))
    end = _parse_date(clean.get("date_end"))
    if target and metric:
        anchor = _latest_stat_date()
        if start and end and anchor:
            agg = _window_aggregate(target, start, end)
            value = _derive_metric(agg or {}, metric) if agg else None
            metric_before = _fmt_metric(value, metric)
    params = {
        "suggestion_id": clean["suggestion_id"],
        "request_id": clean["request_id"],
        "owner_id": clean["owner_id"],
        "question": clean["question"],
        "label": clean["label"],
        "suggestion_text": clean["suggestion_text"],
        "origin": clean["origin"],
        "status": clean["status"],
        "adopter": clean["adopter"],
        "adopted_at": adopted_at,
        "target_object": target,
        "metric": metric,
        "metric_before": metric_before,
        "date_start": start,
        "date_end": end,
        "revisit_days": revisit_days,
        "revisit_at": revisit_at,
    }
    try:
        with db.get_rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (suggestion_id, request_id, owner_id, question, label, "
                    "suggestion_text, origin, status, adopter, adopted_at, target_object, metric, "
                    "metric_before, date_start, date_end, revisit_days, revisit_at) VALUES ("
                    ":suggestion_id, :request_id, :owner_id, :question, :label, :suggestion_text, "
                    ":origin, :status, :adopter, :adopted_at, :target_object, :metric, "
                    ":metric_before, :date_start, :date_end, :revisit_days, :revisit_at) "
                    "ON DUPLICATE KEY UPDATE "
                    "request_id = VALUES(request_id), owner_id = VALUES(owner_id), "
                    "question = VALUES(question), label = VALUES(label), "
                    "suggestion_text = VALUES(suggestion_text), origin = VALUES(origin), "
                    "status = VALUES(status), adopter = VALUES(adopter), "
                    "adopted_at = VALUES(adopted_at), target_object = VALUES(target_object), "
                    "metric = VALUES(metric), metric_before = VALUES(metric_before), "
                    "date_start = VALUES(date_start), date_end = VALUES(date_end), "
                    "revisit_days = VALUES(revisit_days), revisit_at = VALUES(revisit_at), "
                    "revisit_done = NULL, metric_after = '', revisit_summary = ''"
                ),
                params,
            )
    except Exception as exc:  # noqa: BLE001 - 记录失败不影响前端主流程
        logger.warning("建议动作写入失败：%s", exc)
        return {"ok": False, "reason": "建议动作写入失败，请稍后重试"}
    return {"ok": True, "item": _public(params | {"revisit_summary": "", "metric_after": ""})}


def _clean_payload(payload: dict[str, Any], *, owner_id: str = "", adopter: str = "") -> dict[str, Any]:
    status = str(payload.get("status") or "").strip().lower()
    if status not in STATUSES:
        status = "adopted"
    origin = str(payload.get("origin") or "chat").strip().lower()[:16] or "chat"
    return {
        "suggestion_id": _resolve_suggestion_id(payload),
        "request_id": str(payload.get("request_id") or "")[:64],
        "owner_id": str(payload.get("owner_id") or owner_id)[:64],
        "question": str(payload.get("question") or "")[:500],
        "label": str(payload.get("label") or "")[:120],
        "suggestion_text": str(payload.get("suggestion_text") or payload.get("suggestion") or "")[:500],
        "origin": origin,
        "status": status,
        "adopter": str(payload.get("adopter") or adopter)[:64],
        "target_object": str(payload.get("target_object") or "")[:128],
        "metric": str(payload.get("metric") or "")[:32],
        "date_start": str(payload.get("date_start") or "")[:10],
        "date_end": str(payload.get("date_end") or "")[:10],
        "revisit_days": int(payload.get("revisit_days") or 0),
    }


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "suggestion_id": str(row.get("suggestion_id") or ""),
        "request_id": str(row.get("request_id") or ""),
        "owner_id": str(row.get("owner_id") or ""),
        "question": str(row.get("question") or ""),
        "label": str(row.get("label") or ""),
        "suggestion_text": str(row.get("suggestion_text") or ""),
        "origin": str(row.get("origin") or "chat"),
        "status": str(row.get("status") or "adopted"),
        "adopter": str(row.get("adopter") or ""),
        "adopted_at": str(row.get("adopted_at") or ""),
        "target_object": str(row.get("target_object") or ""),
        "metric": str(row.get("metric") or ""),
        "metric_before": str(row.get("metric_before") or ""),
        "date_start": str(row.get("date_start") or ""),
        "date_end": str(row.get("date_end") or ""),
        "revisit_days": int(row.get("revisit_days") or 0),
        "revisit_at": str(row.get("revisit_at") or ""),
        "revisit_done": str(row.get("revisit_done") or ""),
        "metric_after": str(row.get("metric_after") or ""),
        "revisit_summary": str(row.get("revisit_summary") or ""),
    }


def list_actions(owner_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """建议动作明细（反馈页展示）；owner_id=None 表示管理员看全部。"""
    if not _ensure_table():
        return []
    where = ""
    params: dict[str, Any] = {"n": max(1, min(int(limit or 100), 500))}
    if owner_id:
        where = " WHERE owner_id = :owner"
        params["owner"] = owner_id
    try:
        with db.get_read_engine().connect() as conn:
            rows = conn.execute(
                text(
                    f"SELECT * FROM {_TABLE}{where} ORDER BY updated_at DESC LIMIT :n"
                ),
                params,
            ).fetchall()
    except Exception:  # noqa: BLE001 - 数据库不可用时返回空列表
        return []
    return [_public(dict(row)) for row in rows]


def revisit_due(now: dt.date | None = None) -> list[dict[str, Any]]:
    """到期待回访的建议：按目标重算指标 → 回填 before/after + 摘要 → 站内通知。"""
    if not _ensure_table():
        return []
    today = now or dt.date.today()
    try:
        with db.get_rw_engine().begin() as conn:
            rows = conn.execute(
                text(
                    f"SELECT * FROM {_TABLE} WHERE status IN ('adopted', 'tracked') "
                    "AND revisit_at IS NOT NULL AND revisit_at <= :today "
                    "AND (revisit_done IS NULL OR revisit_done = '')"
                ),
                {"today": today},
            ).fetchall()
    except Exception:  # noqa: BLE101 - 查询失败静默返回，不影响其它巡检
        return []
    results: list[dict[str, Any]] = []
    anchor = _latest_stat_date() or today
    for row in rows:
        record = dict(row)
        target = str(record.get("target_object") or "")
        metric = str(record.get("metric") or "") or "cost"
        start = _parse_date(record.get("date_start"))
        end = _parse_date(record.get("date_end"))
        # 回访窗口：与基线同长度，滚到数据最新日（与预算建议的窗口口径一致）
        days = max(1, (end - start).days + 1) if start and end else 7
        window_end = anchor
        window_start = window_end - dt.timedelta(days=days - 1)
        metric_after = ""
        summary = "回访窗口内没有该计划的数据（可能已停投或改名），请人工核对"
        if target:
            agg = _window_aggregate(target, window_start, window_end)
            value = _derive_metric(agg or {}, metric) if agg else None
            if value is not None:
                metric_after = _fmt_metric(value, metric)
                before = str(record.get("metric_before") or "") or "无基线"
                summary = (
                    f"{metric.upper()} {before} → {metric_after}"
                    f"（{window_start.isoformat()} ~ {window_end.isoformat()}）"
                )
        done_at = dt.datetime.now().isoformat(timespec="seconds")
        try:
            with db.get_rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"UPDATE {_TABLE} SET metric_after = :after, revisit_summary = :summary, "
                        "revisit_done = :done WHERE suggestion_id = :sid"
                    ),
                    {"after": metric_after, "summary": summary, "done": done_at, "sid": record.get("suggestion_id")},
                )
        except Exception as exc:  # noqa: BLE101 - 回填失败只记日志
            logger.warning("建议回访回填失败 sid=%s：%s", record.get("suggestion_id"), exc)
            continue
        # 到期通知：让采纳人直接看到指标前后变化（M02 验收：到期生成回访记录并展示指标变化）
        owner = str(record.get("owner_id") or "")
        if owner:
            label = str(record.get("label") or "") or "建议回访"
            title = f"建议回访：{label[:24]}指标{'改善' if metric_after else '需核对'}"
            detail = f"{summary}（采纳于 {str(record.get('adopted_at') or '')[:10]}，"
            f"验证指标 {metric.upper()}，目标「{target or '未指定'}」）"
            try:
                notices.add_notice(
                    owner,
                    "skill",
                    title[:200],
                    detail[:500],
                    entity_type="suggestion",
                    entity_id=str(record.get("suggestion_id") or ""),
                    route="/settings/conversations?tab=feedback",
                )
            except Exception:  # noqa: BLE101 - 通知失败不影响回填
                logger.warning("建议回访通知写入失败 owner=%s", owner)
        record["metric_after"] = metric_after
        record["revisit_summary"] = summary
        record["revisit_done"] = done_at
        results.append(_public(record))
    return results


def maybe_run_daily() -> dict[str, Any]:
    """调度器每日巡检入口：当天到期未回访的建议执行一次回访（同日幂等）。"""
    items = revisit_due()
    if not items:
        return {"ok": True, "revisited": 0}
    return {"ok": True, "revisited": len(items)}
