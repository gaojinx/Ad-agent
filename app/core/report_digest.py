"""定时投放简报（日报 / 周报）订阅与推送。

订阅配置存 ``config/report_subscription.json``，发送状态存 ``config/report_digest_state.json``。
调度循环每 20 秒调用一次 :func:`maybe_run`：到点且当天未发送时，按最新数据日生成简报
（核心指标与环比、渠道表现、目标达成、指标异常），写入管理员站内通知（kind=digest）
并沿既有通知外发通道推送到 webhook。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

from app.core import dashboard, db, notices

logger = logging.getLogger("ad_agent.report_digest")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SUBSCRIPTION_FILE = _PROJECT_ROOT / "config" / "report_subscription.json"
_STATE_FILE = _PROJECT_ROOT / "config" / "report_digest_state.json"
_LOCK = threading.RLock()

_FREQUENCIES = {"daily": "日报", "weekly": "周报"}
_WEEKDAYS = {
    0: "周一",
    1: "周二",
    2: "周三",
    3: "周四",
    4: "周五",
    5: "周六",
    6: "周日",
}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_MAX_DETAIL = 480

DEFAULT_SUBSCRIPTION: dict[str, Any] = {
    "enabled": False,
    "frequency": "daily",
    "time": "09:00",
    "weekday": 0,
}


class DigestError(ValueError):
    """订阅配置校验失败。"""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:  # pragma: no cover - 磁盘不可写只记日志
        logger.warning("保存简报文件失败 %s：%s", path.name, exc)


def reset_state_for_tests() -> None:
    _STATE_FILE.unlink(missing_ok=True)


def _owners() -> list[str]:
    """接收人：启用中的管理员；未启用鉴权时落到本地账号（与指标巡检口径一致）。"""
    try:
        from app.core import metric_alerts

        return metric_alerts._admin_owners()
    except Exception:  # pragma: no cover
        return ["local"]


def _clean_subscription(
    payload: dict[str, Any], base: dict[str, Any] | None = None
) -> dict[str, Any]:
    merged = dict(base or DEFAULT_SUBSCRIPTION)
    merged.update({key: value for key, value in (payload or {}).items() if value is not None})
    frequency = str(merged.get("frequency") or "daily").strip().lower()
    if frequency not in _FREQUENCIES:
        raise DigestError("简报频率只支持 daily（日报）或 weekly（周报）")
    time_text = str(merged.get("time") or "09:00").strip()
    if not _TIME_RE.match(time_text):
        raise DigestError("推送时间格式应为 HH:MM（例如 09:00）")
    try:
        weekday = int(merged.get("weekday", 0))
    except (TypeError, ValueError) as exc:
        raise DigestError("周几需为 0-6 的整数（0 表示周一）") from exc
    if not 0 <= weekday <= 6:
        raise DigestError("周几需为 0-6 的整数（0 表示周一）")
    enabled = merged.get("enabled", False)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() in {"1", "true", "on", "yes"}
    return {
        "enabled": bool(enabled),
        "frequency": frequency,
        "time": time_text,
        "weekday": weekday,
    }


def get_subscription() -> dict[str, Any]:
    with _LOCK:
        stored = _read_json(_SUBSCRIPTION_FILE)
        try:
            return _clean_subscription(stored)
        except DigestError:
            return dict(DEFAULT_SUBSCRIPTION)


def save_subscription(payload: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        cleaned = _clean_subscription(payload, base=get_subscription())
        _write_json(_SUBSCRIPTION_FILE, cleaned)
        return cleaned


def _latest_data_date() -> dt.date | None:
    _, rows = db.execute_select("SELECT MAX(stat_date) AS anchor FROM ad_stat", max_rows=1)
    if not rows:
        return None
    raw = rows[0].get("anchor")
    if not raw:
        return None
    try:
        return dt.date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _delta_text(delta: Any) -> str:
    if not isinstance(delta, (int, float)):
        return "—"
    return f"{delta:+.1f}%"


def _fmt_cpl(value: Any) -> str:
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "—"


def _budget_section() -> str:
    """简报「预算建议」一节：计划级降/加信号 + 计数（确定性模块，无模型调用）。"""
    from app.core import budget_advice

    result = budget_advice.build_suggestions(days=7)
    items = result.get("items") or []
    if not items:
        return ""
    summary = result.get("summary") or {}
    segments = []
    for action, label in (("reduce", "降"), ("scale", "加")):
        group = [item for item in items if item.get("action") == action]
        if not group:
            continue
        names = "、".join(
            str(item.get("plan_name") or item.get("plan_id")) for item in group[:2]
        )
        suffix = f" 等 {len(group)} 条" if len(group) > 2 else ""
        segments.append(f"{label}{names}{suffix}")
    watch_count = int(summary.get("watch") or 0)
    hold_count = int(summary.get("hold") or 0)
    if not segments:
        if watch_count or hold_count:
            return f"预算建议：无降/加信号（观察 {watch_count} 条、保持 {hold_count} 条）"
        return ""
    tail = f"，观察 {watch_count} 条、保持 {hold_count} 条"
    return "预算建议：" + "、".join(segments) + tail


def _material_health_section() -> str:
    """简报「素材健康」一节：待换新/衰退计数 + 最急的两条创意名。"""
    from app.core import material_lifecycle

    result = material_lifecycle.lifecycle_overview(days=7)
    summary = result.get("summary") or {}
    exhausted = int(summary.get("exhausted") or 0)
    declining = int(summary.get("declining") or 0)
    if not exhausted and not declining:
        return ""
    need_refresh = result.get("need_refresh") or []
    names = "、".join(
        str(item.get("creative_title") or item.get("title") or item.get("creative_id"))
        for item in need_refresh[:2]
    )
    head = f"素材健康：待换新 {exhausted} 条、衰退 {declining} 条"
    if names:
        suffix = " 等" if len(need_refresh) > 2 else ""
        head += f"（{names}{suffix}）"
    return head


def build_digest(
    frequency: str = "daily", ref_date: dt.date | None = None
) -> dict[str, Any]:
    """按最新数据日（或指定日期）生成一份简报文本，不发送。"""
    freq = frequency if frequency in _FREQUENCIES else "daily"
    anchor = ref_date or _latest_data_date()
    generated_at = dt.datetime.now().isoformat(timespec="seconds")
    if anchor is None:
        return {
            "ok": False,
            "frequency": freq,
            "frequency_label": _FREQUENCIES[freq],
            "title": "暂无投放数据",
            "detail": "还没有可用的投放数据，无法生成简报。",
            "start_date": "",
            "end_date": "",
            "generated_at": generated_at,
        }
    start = anchor - dt.timedelta(days=6) if freq == "weekly" else anchor
    summary = dashboard.build_summary(start_date=start.isoformat(), end_date=anchor.isoformat())
    period_word = "周环比" if freq == "weekly" else "日环比"

    kpis = {str(item.get("key")): item for item in (summary.get("kpis") or [])}
    parts: list[str] = []
    for key in ("cost", "leads", "cpl", "roi"):
        item = kpis.get(key)
        if not item:
            continue
        parts.append(
            f"{item.get('label', key)} {item.get('display', '—')}"
            f"（{period_word} {_delta_text(item.get('delta'))}）"
        )
    lines: list[str] = ["核心指标：" + "、".join(parts)] if parts else []

    channels = summary.get("channels") or []
    if channels:
        segments = []
        for item in channels[:3]:
            leads = int(round(float(item.get("leads") or 0)))
            segments.append(
                f"{item.get('label') or item.get('channel')} 线索 {leads} / 成本 {_fmt_cpl(item.get('cpl'))}"
            )
        lines.append("渠道：" + "；".join(segments))

    targets = summary.get("targets") or []
    if targets:
        segments = []
        forecast_count = 0
        for item in targets[:4]:
            name = item.get("name") or "目标"
            pct = item.get("pct")
            projection = item.get("projection") if isinstance(item.get("projection"), dict) else None
            forecast = ""
            if (
                forecast_count < 2
                and projection
                and not projection.get("finished")
                and projection.get("value_text")
                and (item.get("status") == "behind" or not projection.get("will_achieve"))
            ):
                state_text = "达标" if projection.get("will_achieve") else "未达标"
                forecast = f"，预计周期末 {projection.get('value_text')} {state_text}"
                forecast_count += 1
            if item.get("status") == "achieved":
                segments.append(f"{name} 已达标{forecast}")
            elif isinstance(pct, (int, float)):
                segments.append(f"{name} 达成 {pct:.1f}%（{item.get('gap_text') or ''}{forecast}）")
            elif item.get("status") == "behind":
                segments.append(f"{name} {item.get('gap_text') or '未达成'}{forecast}")
        if segments:
            suffix = f" 等 {len(targets)} 项" if len(targets) > 4 else ""
            lines.append("目标达成：" + "；".join(segments) + suffix)

    # 行动建议两节：预算四档 + 素材健康，让简报从「发生了什么」升级为「该做什么」。
    # 均为确定性模块；单项失败只丢该节，不影响简报主体。
    try:
        budget_text = _budget_section()
    except Exception:  # noqa: BLE001 - 预算建议失败不影响简报主体
        budget_text = ""
    if budget_text:
        lines.append(budget_text)
    try:
        material_text = _material_health_section()
    except Exception:  # noqa: BLE001 - 素材健康失败不影响简报主体
        material_text = ""
    if material_text:
        lines.append(material_text)

    anomalies = summary.get("anomalies") or []
    if anomalies:
        briefs = []
        for item in anomalies[:2]:
            briefs.append(
                f"{item.get('object') or '整体'} {item.get('metric_label') or item.get('metric') or ''} "
                f"{item.get('value')}{item.get('unit') or ''}"
            )
        lines.append(f"指标异常 {len(anomalies)} 条：" + "；".join(briefs))
    else:
        lines.append("指标异常：未发现异常")

    detail = "\n".join(lines).strip()
    if len(detail) > _MAX_DETAIL:
        detail = detail[: _MAX_DETAIL - 1] + "…"
    if freq == "weekly":
        title = f"投放周报 · {start.isoformat()} ~ {anchor.isoformat()}"
    else:
        title = f"投放日报 · {anchor.isoformat()}"
    return {
        "ok": True,
        "frequency": freq,
        "frequency_label": _FREQUENCIES[freq],
        "title": title,
        "detail": detail,
        "start_date": start.isoformat(),
        "end_date": anchor.isoformat(),
        "generated_at": generated_at,
    }


def _load_state() -> dict[str, Any]:
    return _read_json(_STATE_FILE)


def _save_state(state: dict[str, Any]) -> None:
    _write_json(_STATE_FILE, state)


def run_digest(
    frequency: str | None = None, *, now: dt.datetime | None = None
) -> dict[str, Any]:
    """生成并推送一次简报：写管理员站内通知（digest），并记录最近一次发送结果。"""
    moment = now or dt.datetime.now()
    with _LOCK:
        sub = get_subscription()
    freq = frequency if frequency in _FREQUENCIES else str(sub.get("frequency") or "daily")
    digest = build_digest(freq)
    sent = 0
    if digest.get("ok"):
        for owner in _owners():
            try:
                notices.add_notice(owner, "digest", str(digest["title"]), str(digest["detail"]))
                sent += 1
            except Exception as exc:  # noqa: BLE001 - 单个接收人失败不影响其它人
                logger.warning("写入投放简报通知失败 %s：%s", owner, exc)
    sent_at = moment.isoformat(timespec="seconds")
    result = {**digest, "sent_at": sent_at, "notified_count": sent}
    with _LOCK:
        state = _load_state()
        state["last_sent_date"] = moment.date().isoformat()
        state["last_result"] = {
            key: result.get(key)
            for key in (
                "ok",
                "sent_at",
                "title",
                "detail",
                "frequency",
                "frequency_label",
                "start_date",
                "end_date",
                "notified_count",
            )
        }
        history = state.get("history") if isinstance(state.get("history"), list) else []
        state["history"] = [
            *history,
            {
                "sent_at": sent_at,
                "date": moment.date().isoformat(),
                "title": digest.get("title", ""),
                "frequency": freq,
                "notified_count": sent,
            },
        ][-10:]
        _save_state(state)
    return result


def maybe_run(now: dt.datetime | None = None) -> dict[str, Any] | None:
    """调度循环每 20 秒调用：已启用、到点、周几匹配且今天还没发过才发送。"""
    moment = now or dt.datetime.now()
    with _LOCK:
        sub = get_subscription()
        if not sub.get("enabled"):
            return None
        if moment.strftime("%H:%M") < str(sub.get("time") or "09:00"):
            return None
        if sub.get("frequency") == "weekly" and moment.weekday() != int(sub.get("weekday") or 0):
            return None
        state = _load_state()
        if state.get("last_sent_date") == moment.date().isoformat():
            return None
    return run_digest(str(sub.get("frequency") or "daily"), now=moment)


def overview() -> dict[str, Any]:
    state = _load_state()
    last = state.get("last_result")
    history = state.get("history")
    return {
        "subscription": get_subscription(),
        "frequencies": [{"value": key, "label": label} for key, label in _FREQUENCIES.items()],
        "weekdays": [{"value": key, "label": label} for key, label in _WEEKDAYS.items()],
        "last_result": last if isinstance(last, dict) else None,
        "last_sent_date": str(state.get("last_sent_date") or ""),
        "history": history if isinstance(history, list) else [],
    }
