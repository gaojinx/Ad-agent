"""数据覆盖状态：直接回答「数据库最新数据到几号 / 有哪些数据源 / 缺哪几天」。

这类问题以前会被判成域外，模型回一句「我这边无法确认」，而库里明明有数据、
用户也刚导入过新表。这里改成查库作答：主库 ad_stat 的起止日与行数、
每个导入数据源（imported_table 登记）的平台、行数、起止日、最近导入时间，
再把缺口天数算出来，结论确定、可直接落地成「补哪几天」的动作。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from app.core import db, freshness

CHANNEL_LABELS = {
    "douyin": "抖音",
    "kuaishou": "快手",
    "xiaohongshu": "小红书",
    "bilibili": "哔哩哔哩",
}

# 「数据到几号 / 最新数据 / 有哪些数据源」这类问法
_DATE_ASKS = (
    "几号",
    "哪天",
    "截止",
    "更新到",
    "最新数据",
    "数据最新",
    "最新日期",
    "最新的一天",
    "最后一天",
    "最早一天",
    "数据范围",
    "有哪些数据",
    "有哪些表",
    "导入了什么",
    "导入过什么",
    "数据源",
    "到今天",
    "到昨天",
    "更新了吗",
    "有没有更新",
    "缺哪几天",
    "齐了吗",
)
_DATA_WORDS = ("数据", "数据库", "库里", "表", "数据源", "导入")
# 出现这些词说明用户要的是指标分析，不是数据覆盖情况
_METRIC_WORDS = (
    "消耗",
    "成本",
    "线索",
    "roi",
    "投产比",
    "点击",
    "曝光",
    "转化",
    "收入",
    "计划",
    "素材",
    "创意",
    "渠道",
    "预算",
)


def is_status_question(text: str) -> bool:
    """是否在问数据覆盖情况（最新到哪天 / 有哪些数据源 / 缺哪几天）。"""
    raw = (text or "").strip().lower()
    if not raw or len(raw) > 60:
        return False
    if not any(word in raw for word in _DATA_WORDS):
        return False
    if not any(word in raw for word in _DATE_ASKS):
        return False
    if any(word in raw for word in _METRIC_WORDS):
        return False
    return True


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _core_source() -> dict[str, Any] | None:
    """主库广告明细的覆盖范围。"""
    try:
        _columns, rows = db.execute_select(
            "SELECT MIN(stat_date) AS started, MAX(stat_date) AS latest, "
            "COUNT(*) AS total FROM ad_stat",
            1,
        )
    except Exception:
        return None
    if not rows:
        return None
    start = _as_date(rows[0].get("started"))
    latest = _as_date(rows[0].get("latest"))
    if latest is None:
        return None
    return {
        "name": "广告投放明细",
        "table": "ad_stat",
        "platform": "抖音 / 快手 / 小红书",
        "start": start,
        "latest": latest,
        "rows": _int(rows[0].get("total")),
        "imported_at": "",
    }


def _core_channels() -> list[dict[str, Any]]:
    """主库按渠道的最后一天，用来指出哪个平台断在什么时候。"""
    try:
        _columns, rows = db.execute_select(
            "SELECT p.channel AS channel, MAX(s.stat_date) AS latest, COUNT(*) AS total "
            "FROM ad_stat AS s JOIN ad_plan AS p ON p.plan_id = s.plan_id "
            "GROUP BY p.channel",
            16,
        )
    except Exception:
        return []
    result: list[dict[str, Any]] = []
    for row in rows:
        latest = _as_date(row.get("latest"))
        if latest is None:
            continue
        channel = str(row.get("channel") or "")
        result.append(
            {
                "channel": channel,
                "label": CHANNEL_LABELS.get(channel, channel or "未知"),
                "latest": latest,
                "rows": _int(row.get("total")),
            }
        )
    result.sort(key=lambda item: item["latest"], reverse=True)
    return result


def _date_column(table: str, columns: Any) -> str | None:
    picked = freshness._pick_date_column(columns) if isinstance(columns, list) else None
    if picked:
        return picked
    return freshness._imported_date_column(table)


def _imported_sources() -> list[dict[str, Any]]:
    """导入数据源：登记信息 + 实际起止日（登记行数可能被后续合并更新）。"""
    try:
        _columns, rows = db.execute_select(
            "SELECT table_name, display_name, platform, source_file, row_count, "
            "last_import_at, created_at, columns_json FROM imported_table "
            "ORDER BY created_at DESC",
            32,
        )
    except Exception:
        return []

    result: list[dict[str, Any]] = []
    for row in rows:
        table = str(row.get("table_name") or "").strip().lower()
        if not table or not freshness._TABLE_RE.match(table):
            continue
        raw_columns = row.get("columns_json")
        if isinstance(raw_columns, str):
            try:
                raw_columns = json.loads(raw_columns)
            except ValueError:
                raw_columns = None
        date_column = _date_column(table, raw_columns)
        start: date | None = None
        latest: date | None = None
        total = _int(row.get("row_count"))
        if date_column:
            try:
                _cols, stat_rows = db.execute_select(
                    f"SELECT MIN(`{date_column}`) AS started, MAX(`{date_column}`) AS latest, "
                    f"COUNT(*) AS total FROM `{table}`",
                    1,
                )
            except Exception:
                stat_rows = []
            if stat_rows:
                start = _as_date(stat_rows[0].get("started"))
                latest = _as_date(stat_rows[0].get("latest"))
                if stat_rows[0].get("total") is not None:
                    total = _int(stat_rows[0].get("total"))
        if latest is None and start is None and total == 0:
            # 空表也算一个数据源，只是没有日期可取
            pass
        platform = str(row.get("platform") or "").strip()
        result.append(
            {
                "name": str(row.get("display_name") or table),
                "table": table,
                "platform": platform or "未标注平台",
                "start": start,
                "latest": latest,
                "rows": total,
                "imported_at": str(
                    row.get("last_import_at") or row.get("created_at") or ""
                )[:16].replace("T", " "),
                "source_file": str(row.get("source_file") or ""),
            }
        )
    return result


def _num(value: int) -> str:
    return f"{value:,}"


def _range_text(source: dict[str, Any]) -> str:
    start, latest = source.get("start"), source.get("latest")
    if start and latest:
        return f"{start.isoformat()} 至 {latest.isoformat()}"
    if latest:
        return f"截至 {latest.isoformat()}"
    return "无日期列，无法判断覆盖范围"


def _missing_days(latest: date, today: date) -> list[date]:
    """还缺哪几天：只算到昨天，当天的数据通常次日才产出。"""
    days: list[date] = []
    cursor = latest + timedelta(days=1)
    end = today - timedelta(days=1)
    while cursor <= end and len(days) < 31:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _short(days: list[date], limit: int = 2) -> str:
    if not days:
        return ""
    if len(days) <= limit:
        return "、".join(day.strftime("%m-%d") for day in days)
    return f"{days[0].strftime('%m-%d')} 至 {days[-1].strftime('%m-%d')}"


def build(today: date | None = None) -> dict[str, Any]:
    """汇总所有数据源的覆盖范围，给出结论、缺口与补数建议。"""
    today = today or date.today()
    core = _core_source()
    channels = _core_channels()
    imported = _imported_sources()
    sources = ([core] if core else []) + imported
    with_date = [item for item in sources if item.get("latest")]
    latest = max((item["latest"] for item in with_date), default=None)
    newest = next((item for item in with_date if item.get("latest") == latest), None) if latest else None

    lines: list[str] = []
    if latest is None:
        lines.append("**回答**\n数据库里还没有任何可用的投放数据，导入后我就能直接分析。")
    else:
        core_latest = (core or {}).get("latest") if core else None
        if core_latest and newest and newest["table"] != "ad_stat":
            lead = (
                f"数据库里最新数据到 **{latest.isoformat()}**，来自你导入的「{newest['name']}」"
                f"（{_range_text(newest)}，共 {_num(newest['rows'])} 行）；"
                f"主库广告明细 ad_stat 只到 **{core_latest.isoformat()}**，"
                f"距今天（{today.isoformat()}）已滞后 {(today - core_latest).days} 天。"
            )
        else:
            lead = (
                f"数据库里最新数据到 **{latest.isoformat()}**，距今天（{today.isoformat()}）"
                f"滞后 {(today - latest).days} 天。"
            )
        lines.append(f"**回答**\n{lead}")

    if sources:
        bullets: list[str] = []
        for item in sources:
            extra = f"，{item['imported_at']} 导入" if item.get("imported_at") else ""
            bullets.append(
                f"- {item['name']}（{item['table']}，{item['platform']}）："
                f"{_range_text(item)}，共 {_num(item['rows'])} 行{extra}"
            )
        lines.append("**数据源**\n" + "\n".join(bullets))

    gaps: list[str] = []
    if core and core.get("latest"):
        missing = _missing_days(core["latest"], today)
        if missing:
            gaps.append(
                f"广告投放明细缺 {_short(missing)}（共 {len(missing)} 天），"
                "这几天问抖音 / 快手 / 小红书会取到空结果"
            )
    for item in imported:
        if item.get("latest"):
            missing = _missing_days(item["latest"], today)
            if missing:
                gaps.append(f"「{item['name']}」缺 {_short(missing)}（共 {len(missing)} 天）")
    if gaps:
        # 当天数据一般次日产出，说明口径，避免用户以为漏导
        gaps.append(f"今天的 {today:%m-%d} 数据一般次日产出，暂不计入缺口")
        lines.append("**缺口**\n" + "\n".join(f"- {text}" for text in gaps))

    advice: list[str] = []
    if core and core.get("latest"):
        missing = _missing_days(core["latest"], today)
        if missing:
            advice.append(
                f"补齐 ad_stat 的 {_short(missing)} 明细后再问「最近 7 天」，"
                "否则区间里有一半日期没有数据"
            )
    if newest and core and newest["table"] != "ad_stat":
        advice.append(
            f"只想看「{newest['name']}」覆盖的 {_short(_days_between(newest))} 数据可以直接问，"
            "这部分已经可用"
        )
    if not advice:
        advice.append("数据已更新到今天，可以直接按时间范围提问")
    lines.append("**建议**\n" + "\n".join(f"- {text}" for text in advice))

    rows: list[dict[str, Any]] = []
    if channels:
        # 主库按渠道拆开更有用：能一眼看出是哪个平台断数
        for item in channels:
            rows.append(
                {
                    "数据源": "广告投放明细",
                    "平台": item["label"],
                    "起始日": "",
                    "最新日": item["latest"].isoformat(),
                    "行数": item["rows"],
                    "距今天数": (today - item["latest"]).days,
                }
            )
    else:
        for item in sources:
            if item["table"] != "ad_stat":
                continue
            item_latest = item.get("latest")
            rows.append(
                {
                    "数据源": item["name"],
                    "平台": item["platform"],
                    "起始日": item["start"].isoformat() if item.get("start") else "",
                    "最新日": item_latest.isoformat() if item_latest else "无日期列",
                    "行数": item["rows"],
                    "距今天数": (today - item_latest).days if item_latest else "",
                }
            )
    for item in imported:
        item_latest = item.get("latest")
        rows.append(
            {
                "数据源": item["name"],
                "平台": item["platform"],
                "起始日": item["start"].isoformat() if item.get("start") else "",
                "最新日": item_latest.isoformat() if item_latest else "无日期列",
                "行数": item["rows"],
                "距今天数": (today - item_latest).days if item_latest else "",
            }
        )

    return {
        "report": "\n\n".join(lines),
        "columns": ["数据源", "平台", "起始日", "最新日", "行数", "距今天数"],
        "rows": rows,
        "date_start": min((item["start"] for item in with_date if item.get("start")), default=None),
        "date_end": latest,
        "sources": sources,
    }


def _days_between(source: dict[str, Any]) -> list[date]:
    start, latest = source.get("start"), source.get("latest")
    if not start or not latest:
        return []
    days: list[date] = []
    cursor = start
    while cursor <= latest and len(days) < 40:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days
