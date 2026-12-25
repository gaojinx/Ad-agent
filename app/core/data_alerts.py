"""数据质量告警：每天检查核心表新鲜度、空表与行数突变，并写入站内通知与 webhook。

规则（全部基于 data_status.build 的覆盖统计，不额外扫全表）：
- 新鲜度：核心表 ad_stat 最新日滞后达到 DATA_MAX_LAG_DAYS 天；
- 空表：核心表或已导入数据表 0 行（跳过附件临时表 imp_att_*）；
- 行数突变：同表较上次检查行数减少或增加 30% 以上，且变化前行数不少于 100。

同一问题按「日期 + 规则 + 表名」去重，每天最多提醒一次，避免 webhook 刷屏；
告警写入管理员/超级管理员的站内通知（通知模块会顺带外发全局 webhook）。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.core import data_status

logger = logging.getLogger(__name__)

_STATE_FILE = Path(__file__).resolve().parents[2] / "config" / "data_alert_state.json"
_STATE_LOCK = threading.Lock()
_ROW_CHANGE_RATIO = 0.3
_ROW_CHANGE_MIN = 100
_ALERT_KEEP_LIMIT = 300


def _load_state() -> dict[str, Any]:
    try:
        raw = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except (OSError, ValueError):
        pass
    return {}


def _save_state(state: dict[str, Any]) -> None:
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:  # pragma: no cover - 状态文件写入失败不影响检查结果
        logger.warning("data_alert_state save failed: %s", exc)


def _source_label(source: dict[str, Any]) -> str:
    name = str(source.get("name") or source.get("table") or "未知数据源")
    table = str(source.get("table") or "")
    return f"{name}（{table}）" if table and table != name else name


def collect_issues(
    today: date | None = None,
    *,
    status: dict[str, Any] | None = None,
    previous_counts: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """计算当前数据质量问题；previous_counts 为空时不检查行数突变。"""
    today = today or date.today()
    report = status if status is not None else data_status.build(today)
    sources = [item for item in (report.get("sources") or []) if isinstance(item, dict)]
    max_lag = max(int(get_settings().data_max_lag_days), 0)
    previous = previous_counts or {}
    issues: list[dict[str, Any]] = []

    core = next((item for item in sources if item.get("table") == "ad_stat"), None)
    if core is None:
        issues.append(
            {
                "code": "empty_table",
                "table": "ad_stat",
                "severity": "warning",
                "title": "核心数据表缺失",
                "detail": "数据库里没有广告投放明细表 ad_stat，或尚无任何可用数据，请先导入或同步投放数据。",
            }
        )
    else:
        latest = core.get("latest")
        if latest is not None:
            lag = max((today - latest).days, 0)
            if lag >= max_lag:
                issues.append(
                    {
                        "code": "freshness",
                        "table": "ad_stat",
                        "severity": "warning",
                        "title": "核心数据新鲜度告警",
                        "detail": (
                            f"广告投放明细 ad_stat 最新数据只到 {latest.isoformat()}，"
                            f"距今已滞后 {lag} 天（阈值 {max_lag} 天）。"
                            "建议检查定时同步任务，或到「数据源」页补导缺失日期的数据。"
                        ),
                    }
                )

    for source in sources:
        table = str(source.get("table") or "").strip().lower()
        if not table or table.startswith("imp_att_"):
            continue
        label = _source_label(source)
        rows = int(source.get("rows") or 0)
        if rows <= 0 and table != "ad_stat":
            issues.append(
                {
                    "code": "empty_table",
                    "table": table,
                    "severity": "warning",
                    "title": "空数据表告警",
                    "detail": f"数据表 {label} 当前为 0 行，请确认导入文件是否为空或同步是否失败。",
                }
            )
        prev = previous.get(table)
        if (
            prev is not None
            and prev >= _ROW_CHANGE_MIN
            and rows >= 0
            and rows != prev
            and abs(rows - prev) / prev >= _ROW_CHANGE_RATIO
        ):
            direction = "减少" if rows < prev else "增加"
            pct = round(abs(rows - prev) / prev * 100)
            issues.append(
                {
                    "code": "row_count_change",
                    "table": table,
                    "severity": "warning",
                    "title": "数据行数突变告警",
                    "detail": (
                        f"数据表 {label} 行数较上次检查{direction} {pct}%"
                        f"（{prev:,} 行 → {rows:,} 行），请确认是否发生重复导入、漏导或误删。"
                    ),
                }
            )
    return issues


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
    today: date | None = None, *, notify: bool = True, force: bool = False
) -> dict[str, Any]:
    """执行一次检查并去重告警；force=True 时忽略当日已检查标记。"""
    today = today or date.today()
    day_text = today.isoformat()
    with _STATE_LOCK:
        state = _load_state()
        if not force and state.get("last_check_date") == day_text:
            return {
                "checked_at": state.get("checked_at") or "",
                "today": day_text,
                "issues": collect_issues(today, previous_counts=state.get("counts") or {}),
                "notified": 0,
                "skipped": True,
            }

        previous_counts = {
            str(key): int(value)
            for key, value in (state.get("counts") or {}).items()
            if str(value).lstrip("-").isdigit()
        }
        try:
            status_report = data_status.build(today)
            issues = collect_issues(
                today, status=status_report, previous_counts=previous_counts
            )
        except Exception as exc:  # noqa: BLE001 - 告警检查失败不应影响调度循环
            logger.warning("data quality check failed: %s", exc)
            return {"checked_at": "", "today": day_text, "issues": [], "notified": 0, "error": str(exc)}

        alerted = state.get("alerted") if isinstance(state.get("alerted"), dict) else {}
        # 只保留最近 14 天的去重键，避免状态文件无限增长
        cutoff = (today - timedelta(days=14)).isoformat()
        alerted = {
            key: value for key, value in alerted.items() if str(key).split(":")[0] >= cutoff
        }
        new_alerts: list[dict[str, Any]] = []
        for issue in issues:
            key = f"{day_text}:{issue['code']}:{issue['table']}"
            if key in alerted:
                continue
            alerted[key] = issue["title"]
            new_alerts.append(issue)

        notified = 0
        if notify and new_alerts:
            from app.core import notices

            owners = _admin_owners()
            for issue in new_alerts:
                for owner in owners:
                    try:
                        notices.add_notice(
                            owner,
                            "anomaly",
                            issue["title"],
                            issue["detail"],
                            entity_type="data",
                            entity_id=str(issue.get("table") or ""),
                            route="/automation?tab=alerts",
                        )
                        notified += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("data alert notice failed: %s", exc)
                if not owners:
                    notified += 1

        # 更新行数基线（包含已导入表与核心表；附件临时表不参与）
        counts: dict[str, int] = {}
        try:
            status_sources = status_report.get("sources") or []
        except Exception:  # pragma: no cover
            status_sources = []
        for source in status_sources:
            table = str(source.get("table") or "").strip().lower()
            if not table or table.startswith("imp_att_"):
                continue
            counts[table] = int(source.get("rows") or 0)

        # 去重字典裁剪到上限（按 key 日期排序，保留最新）
        if len(alerted) > _ALERT_KEEP_LIMIT:
            for key in sorted(alerted)[: len(alerted) - _ALERT_KEEP_LIMIT]:
                alerted.pop(key, None)

        now_iso = dt.datetime.now().isoformat(timespec="seconds")
        state.update(
            {
                "last_check_date": day_text,
                "checked_at": now_iso,
                "counts": counts,
                "alerted": alerted,
            }
        )
        _save_state(state)
        return {
            "checked_at": now_iso,
            "today": day_text,
            "issues": issues,
            "notified": notified,
            "new_alerts": len(new_alerts),
            "skipped": False,
        }


def maybe_run_daily() -> dict[str, Any] | None:
    """调度循环每天调用一次；已检查过直接返回 None。"""
    try:
        state = _load_state()
        if state.get("last_check_date") == date.today().isoformat():
            return None
        result = run_check(date.today(), notify=True)
        return result
    except Exception as exc:  # pragma: no cover - 调度循环不应中断
        logger.warning("data alert daily check failed: %s", exc)
        return None


def reset_state_for_tests() -> None:
    try:
        _STATE_FILE.unlink()
    except OSError:
        pass
