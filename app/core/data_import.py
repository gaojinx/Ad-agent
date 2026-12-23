"""真实数据导入：Excel/CSV → 建表（imp_ 前缀）→ 登记动态白名单 → 注入元信息。

让运营把投放后台导出的报表直接变成可自然语言查询的表：
- 列名转写：复用 nodes.COLUMN_ALIASES 反向映射（消耗→cost、日期→stat_date…），
  尽量对齐核心表语义；未命中的中文列退化为 colN，原名保留在表文档里；
- 类型推断：int→BIGINT、float→DOUBLE、日期→DATE/DATETIME、其余 VARCHAR；
- 登记：imported_table 表是 sql_guard 动态白名单的唯一来源（强制 imp_ 前缀）；
- 元信息：向 ad_metric_meta 写表文档行，search_meta 的 DB 分支会全量注入
  prompt，NL2SQL 无需改 yaml 即可看见新表。

安全边界：导入是应用自身的参数化 DDL/DML（RW 账号 + require_settings_token）；
LLM 生成的 SQL 仍只走只读账号，且仍受白名单校验。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import threading
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import bindparam, text

from app.core import db, fact_sync, sql_guard
from app.core import nodes as _nodes

logger = logging.getLogger("ad_agent.data_import")

MAX_COLUMNS = 64
MAX_ROWS = 200_000
MAX_TABLE_NAME_LEN = 60
TABLE_PREFIX = "imp_"
PLATFORM_COLUMN = "platform"
# 平台名 -> 稳定英文表名；不依赖中文转拼音，未知平台用短哈希兜底
_PLATFORM_SLUGS = {
    "巨量引擎": "oceanengine",
    "巨量千川": "qianchuan",
    "抖音": "douyin",
    "快手": "kuaishou",
    "小红书": "xiaohongshu",
    "腾讯广告": "tencent_ads",
    "广点通": "gdt",
    "百度营销": "baidu_marketing",
    "哔哩哔哩": "bilibili",
    "b站": "bilibili",
    "知乎": "zhihu",
    "微博": "weibo",
    "淘宝": "taobao",
    "天猫": "tmall",
    "京东": "jd",
    "拼多多": "pdd",
    "视频号": "wechat_channels",
    "oceanengine": "oceanengine",
    "qianchuan": "qianchuan",
    "douyin": "douyin",
    "kuaishou": "kuaishou",
    "xiaohongshu": "xiaohongshu",
}
# 导入表名禁止触碰的核心前缀（imp_ 之外一律拒绝）
PROTECTED_PREFIXES = ("ad_", "eval_", "chat_", "imported_", "suggestion_", "mysql", "sys")
_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")
# 覆盖导入撤销：被替换旧行快照目录与最大备份行数（超过不备份，该批次不可还原）
_BACKUP_DIR = Path(__file__).resolve().parents[2] / "config" / "import_backups"
_BACKUP_MAX_ROWS = 20000

# 平台报表常见表头 → 语义列名的补充词典（COLUMN_ALIASES 覆盖不到的带单位/别名格式）
_EXTRA_HEADER_ALIASES = {
    "投放日期": "stat_date",
    "统计日期": "stat_date",
    "日期": "stat_date",
    "日": "stat_date",
    "计划名称": "plan_name",
    "计划": "plan_name",
    "广告组": "plan_name",
    "项目": "plan_name",
    "平台": "platform",
    "投放平台": "platform",
    "广告平台": "platform",
    "媒体": "platform",
    "媒体平台": "platform",
    "消耗（元）": "cost",
    "消耗(元)": "cost",
    "花费（元）": "cost",
    "总消耗": "cost",
    "三连投放总消耗": "cost",
    "展示次数": "impression",
    "展示量": "impression",
    "展示": "impression",
    "曝光量": "impression",
    "点击量": "click",
    "点击次数": "click",
    "线索量": "leads",
    "表单提交": "leads",
    "有效线索": "leads",
    "成交金额（元）": "revenue",
    "成交金额(元)": "revenue",
    "支付金额": "revenue",
    "订单提交金额": "revenue",
    "转化数": "conversion",
    "转化量": "conversion",
    # 账号/客户维度：导入后直接用语义列名，避免全部退化成 colN
    "账号id": "account_id",
    "账户id": "account_id",
    "账号名称": "account_name",
    "账户名称": "account_name",
    "客户id": "customer_id",
    "广告主id": "customer_id",
    "客户名称": "customer_name",
    "广告主名称": "customer_name",
}


class DataImportError(ValueError):
    """导入校验失败（文件格式/超限/表名冲突等，可直接作为 400 响应）。"""


# 合计/汇总行：首列（或整行第一个非空单元格）命中即整行跳过
_TOTAL_ROW_RE = re.compile(r"^(合计|总计|小计|汇总|total|sum|grandtotal)\s*[:：]?$", re.IGNORECASE)
_DATE_HINT_RE = re.compile(r"^\d{4}[-/年]\d{1,2}([-/月]\d{1,2})?")
_FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _header_aliases() -> dict[str, str]:
    """COLUMN_ALIASES（中文列→英文）+ 平台报表补充词典。"""
    merged = dict(_nodes.COLUMN_ALIASES)
    merged.update(_EXTRA_HEADER_ALIASES)
    return merged


# 平台导出格式签名：导入预览时自动识别来源平台，给出识别率与导出位置提示
PLATFORM_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "qianchuan",
        "label": "巨量千川 · 投放数据报表",
        "signature": ["投放日期", "计划名称", "消耗", "展示次数", "点击量", "成交金额"],
        "hint": "千川后台「数据 → 数据报表」按计划维度导出 CSV/Excel",
    },
    {
        "id": "oceanengine",
        "label": "巨量引擎 · 计划报表",
        "signature": ["统计日期", "广告组", "展示次数", "点击量", "转化数"],
        "hint": "巨量引擎「报表 → 计划报表」导出",
    },
    {
        "id": "tencent_ads",
        "label": "腾讯广告 · 计划数据报表",
        "signature": ["日期", "花费", "曝光量", "点击量", "表单提交"],
        "hint": "腾讯广告「报表中心 → 计划」导出",
    },
    {
        "id": "kuaishou_magnet",
        "label": "快手磁力引擎 · 数据报表",
        "signature": ["统计日期", "广告组", "消耗", "展示次数"],
        "hint": "磁力引擎「数据报表」导出",
    },
    {
        "id": "generic",
        "label": "通用投放报表",
        "signature": ["日期", "消耗", "展示", "点击"],
        "hint": "通用格式：包含日期与基础量列即可导入，列名按词典自动转写",
    },
]


def detect_platform(headers: list[str]) -> dict[str, Any]:
    """按表头签名识别导出平台；同时给出列名词典命中率，辅助预览界面提示。"""
    normalized = [_normalize_header(str(name)) for name in headers]
    aliases = _header_aliases()
    alias_hits = sum(1 for name in normalized if name in aliases)
    best: dict[str, Any] | None = None
    best_score = 0.0
    for template in PLATFORM_TEMPLATES:
        signature = [_normalize_header(sig) for sig in template["signature"]]
        # 只允许「签名词出现在表头里」的单向包含（表头是签名词的超集），
        # 反向包含会把短表头误判成长签名词；平分时签名列更多的模板更具体、优先
        hits = sum(
            1
            for sig in signature
            if any(sig == name or sig in name for name in normalized)
        )
        score = hits / len(signature) if signature else 0.0
        if score > best_score or (
            score == best_score and best is not None and score > 0
            and len(template["signature"]) > len(best["signature"])
        ):
            best, best_score = template, score
    detected = best if best and best_score >= 0.5 else None
    return {
        "template_id": detected["id"] if detected else "",
        "label": detected["label"] if detected else "未识别（将按通用词典转写列名）",
        "hint": detected["hint"] if detected else "检查表头是否为平台原始导出；也可手动在下一步修正列映射",
        "confidence": round(best_score, 2),
        "alias_hits": alias_hits,
        "alias_total": len(normalized),
        "alias_rate": round(alias_hits / len(normalized), 2) if normalized else 0.0,
    }


# 投放指标字段：语义列名 -> 工坊投放数据表单字段
_METRICS_ROW_FIELDS = {
    "impression": "impressions",
    "click": "clicks",
    "conversion": "conversions",
    "cost": "spend",
    "revenue": "revenue",
    "stat_date": "date",
}
_PASTE_MAX_ROWS = 60


def parse_metrics_row(text: str) -> dict[str, Any]:
    """解析粘贴的平台报表片段（CSV/TSV/Excel 复制），返回表单可用的指标字段。

    支持两种形态：
    - 表头行 + 数据行（平台后台导出/复制）：按列名词典识别字段；
    - 纯数据行（自己整理的顺序数据）：无表头时无法可靠识别，返回提示。
    多个数据行时数值字段求和，日期取最小/最大。
    """
    raw_lines = [line for line in str(text or "").splitlines() if line.strip()]
    if not raw_lines:
        raise DataImportError("没有可解析的内容")

    def _split(line: str) -> list[str]:
        if "\t" in line:
            return [cell.strip() for cell in line.split("\t")]
        return [cell.strip() for cell in next(csv.reader([line]))]

    aliases = _header_aliases()
    header_index = -1
    field_columns: dict[str, int] = {}
    for index, line in enumerate(raw_lines[:5]):
        cells = _split(line)
        hits: dict[str, int] = {}
        for position, cell in enumerate(cells):
            key = aliases.get(_normalize_header(cell), "")
            if key in _METRICS_ROW_FIELDS:
                hits.setdefault(_METRICS_ROW_FIELDS[key], position)
        if len(hits) >= 2:
            header_index = index
            field_columns = hits
            break
    if header_index < 0:
        raise DataImportError(
            "未识别到表头行：请连同表头一起复制（例如从平台后台导出的 CSV 中复制两行），"
            "或确认包含 消耗/展示/点击 等列名"
        )

    numbers = {"impressions": 0.0, "clicks": 0.0, "conversions": 0.0, "spend": 0.0, "revenue": 0.0}
    dates: list[str] = []
    used_rows = 0
    for line in raw_lines[header_index + 1 : header_index + 1 + _PASTE_MAX_ROWS]:
        cells = _split(line)
        if not any(cells):
            continue
        date_pos = field_columns.get("date")
        if date_pos is not None and date_pos < len(cells):
            match = re.search(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}", cells[date_pos])
            if match:
                dates.append(match.group(0).replace("年", "-").replace("月", "-").replace("/", "-"))
        touched = False
        for field, total in numbers.items():
            position = field_columns.get(field)
            if position is None or position >= len(cells):
                continue
            match = re.search(r"-?\d+(?:,\d{3})*(?:\.\d+)?", cells[position])
            if not match:
                continue
            numbers[field] = total + float(match.group(0).replace(",", ""))
            touched = True
        if touched:
            used_rows += 1
    if not used_rows:
        raise DataImportError("表头下没有可识别的数据行")

    def _norm_date(value: str) -> str:
        parts = value.split("-")
        if len(parts) == 3:
            return f"{parts[0]}-{int(parts[1]):02d}-{int(parts[2]):02d}"
        return value

    normalized_dates = sorted({_norm_date(item) for item in dates})
    return {
        "ok": True,
        "rows": used_rows,
        "matched_columns": {field: field for field in field_columns},
        "metrics": {
            "impressions": round(numbers["impressions"]),
            "clicks": round(numbers["clicks"]),
            "conversions": round(numbers["conversions"]),
            "spend": round(numbers["spend"], 2),
            "revenue": round(numbers["revenue"], 2),
        },
        "date_start": normalized_dates[0] if normalized_dates else "",
        "date_end": normalized_dates[-1] if len(normalized_dates) > 1 else (normalized_dates[0] if normalized_dates else ""),
    }


def _normalize_header(name: str) -> str:
    """表头清洗：去空白、去常见单位后缀（(元)/（条）/% 等）再查词典。"""
    cleaned = re.sub(r"[\s\u3000]+", "", str(name))
    cleaned = re.sub(r"[（(]\s*(元|条|次|%|个|毫分|分)\s*[)）]", "", cleaned)
    cleaned = cleaned.rstrip("%")
    return cleaned


def map_columns(
    columns: list[str],
    existing: dict[str, str] | None = None,
) -> list[tuple[str, str, str]]:
    """返回 [(原始列名, 英文列名, 命中方式)]。

    命中方式：existing=沿用同表已登记列 / dict=词典转写 /
    identifier=原文即合法标识符 / fallback=退化 colN。
    fallback 列的原名会写进表文档，供 NL2SQL 理解。

    existing 是「原始表头（已清洗、小写）→ 已存在字段名」的映射：每日导入时
    必须按原始表头复用旧字段，否则新增一列会让 colN 整体错位。
    """
    aliases = _header_aliases()
    existing = existing or {}
    used: set[str] = set()
    result: list[tuple[str, str, str]] = []
    fallback_index = 0
    for original in columns:
        cleaned = _normalize_header(original)
        lowered = cleaned.lower()
        mapped = existing.get(cleaned) or existing.get(lowered) or existing.get(str(original).strip())
        kind = "existing"
        if mapped is None or mapped in used:
            # 表头有别名时（展示量/曝光量、消耗/花费）优先落到旧表已有的语义列，
            # 避免同一天导入因为表头小改而新建一列、旧列留空。
            alias = aliases.get(cleaned) or aliases.get(lowered)
            alias_target = existing.get(alias) if alias else None
            if alias_target is not None and alias_target not in used:
                mapped = alias_target
                kind = "existing"
            else:
                mapped = alias
                kind = "dict"
        if mapped is None and _IDENTIFIER_RE.match(lowered):
            mapped = lowered
            kind = "identifier"
        if mapped is None or mapped in used:
            fallback_index += 1
            mapped = f"col{fallback_index}"
            while mapped in used:
                fallback_index += 1
                mapped = f"col{fallback_index}"
            kind = "fallback"
        used.add(mapped)
        result.append((str(original), mapped, kind))
    return result


def _infer_sql_type(series: pd.Series) -> tuple[str, str]:
    """推断 (SQL 类型, 人类可读说明)。"""
    non_null = series.dropna()
    if non_null.empty:
        return "VARCHAR(255)", "文本"
    if pd.api.types.is_datetime64_any_dtype(series):
        has_time = bool(
            (non_null.dt.normalize() != non_null.dt).any()
        ) if hasattr(non_null.dt, "normalize") else False
        return ("DATETIME", "日期时间") if has_time else ("DATE", "日期")
    if pd.api.types.is_integer_dtype(series):
        return "BIGINT", "整数"
    if pd.api.types.is_float_dtype(series):
        return "DOUBLE", "小数"
    # 字符串列：尝试日期嗅探（成功率 >90% 才认定）
    sample = non_null.astype(str).head(200)
    try:
        parsed = pd.to_datetime(sample, errors="coerce", format="mixed")
    except (ValueError, TypeError):
        try:
            parsed = pd.to_datetime(sample, errors="coerce")
        except (ValueError, TypeError):
            parsed = None
    if parsed is not None and parsed.notna().mean() > 0.9:
        has_time = any(
            (value.hour or value.minute or value.second) for value in parsed.dropna()
        )
        return ("DATETIME", "日期时间") if has_time else ("DATE", "日期")
    max_len = max((len(str(value)) for value in non_null.head(5000)), default=8)
    return f"VARCHAR({min(max(int(max_len * 1.5), 32), 512)})", "文本"


def _sanitize_table_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", (name or "").strip()).strip("_").lower()
    cleaned = re.sub(r"_+", "_", cleaned)
    # 用户可能自带 imp_ 前缀：先剥掉再统一加，避免 imp_imp_xxx 叠加
    # （同名导入应命中"表已存在"校验，而不是静默建一张新表）
    while cleaned.startswith(TABLE_PREFIX):
        cleaned = cleaned[len(TABLE_PREFIX):]
    cleaned = cleaned.strip("_")[: MAX_TABLE_NAME_LEN - len(TABLE_PREFIX)].strip("_")
    if not cleaned or not re.match(r"^[a-z]", cleaned or ""):
        cleaned = "data"
    return f"{TABLE_PREFIX}{cleaned}"


def _platform_slug(platform: str) -> str:
    """平台名转稳定表名片段：内置映射优先，纯英文直接复用，未知中文用短哈希。"""
    raw = re.sub(r"\s+", "", platform or "").strip().lower()
    if raw in _PLATFORM_SLUGS:
        return _PLATFORM_SLUGS[raw]
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    if re.fullmatch(r"[a-z0-9_]+", raw or ""):
        return raw[:40]
    ascii_slug = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    # 中英混合名不能只取英文前缀（否则「UI测试平台」「UI另一个平台」会撞表）
    if ascii_slug:
        return f"{ascii_slug[:31]}_{digest}"
    return f"platform_{digest}"


def _platform_table_name(platform: str) -> str:
    return _sanitize_table_name(f"{TABLE_PREFIX}{_platform_slug(platform)}")


def _clean_cell_text(value: Any) -> str:
    """单元格 → 去空白文本；None / NaN 视为空串。"""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text_value = str(value).strip()
    if text_value.lower().startswith("unnamed:"):
        return ""
    return text_value


def _dedupe_columns(columns: list[Any]) -> list[str]:
    """原始表头清洗：空表头补「列N」，重名追加 _2/_3 保证唯一。"""
    result: list[str] = []
    seen: dict[str, int] = {}
    for index, raw in enumerate(columns):
        name = _clean_cell_text(raw) or f"列{index + 1}"
        count = seen.get(name, 0)
        seen[name] = count + 1
        result.append(name if count == 0 else f"{name}_{count + 1}")
    return result


def _json_cell(value: Any) -> Any:
    """预览单元格 JSON 化：日期转 ISO 字符串、NaN 转 None、numpy 标量转原生类型。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "item"):
        try:
            return value.item()
        except (TypeError, ValueError):
            pass
    return value if isinstance(value, (int, float, str, bool)) else str(value)


def _read_raw(filename: str, content: bytes, sheet_name: str | None = None):
    """读文件为无表头原始矩阵：返回 (kind, sheet_names, chosen_sheet, DataFrame)。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        try:
            book = pd.ExcelFile(io.BytesIO(content))
        except Exception as exc:
            raise DataImportError(f"文件解析失败：{exc}") from exc
        sheets = [str(name) for name in book.sheet_names]
        if not sheets:
            raise DataImportError("工作簿里没有工作表")
        if sheet_name and sheet_name not in sheets:
            raise DataImportError(
                f"工作表「{sheet_name}」不存在，可选：{'、'.join(sheets[:10])}"
            )
        chosen = sheet_name or sheets[0]
        try:
            raw = pd.read_excel(io.BytesIO(content), sheet_name=chosen, header=None)
        except Exception as exc:
            raise DataImportError(f"工作表「{chosen}」解析失败：{exc}") from exc
        return "excel", sheets, chosen, raw
    text = content.decode("utf-8-sig") if _is_utf8(content) else _decode_any(content)
    try:
        raw = pd.read_csv(io.StringIO(text), sep=None, engine="python", header=None)
    except Exception as exc:
        raise DataImportError(f"文件解析失败：{exc}") from exc
    return "csv", ["CSV"], "CSV", raw


def _guess_header_row(raw: pd.DataFrame, scan: int = 15) -> int:
    """在前 15 行里找非空单元格最多、且最早出现的那一行作为表头行（0 基）。

    平台后台导出的报表常带一行标题说明（仅 1 个非空单元格）或空行，
    默认第一行当表头会把「2026年12月投放报表」当成唯一列名。
    """
    if raw.empty:
        return 0
    limit = min(len(raw), max(1, scan))
    scores = [
        sum(1 for value in raw.iloc[index] if _clean_cell_text(value))
        for index in range(limit)
    ]
    best = max(scores) if scores else 0
    if best < 2:
        return 0
    for index, score in enumerate(scores):
        if score >= best:
            return index
    return 0


def _detect_total_rows(frame: pd.DataFrame) -> list[int]:
    """检测合计/汇总行（0 基位置）：每行看第一个非空单元格是否命中合计词。"""
    hits: list[int] = []
    for index, row in enumerate(frame.itertuples(index=False, name=None)):
        for value in row:
            text_value = re.sub(r"\s+", "", _clean_cell_text(value))
            if not text_value:
                continue
            if _TOTAL_ROW_RE.match(text_value):
                hits.append(index)
            break
    return hits


def _drop_total_rows(frame: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """去掉合计/汇总行，避免把汇总行当明细入库、重复计数。"""
    hits = set(_detect_total_rows(frame))
    if not hits:
        return frame, 0
    kept = frame.drop(index=frame.index[list(hits)]).reset_index(drop=True)
    return kept, len(hits)


def _validate_field_name(name: str) -> str:
    cleaned = (name or "").strip().lower()
    if not cleaned or len(cleaned) > 60 or not _FIELD_NAME_RE.match(cleaned):
        raise DataImportError(
            f"目标字段名「{name}」不合法：需以小写字母开头，只能包含小写字母、数字和下划线，最长 60 个字符"
        )
    return cleaned


def _apply_column_overrides(
    columns: list[tuple[str, str, str]],
    column_map: dict[str, str] | None,
) -> list[tuple[str, str, str]]:
    """把用户在预览里确认/修改的「原列名 → 目标字段」映射应用上去。"""
    if not column_map:
        return columns
    normalized: dict[str, str] = {}
    for key, value in column_map.items():
        if value is None or not str(value).strip():
            continue
        normalized[str(key).strip()] = _validate_field_name(str(value))
    if not normalized:
        return columns
    result: list[tuple[str, str, str]] = []
    for original, mapped, kind in columns:
        target = normalized.get(original)
        if target is None:
            target = normalized.get(_normalize_header(original))
        if target is not None and target != mapped:
            mapped, kind = target, "custom"
        result.append((original, mapped, kind))
    names = [mapped for _original, mapped, _kind in result]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise DataImportError(
            f"目标字段名重复：{'、'.join(duplicates)}，每个字段名只能对应一列"
        )
    return result


def _read_dataframe(
    filename: str,
    content: bytes,
    *,
    sheet_name: str | None = None,
    header_row: int | None = None,
) -> pd.DataFrame:
    suffix = Path(filename or "").suffix.lower()
    try:
        if suffix in {".xlsx", ".xls"}:
            book = pd.ExcelFile(io.BytesIO(content))
            sheets = [str(name) for name in book.sheet_names]
            if sheet_name and sheet_name not in sheets:
                raise DataImportError(
                    f"工作表「{sheet_name}」不存在，可选：{'、'.join(sheets[:10])}"
                )
            if header_row is not None and header_row < 0:
                raise DataImportError("表头行不能为负数")
            chosen = sheet_name or (sheets[0] if sheets else 0)
            dataframe = pd.read_excel(
                io.BytesIO(content),
                sheet_name=chosen,
                header=header_row if header_row is not None else 0,
            )
        else:
            text = content.decode("utf-8-sig") if _is_utf8(content) else _decode_any(content)
            if header_row is not None and header_row > 0:
                raw = pd.read_csv(io.StringIO(text), sep=None, engine="python", header=None)
                if header_row >= len(raw):
                    raise DataImportError(f"表头行（第 {header_row + 1} 行）超出文件行数")
                columns = _dedupe_columns(list(raw.iloc[header_row]))
                dataframe = raw.iloc[header_row + 1 :].copy()
                dataframe.columns = columns
                dataframe = dataframe.reset_index(drop=True)
            else:
                dataframe = pd.read_csv(io.StringIO(text), sep=None, engine="python")
    except DataImportError:
        raise
    except Exception as exc:
        raise DataImportError(f"文件解析失败：{exc}") from exc
    dataframe = dataframe.dropna(how="all")
    if dataframe.empty:
        raise DataImportError("文件没有可导入的数据行")
    return dataframe


def _looks_like_date_series(series: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(series):
        return True
    values = [_clean_cell_text(value) for value in series.head(50)]
    values = [value for value in values if value]
    if not values:
        return False
    hits = sum(1 for value in values if _DATE_HINT_RE.match(value))
    return hits / len(values) >= 0.8


def _guess_date_column(
    frame: pd.DataFrame, mapping: list[tuple[str, str, str]]
) -> str | None:
    """按日期列语义名或样本值判断哪一列是日期列。"""
    for index, (_original, mapped, _kind) in enumerate(mapping):
        if mapped in {"stat_date", "date", "dt"} and index < len(frame.columns):
            return mapped
    for index, (_original, mapped, _kind) in enumerate(mapping):
        if index < len(frame.columns) and _looks_like_date_series(frame.iloc[:, index]):
            return mapped
    return None


_QUALITY_FIELD_LABELS: dict[str, str] = {
    "cost": "消耗",
    "impression": "曝光/展示",
    "click": "点击",
    "ctr": "点击率",
    "cvr": "转化率",
    "cpm": "千次曝光成本",
    "cpl": "线索成本",
    "conversion": "转化数",
    "leads": "线索数",
    "revenue": "成交金额",
    "roi": "投产比",
}


def _preview_quality(
    frame: pd.DataFrame,
    total_rows: list[int],
    mapping: list[tuple[str, str, str]],
    date_column: str | None,
) -> dict[str, Any]:
    """导入前数据质量自检：日期范围/异常日期/重复行/数值列脏数据，仅提示不改数据。"""
    kept = frame.drop(index=[idx for idx in total_rows if idx in frame.index]) if total_rows else frame
    quality: dict[str, Any] = {
        "data_rows": int(len(kept)),
        "date_start": "",
        "date_end": "",
        "missing_date_rows": 0,
        "invalid_date_rows": 0,
        "future_date_rows": 0,
        "missing_days": 0,
        "duplicate_rows": 0,
        "invalid_numeric": [],
        "negative_values": [],
    }
    if kept.empty:
        return quality
    mapped_originals = {mapped: original for original, mapped, _kind in mapping}
    if date_column and date_column in mapped_originals and mapped_originals[date_column] in kept.columns:
        raw_dates = kept[mapped_originals[date_column]]
        empty_mask = raw_dates.isna() | (raw_dates.astype("string").fillna("").str.strip() == "")
        try:
            parsed = pd.to_datetime(raw_dates, errors="coerce", format="mixed")
        except Exception:  # noqa: BLE001 - 混合类型回退通用解析
            parsed = pd.to_datetime(raw_dates, errors="coerce")
        if isinstance(parsed, pd.Series):
            valid = parsed.dropna()
            quality["missing_date_rows"] = int(empty_mask.sum())
            quality["invalid_date_rows"] = int((parsed.isna() & ~empty_mask).sum())
            if not valid.empty:
                days = valid.dt.date
                today = date.today()
                quality["date_start"] = days.min().isoformat()
                quality["date_end"] = days.max().isoformat()
                quality["future_date_rows"] = int((days > today).sum())
                span_days = (days.max() - days.min()).days + 1
                distinct_days = len(set(days.tolist()))
                # 日期跨度超过一年（通常是日期列错位或混入异常年份）时缺天数无参考意义，不做提示
                if distinct_days < span_days <= 366:
                    quality["missing_days"] = int(span_days - distinct_days)
    try:
        quality["duplicate_rows"] = int(kept.duplicated().sum())
    except Exception:  # noqa: BLE001 - 含不可哈希值时跳过重复检测
        quality["duplicate_rows"] = 0
    invalid_numeric: list[dict[str, Any]] = []
    negative_values: list[dict[str, Any]] = []
    for field_name, label in _QUALITY_FIELD_LABELS.items():
        original = mapped_originals.get(field_name)
        if not original or original not in kept.columns:
            continue
        text_s = kept[original].astype("string").fillna("").str.strip()
        non_empty = text_s != ""
        normalized = text_s.str.replace(",", "", regex=False).str.replace("，", "", regex=False).str.rstrip("%")
        coerced = pd.to_numeric(normalized, errors="coerce")
        bad_count = int((non_empty & coerced.isna()).sum())
        neg_count = int((coerced < 0).sum())
        if bad_count > 0:
            invalid_numeric.append({"field": field_name, "label": label, "count": bad_count})
        if neg_count > 0:
            negative_values.append({"field": field_name, "label": label, "count": neg_count})
    quality["invalid_numeric"] = invalid_numeric
    quality["negative_values"] = negative_values
    return quality


def _preview_dates(
    frame: pd.DataFrame,
    total_rows: list[int],
    mapping: list[tuple[str, str, str]],
    date_column: str | None,
) -> list[date]:
    kept = frame.drop(index=[idx for idx in total_rows if idx in frame.index]) if total_rows else frame
    if kept.empty or not date_column:
        return []
    mapped_originals = {mapped: original for original, mapped, _kind in mapping}
    original = mapped_originals.get(date_column)
    if not original or original not in kept.columns:
        return []
    try:
        parsed = pd.to_datetime(kept[original], errors="coerce", format="mixed")
    except Exception:  # noqa: BLE001 - 混合类型回退通用解析
        parsed = pd.to_datetime(kept[original], errors="coerce")
    if not isinstance(parsed, pd.Series):
        return []
    return sorted({value.date() for value in parsed.dropna()})


def _preview_overlap(
    platform: str,
    table_name: str,
    date_column: str | None,
    dates: list[date],
) -> dict[str, Any] | None:
    """预览时估算合并导入会覆盖掉多少行旧数据（仅提示，不修改数据）。"""
    platform = (platform or "").strip()
    if not platform or not date_column or not dates:
        return None
    try:
        conn_engine = db.get_rw_engine()
        with conn_engine.connect() as conn:
            target = _resolve_merge_target(conn, platform, (table_name or "").strip())
            if not target or not _table_exists(conn, target):
                return None
            schema = _table_columns(conn, target)
            if date_column not in schema or PLATFORM_COLUMN not in schema:
                return None
            col_type = str(schema.get(date_column, "")).upper()
            # 与 _import_merge 的日期过滤表达式保持一致（DATE 列直接用列，其余用 DATE()）
            date_expr = f"`{date_column}`" if col_type == "DATE" else f"DATE(`{date_column}`)"
            sql = text(
                f"SELECT COUNT(*) FROM `{target}` WHERE `{PLATFORM_COLUMN}` = :p "
                f"AND {date_expr} IN :dates"
            ).bindparams(bindparam("dates", expanding=True))
            rows = int(conn.execute(sql, {"p": platform, "dates": [day.isoformat() for day in dates]}).scalar() or 0)
            return {
                "table_name": target,
                "rows": rows,
                "dates": [day.isoformat() for day in dates],
            }
    except Exception:  # noqa: BLE001 - 数据库不可用或表结构不匹配时不做覆盖提示
        return None


def _existing_map_for_preview(platform: str, table_name: str) -> dict[str, str]:
    """预览时尽量沿用目标表已登记字段（表不存在或 DB 不可用时返回空映射）。"""
    if not platform.strip() and not table_name.strip():
        return {}
    try:
        conn_engine = db.get_rw_engine()
        with conn_engine.connect() as conn:
            target = _resolve_merge_target(conn, platform.strip(), table_name.strip())
            if not target:
                return {}
            return _existing_original_map(_registry_row(conn, target))
    except Exception:
        return {}


def preview_import_file(
    filename: str,
    content: bytes,
    *,
    sheet_name: str | None = None,
    header_row: int | None = None,
    platform: str = "",
    table_name: str = "",
) -> dict[str, Any]:
    """导入前预览：多 Sheet 列表、原始前 12 行、表头行候选、列映射建议与样例数据。

    前端用这份结果渲染「选 Sheet / 选表头行 / 确认列映射 / 是否跳过合计行」确认界面，
    用户确认后再把同样的选项传给 import_table，避免猜错表头导致建出错误的表。
    """
    if len(content) > 10 * 1024 * 1024:
        raise DataImportError("文件超过 10MB 限制")
    kind, sheets, chosen, raw = _read_raw(filename, content, sheet_name)
    if raw is None or raw.dropna(how="all").empty:
        raise DataImportError("文件没有可导入的数据行")
    # 注意：不要先 dropna 掉空行——表头行号要按文件原始行序计算，
    # 否则预览选出的行号传回 pd.read_excel(header=N) 会错位。
    if len(raw.columns) > MAX_COLUMNS:
        raise DataImportError(f"列数 {len(raw.columns)} 超过上限 {MAX_COLUMNS}")
    guessed_header = _guess_header_row(raw)
    if header_row is None:
        header_row = guessed_header
    if header_row < 0 or header_row >= len(raw):
        raise DataImportError(f"表头行（第 {header_row + 1} 行）超出文件范围（共 {len(raw)} 行）")

    columns = _dedupe_columns(list(raw.iloc[header_row]))
    data = raw.iloc[header_row + 1 :].copy()
    data.columns = columns
    data = data.dropna(how="all").reset_index(drop=True)
    total_rows = _detect_total_rows(data)

    existing = _existing_map_for_preview(platform, table_name)
    mapping = map_columns(columns, existing=existing)
    date_column = _guess_date_column(data, mapping)

    warnings: list[str] = []
    data_rows = len(data) - len(total_rows)
    if data_rows <= 0:
        warnings.append("表头行之后没有数据行，请确认表头行是否选对")
    if not date_column:
        warnings.append(
            "未识别到日期列：按平台合并导入需要日期列，可把日期列的目标字段改为 stat_date"
        )
    quality = _preview_quality(data, total_rows, mapping, date_column)
    if quality["invalid_date_rows"]:
        warnings.append(f"日期列有 {quality['invalid_date_rows']} 行无法识别，合并导入时这些行会被跳过")
    if quality["future_date_rows"]:
        warnings.append(f"有 {quality['future_date_rows']} 行日期晚于今天，请确认日期列是否选对")
    if quality["duplicate_rows"]:
        warnings.append(f"有 {quality['duplicate_rows']} 行与其它行完全相同，导入后会重复计入")
    if quality["invalid_numeric"]:
        detail = "、".join(f"{item['label']} {item['count']} 个" for item in quality["invalid_numeric"][:4])
        warnings.append(f"数值列含非数值内容（{detail}），导入时按空值处理")
    if quality["negative_values"]:
        detail = "、".join(f"{item['label']} {item['count']} 个" for item in quality["negative_values"][:4])
        warnings.append(f"数值列含负数（{detail}），请确认是冲抵还是填错")
    overlap = _preview_overlap(
        platform,
        table_name,
        date_column,
        _preview_dates(data, total_rows, mapping, date_column),
    )
    if overlap and overlap["rows"] > 0:
        warnings.append(
            f"目标表 {overlap['table_name']} 在这些日期已有 {overlap['rows']} 行旧数据，"
            "导入后将按“平台+日期”覆盖；系统会自动备份被替换的旧行，可在「导入记录」里撤销"
        )

    raw_rows = [
        [_json_cell(value) for value in row]
        for row in raw.head(12).itertuples(index=False, name=None)
    ]
    sample_rows = [
        [_json_cell(value) for value in row]
        for row in data.head(8).itertuples(index=False, name=None)
    ]
    return {
        "filename": filename or "",
        "kind": kind,
        "platform_detect": detect_platform(columns),
        "sheets": [{"name": name} for name in sheets],
        "sheet": chosen,
        "header_row": int(header_row),
        "header_row_guessed": bool(header_row == guessed_header),
        "raw_rows": raw_rows,
        "columns": columns,
        "mapping": [
            {"original": original, "name": mapped, "hit": hit}
            for original, mapped, hit in mapping
        ],
        "sample_rows": sample_rows,
        "row_count": len(data),
        "data_rows": max(data_rows, 0),
        "total_rows": len(total_rows),
        "date_column": date_column,
        "quality": quality,
        "overlap": overlap,
        "warnings": warnings,
    }


def _is_utf8(content: bytes) -> bool:
    try:
        content.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _decode_any(content: bytes) -> str:
    for encoding in ("gb18030", "utf-8"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


_registry_ready = False


def _ensure_registry(engine=None) -> None:
    """建登记表并补齐新列（幂等，进程内只跑一次 DDL）。"""
    global _registry_ready
    if _registry_ready:
        return
    conn_engine = engine or db.get_rw_engine()
    with conn_engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS imported_table ("
                " table_name VARCHAR(64) PRIMARY KEY COMMENT '恒为 imp_ 前缀',"
                " display_name VARCHAR(128) NOT NULL DEFAULT '',"
                " description TEXT,"
                " source_file VARCHAR(255) DEFAULT '',"
                " row_count INT NOT NULL DEFAULT 0,"
                " columns_json JSON NULL COMMENT '列映射 [{name, original, type}]',"
                " platform VARCHAR(64) NOT NULL DEFAULT '' COMMENT '所属平台',"
                " last_import_at DATETIME NULL COMMENT '最近一次导入时间',"
                " created_at DATETIME DEFAULT CURRENT_TIMESTAMP"
                ") COMMENT='数据导入登记（sql_guard 动态白名单来源）'"
            )
        )
        # 旧库补列（列已存在时报错吞掉；MySQL DDL 自动提交，不污染事务）
        for ddl in (
            "ALTER TABLE imported_table ADD COLUMN columns_json JSON NULL "
            "COMMENT '列映射 [{name, original, type}]'",
            "ALTER TABLE imported_table ADD COLUMN platform VARCHAR(64) NOT NULL DEFAULT '' "
            "COMMENT '所属平台'",
            "ALTER TABLE imported_table ADD COLUMN last_import_at DATETIME NULL "
            "COMMENT '最近一次导入时间'",
        ):
            try:
                conn.execute(text(ddl))
            except Exception:
                pass
        _registry_ready = True


def _table_exists(conn, table_name: str) -> bool:
    from app.config import get_settings

    row = conn.execute(
        text(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = :db AND table_name = :t LIMIT 1"
        ),
        {"db": get_settings().mysql_db, "t": table_name},
    ).scalar()
    return bool(row)


def _table_columns(conn, table_name: str) -> dict[str, str]:
    """information_schema 字段 -> 类型（如 VARCHAR(42) / DATE / DOUBLE）。"""
    from app.config import get_settings

    rows = conn.execute(
        text(
            "SELECT column_name, column_type FROM information_schema.columns "
            "WHERE table_schema = :db AND table_name = :t ORDER BY ordinal_position"
        ),
        {"db": get_settings().mysql_db, "t": table_name},
    ).all()
    return {str(row[0]): str(row[1]).upper() for row in rows}


def _registry_row(conn, table_name: str) -> dict[str, Any] | None:
    row = (
        conn.execute(
            text(
                "SELECT table_name, display_name, description, source_file, row_count, "
                "columns_json, platform FROM imported_table WHERE table_name = :t"
            ),
            {"t": table_name},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _registry_columns(reg: dict[str, Any] | None) -> dict[str, dict[str, str]]:
    """登记行 columns_json -> {字段名: {name, original, type}}。"""
    items: Any = None
    if reg and reg.get("columns_json"):
        try:
            items = (
                json.loads(reg["columns_json"])
                if isinstance(reg["columns_json"], str)
                else reg["columns_json"]
            )
        except (TypeError, ValueError):
            items = None
    result: dict[str, dict[str, str]] = {}
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            result[name] = {
                "name": name,
                "original": str(item.get("original") or name),
                "type": str(item.get("type") or "").upper(),
            }
    return result


def _existing_original_map(reg: dict[str, Any] | None) -> dict[str, str]:
    """原始表头（清洗后）-> 旧字段名；兼容只有表文档的旧登记行。"""
    aliases = _header_aliases()
    mapping: dict[str, str] = {}

    def add(name: str, original: str) -> None:
        normalized = _normalize_header(original)
        mapping[normalized] = name
        mapping[normalized.lower()] = name
        # 旧列名可能带单位/多段说明（如「展示量；曝光量，按展示次数使用」），
        # 把其中包含的词典别名也指向同一列；每日文件表头小改时仍复用旧列。
        for alias, canonical in aliases.items():
            alias_norm = _normalize_header(alias)
            if len(alias_norm) >= 2 and alias_norm in normalized:
                mapping.setdefault(canonical, name)

    for name, meta in _registry_columns(reg).items():
        original = str(meta.get("original") or "").strip()
        if original:
            add(name, original)
    if mapping:
        return mapping
    # 旧表没有 columns_json 时，从 description 的「原列名：X」反推
    labels = _column_labels(None, reg.get("description") if reg else None)
    for name, original in labels.items():
        add(name, original)
    return mapping


def _resolve_merge_target(conn, platform: str, table_name: str) -> str:
    """平台已有登记表则复用；否则按平台生成稳定表名。"""
    if table_name.strip():
        return _sanitize_table_name(table_name.strip())
    registered = conn.execute(
        text(
            "SELECT table_name FROM imported_table WHERE platform = :p "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"p": platform},
    ).scalar()
    if registered:
        return str(registered)
    return _platform_table_name(platform)


def build_table_doc(
    display_name: str,
    source_file: str,
    row_count: int,
    columns: list[tuple[str, str, str]],
    sql_types: dict[str, str],
    date_column: str | None,
    *,
    platform: str = "",
    dates: list[str] | None = None,
) -> str:
    """表文档：进 ad_metric_meta.definition，search_meta 会全量注入 prompt。"""
    prefix = f"平台 {platform}，" if platform else ""
    lines = [f"{display_name}：{prefix}由文件 {source_file} 导入，共 {row_count} 行。"]
    if date_column:
        lines.append(
            f"时间列：{date_column}（DATE，格式 YYYY-MM-DD）；"
            "相对时间一律使用[已解析时间范围]给出的日期区间，禁止把中文时间词写进 SQL。"
        )
    else:
        lines.append("无日期列，请按具体值过滤，不要写时间范围条件。")
    if platform and date_column:
        lines.append(
            "同一平台按日期合并：重复导入同一天会覆盖该日期的旧数据，不同日期自动追加；"
            "查询整张表即可得到该平台连续日期的数据。"
        )
    if dates:
        lines.append(f"最近一次导入覆盖日期：{', '.join(dates[:31])}。")
    lines.append("字段：")
    for original, mapped, kind in columns:
        note = f"（原列名：{original}）" if kind in {"dict", "fallback"} else ""
        label = _LABELS.get(sql_types[mapped], sql_types[mapped])
        lines.append(f"  {mapped} {label}{note}")
    return "\n".join(lines)


_LABELS = {"BIGINT": "整数", "DOUBLE": "小数", "DATE": "日期", "DATETIME": "日期时间"}


def _varchar_size(sql_type: str) -> int:
    match = re.search(r"\((\d+)\)", sql_type or "")
    return int(match.group(1)) if match else 255


def _reconcile_type(existing: str, inferred: str) -> str:
    """同表字段类型演进：只做不会丢精度的加宽，其余沿用旧类型。"""
    old = (existing or "").upper()
    new = (inferred or "").upper()
    if not old:
        return new or "VARCHAR(255)"
    if old.startswith("VARCHAR"):
        old_size = _varchar_size(old)
        new_size = _varchar_size(new) if new.startswith("VARCHAR") else 255
        return f"VARCHAR({max(old_size, new_size)})"
    if old == "BIGINT" and new in {"DOUBLE", "DECIMAL"}:
        return "DOUBLE"
    if old in {"DATE", "DATETIME"} and new == "DATETIME":
        return "DATETIME"
    if old in {"DOUBLE", "DECIMAL"} and new == "BIGINT":
        return old
    return old


def _coerce_number(value: Any, *, integer: bool) -> int | float | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, bool):
        return int(value)
    text_value = str(value).strip().replace(",", "").replace("，", "")
    if text_value.endswith("%"):
        text_value = text_value[:-1]
        number = float(text_value) / 100
    else:
        number = float(text_value)
    return int(number) if integer else number


def _cell_value(value: Any, sql_type: str) -> Any:
    """把 pandas 值转成可参数化绑定的原生 Python 值。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    upper = (sql_type or "").upper()
    if upper in {"BIGINT", "INT", "INTEGER"}:
        return _coerce_number(value, integer=True)
    if upper.startswith(("DOUBLE", "DECIMAL", "FLOAT")):
        return _coerce_number(value, integer=False)
    if isinstance(value, pd.Timestamp):
        return value.date() if upper == "DATE" else value.to_pydatetime()
    if isinstance(value, (date, datetime)):
        return value
    if upper in {"DATE", "DATETIME"}:
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.isna(parsed):
            raise ValueError(f"无法识别日期 {value!r}")
        return parsed.date() if upper == "DATE" else parsed.to_pydatetime()
    if hasattr(value, "item"):
        return value.item()
    return value


def _validate_target(target: str) -> None:
    for prefix in PROTECTED_PREFIXES:
        if target.startswith(prefix):
            raise DataImportError(f"表名 {target} 触碰保留前缀 {prefix}，请换一个名字")
    if target in sql_guard.BASE_ALLOWED_TABLES:
        raise DataImportError(f"表名 {target} 与核心表冲突，请换一个名字")


def _normalize_platform_values(series: pd.Series, platform: str) -> pd.Series:
    values = series.astype("string").fillna("").astype(str).str.strip()
    if platform:
        bad = sorted({value for value in values if value and value != platform})
        if bad:
            shown = "、".join(bad[:3])
            raise DataImportError(
                f"文件里包含其他平台（{shown}）；一个平台请单独导入，避免混进同一张表"
            )
        values = values.mask(values == "", platform)
    too_long = values.map(lambda value: len(value) > 64)
    if bool(too_long.any()):
        raise DataImportError("平台名超过 64 个字符，请缩短后再导入")
    return values


def _insert_frame(
    conn,
    target: str,
    names: list[str],
    frame: pd.DataFrame,
    sql_types: dict[str, str],
) -> None:
    if not names:
        return
    insert_sql = (
        f"INSERT INTO `{target}` ({', '.join(f'`{name}`' for name in names)}) "
        f"VALUES ({', '.join(f':{name}' for name in names)})"
    )
    batch: list[dict[str, Any]] = []
    for raw_row in frame[names].itertuples(index=False, name=None):
        row: dict[str, Any] = {}
        for name, value in zip(names, raw_row):
            try:
                row[name] = _cell_value(value, sql_types[name])
            except (TypeError, ValueError) as exc:
                raise DataImportError(f"列 {name} 的值 {value!r} 无法转换：{exc}") from exc
        batch.append(row)
        if len(batch) >= 1000:
            conn.execute(text(insert_sql), batch)
            batch = []
    if batch:
        conn.execute(text(insert_sql), batch)


def _merge_columns_meta(
    existing_schema: dict[str, str],
    registry_columns: dict[str, dict[str, str]],
    incoming: list[tuple[str, str, str]],
    sql_types: dict[str, str],
) -> list[tuple[str, str, str]]:
    """把旧表字段与本次文件字段合并成完整字段清单（供表文档/预览说明）。"""
    incoming_map = {mapped: (original, kind) for original, mapped, kind in incoming}
    ordered = list(existing_schema.keys())
    for _original, mapped, _kind in incoming:
        if mapped not in ordered:
            ordered.append(mapped)
    result: list[tuple[str, str, str]] = []
    for name in ordered:
        if name in incoming_map:
            original, kind = incoming_map[name]
        else:
            original = str(registry_columns.get(name, {}).get("original") or name)
            kind = "dict" if original != name else "identifier"
        result.append((original, name, kind))
    return result


def _import_merge(
    filename: str,
    dataframe: pd.DataFrame,
    *,
    table_name: str,
    display_name: str,
    platform: str,
    engine=None,
    column_map: dict[str, str] | None = None,
    sheet_name: str = "",
    operator: str = "",
) -> dict[str, Any]:
    """按“平台 + 日期”增量合并：同一天旧数据先删后插，新日期直接追加。"""
    conn_engine = engine or db.get_rw_engine()
    _ensure_registry(conn_engine)
    platform = (platform or "").strip()

    with conn_engine.begin() as conn:
        target = _resolve_merge_target(conn, platform, table_name)
        _validate_target(target)
        exists = _table_exists(conn, target)
        existing_schema = _table_columns(conn, target) if exists else {}
        registry = _registry_row(conn, target) if exists else None
        registry_columns = _registry_columns(registry)
        registered_platform = str((registry or {}).get("platform") or "").strip()
        if platform and registered_platform and platform != registered_platform:
            raise DataImportError(
                f"表 {target} 已属于平台「{registered_platform}」，不能导入「{platform}」；"
                "请选择正确的目标表或更换平台名"
            )
        if not platform and registered_platform:
            platform = registered_platform
        if not platform:
            raise DataImportError("合并导入需要填写平台名，才能把同一平台的数据归到一张表")

        incoming = map_columns(
            [str(column) for column in dataframe.columns],
            existing=_existing_original_map(registry),
        )
        incoming = _apply_column_overrides(incoming, column_map)
        mapped_names = [mapped for _original, mapped, _kind in incoming]
        work = dataframe.copy()
        work.columns = mapped_names

        has_platform_column = PLATFORM_COLUMN in mapped_names
        if has_platform_column:
            work[PLATFORM_COLUMN] = _normalize_platform_values(work[PLATFORM_COLUMN], platform)
        else:
            # 文件没有平台列时自动补一列，后续每日导入靠它和日期定位
            work[PLATFORM_COLUMN] = platform
            incoming.append(("平台", PLATFORM_COLUMN, "dict"))
            mapped_names.append(PLATFORM_COLUMN)

        # 旧表已有平台列时，先校验库内是否混入了别的平台
        if exists and PLATFORM_COLUMN in existing_schema:
            bad_platform = conn.execute(
                text(
                    f"SELECT DISTINCT `{PLATFORM_COLUMN}` FROM `{target}` "
                    f"WHERE `{PLATFORM_COLUMN}` IS NOT NULL AND `{PLATFORM_COLUMN}` <> '' "
                    f"AND `{PLATFORM_COLUMN}` <> :p LIMIT 3"
                ),
                {"p": platform},
            ).scalars().all()
            if bad_platform:
                shown = "、".join(str(item) for item in bad_platform)
                raise DataImportError(
                    f"表 {target} 里已有其他平台的数据（{shown}），"
                    "一个平台请使用一张表，避免按日期覆盖时误删"
                )

        sql_types: dict[str, str] = {}
        for index, (_original, mapped, _kind) in enumerate(incoming):
            inferred, _note = _infer_sql_type(work.iloc[:, index])
            if mapped == PLATFORM_COLUMN:
                sql_types[mapped] = "VARCHAR(64)"
            elif mapped in existing_schema:
                sql_types[mapped] = _reconcile_type(existing_schema[mapped], inferred)
            else:
                sql_types[mapped] = inferred

        date_column = next(
            (
                mapped
                for _original, mapped, _kind in incoming
                if sql_types[mapped] in {"DATE", "DATETIME"}
            ),
            None,
        )
        if not date_column:
            raise DataImportError(
                "合并导入需要日期列（如「日期」「投放日期」），否则无法按日期去重合并"
            )
        parsed_dates = pd.to_datetime(work[date_column], errors="coerce", format="mixed")
        if parsed_dates.notna().sum() == 0:
            raise DataImportError(f"日期列 {date_column} 没有可识别的日期")
        bad_dates = int(parsed_dates.isna().sum())
        if bad_dates:
            raise DataImportError(
                f"日期列 {date_column} 有 {bad_dates} 行无法识别，请先整理日期格式（如 2026-12-10）"
            )
        work[date_column] = parsed_dates
        date_values = sorted({value.date() for value in parsed_dates})

        # 建表或补列（每日文件多一列也无需手工改表）
        ordered_names = []
        if date_column in mapped_names:
            ordered_names.append(date_column)
        if PLATFORM_COLUMN in mapped_names:
            ordered_names.append(PLATFORM_COLUMN)
        ordered_names.extend(name for name in mapped_names if name not in ordered_names)

        if not exists:
            column_defs = []
            for name in ordered_names:
                if name == PLATFORM_COLUMN:
                    column_defs.append(f"`{name}` VARCHAR(64) NOT NULL DEFAULT ''")
                else:
                    column_defs.append(f"`{name}` {sql_types[name]}")
            index_parts = []
            if date_column:
                index_parts.append(f"KEY `idx_date` (`{date_column}`)")
            if PLATFORM_COLUMN in ordered_names:
                index_parts.append(
                    f"KEY `idx_platform_date` (`{PLATFORM_COLUMN}`, `{date_column}`)"
                )
            index_clause = ",\n  " + ",\n  ".join(index_parts) if index_parts else ""
            conn.execute(
                text(
                    f"CREATE TABLE `{target}` (\n  " + ",\n  ".join(column_defs)
                    + index_clause
                    + "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
                )
            )
            existing_schema = {name: sql_types[name] for name in ordered_names}
        else:
            for name in ordered_names:
                if name not in existing_schema:
                    column_type = (
                        "VARCHAR(64) NOT NULL DEFAULT ''"
                        if name == PLATFORM_COLUMN
                        else f"{sql_types[name]} NULL"
                    )
                    conn.execute(
                        text(f"ALTER TABLE `{target}` ADD COLUMN `{name}` {column_type}")
                    )
                    existing_schema[name] = sql_types[name]
                elif sql_types[name] != existing_schema[name]:
                    conn.execute(
                        text(f"ALTER TABLE `{target}` MODIFY COLUMN `{name}` {sql_types[name]} NULL")
                    )
                    existing_schema[name] = sql_types[name]
            if PLATFORM_COLUMN in existing_schema:
                conn.execute(
                    text(
                        f"UPDATE `{target}` SET `{PLATFORM_COLUMN}` = :p "
                        f"WHERE `{PLATFORM_COLUMN}` IS NULL OR `{PLATFORM_COLUMN}` = ''"
                    ),
                    {"p": platform},
                )

        replaced_rows = 0
        replaced_snapshot: dict[str, Any] | None = None
        if exists:
            date_expr = (
                f"`{date_column}`"
                if str(existing_schema.get(date_column, "")).upper() in {"DATE", "DATETIME"}
                and not str(existing_schema.get(date_column, "")).upper().startswith("DATETIME")
                else f"DATE(`{date_column}`)"
            )
            where_sql = f"`{PLATFORM_COLUMN}` = :p AND {date_expr} IN :dates"
            count_sql = text(
                f"SELECT COUNT(*) FROM `{target}` WHERE {where_sql}"
            ).bindparams(bindparam("dates", expanding=True))
            replaced_rows = int(
                conn.execute(count_sql, {"p": platform, "dates": date_values}).scalar() or 0
            )
            # 覆盖前先快照被替换的旧行（最多 _BACKUP_MAX_ROWS 行），供「撤销导入」还原
            if 0 < replaced_rows <= _BACKUP_MAX_ROWS and engine is None:
                try:
                    snapshot_result = conn.execute(
                        text(f"SELECT * FROM `{target}` WHERE {where_sql}").bindparams(
                            bindparam("dates", expanding=True)
                        ),
                        {"p": platform, "dates": date_values},
                    ).mappings().all()
                    snapshot_rows = [dict(item) for item in snapshot_result]
                    if snapshot_rows:
                        replaced_snapshot = {
                            "table_name": target,
                            "platform": platform,
                            "dates": [value.isoformat() for value in date_values],
                            "columns": [str(key) for key in snapshot_rows[0].keys()],
                            "rows": snapshot_rows,
                        }
                except Exception as exc:  # noqa: BLE001 - 备份失败不阻断导入
                    logger.warning("备份被替换旧数据失败 %s：%s", target, exc)
                    replaced_snapshot = None
            delete_sql = text(f"DELETE FROM `{target}` WHERE {where_sql}").bindparams(
                bindparam("dates", expanding=True)
            )
            conn.execute(delete_sql, {"p": platform, "dates": date_values})

        _insert_frame(conn, target, ordered_names, work, sql_types)
        total_rows = int(
            conn.execute(text(f"SELECT COUNT(*) FROM `{target}`")).scalar() or 0
        )

        final_columns = _merge_columns_meta(
            existing_schema, registry_columns, incoming, sql_types
        )
        for name, column_type in existing_schema.items():
            sql_types.setdefault(name, column_type)
        display = (
            display_name.strip()
            or str((registry or {}).get("display_name") or "").strip()
            or f"{platform}投放数据"
        )
        doc = build_table_doc(
            display,
            filename or "",
            total_rows,
            final_columns,
            sql_types,
            date_column,
            platform=platform,
            dates=[value.isoformat() for value in date_values],
        )
        columns_json = json.dumps(
            [
                {"name": name, "original": original, "type": sql_types.get(name, "")}
                for original, name, _kind in final_columns
            ],
            ensure_ascii=False,
        )
        conn.execute(
            text(
                "INSERT INTO imported_table (table_name, display_name, description, "
                "source_file, row_count, columns_json, platform, last_import_at) "
                "VALUES (:t, :d, :desc, :f, :n, :cols, :p, NOW()) "
                "ON DUPLICATE KEY UPDATE display_name = VALUES(display_name), "
                "description = VALUES(description), source_file = VALUES(source_file), "
                "row_count = VALUES(row_count), columns_json = VALUES(columns_json), "
                "platform = VALUES(platform), last_import_at = NOW()"
            ),
            {
                "t": target,
                "d": display[:128],
                "desc": doc,
                "f": (filename or "")[:255],
                "n": total_rows,
                "cols": columns_json,
                "p": platform[:64],
            },
        )
        conn.execute(
            text(
                "INSERT INTO ad_metric_meta "
                "(meta_type, meta_key, display_name, definition, table_name) "
                "VALUES ('table', :k, :d, :def, :t) "
                "ON DUPLICATE KEY UPDATE display_name = VALUES(display_name), "
                "definition = VALUES(definition), table_name = VALUES(table_name)"
            ),
            {
                "k": target,
                "d": display[:64],
                "def": doc,
                "t": target,
            },
        )

    sql_guard.reset_allowed_cache()
    _nodes.reset_schema_cache()
    _nodes.reset_date_cache()
    # 导入成功后立刻并入分析主表：否则「导了 12/10，分析还停在 12-08」
    fact_result: dict[str, Any] = {}
    try:
        fact_result = fact_sync.sync_table(target)
    except Exception as exc:
        logger.warning("fact sync after import failed for %s: %s", target, exc)
        fact_result = {"table": target, "rows": 0, "skipped": True, "reason": str(exc)[:120]}
    finally:
        # 无论并入是否成功，导入表本身日期已变化（可能被相对时间/新鲜度使用）
        fact_sync.invalidate_analysis_caches()
    if engine is None:
        record_import_batch(
            filename=filename,
            table_name=target,
            display_name=display,
            platform=platform,
            mode="merge_append" if exists else "merge_create",
            date_column=date_column,
            imported_rows=len(work),
            replaced_rows=replaced_rows,
            total_rows=total_rows,
            dates=[value.isoformat() for value in date_values],
            sheet_name=sheet_name,
            operator=operator,
            backup=replaced_snapshot,
        )
    return {
        "fact": fact_result,
        "table_name": target,
        "display_name": display,
        "platform": platform,
        "row_count": total_rows,
        "imported_rows": len(work),
        "replaced_rows": replaced_rows,
        "date_column": date_column,
        "dates": [value.isoformat() for value in date_values],
        "created": not exists,
        "columns": [
            {"name": name, "type": sql_types.get(name, ""), "original": original}
            for original, name, _kind in final_columns
        ],
    }


def import_table(
    filename: str,
    content: bytes,
    *,
    table_name: str = "",
    display_name: str = "",
    replace: bool = False,
    platform: str = "",
    merge: bool = False,
    engine=None,
    sheet_name: str | None = None,
    header_row: int | None = None,
    column_map: dict[str, str] | None = None,
    skip_total_rows: bool = True,
    operator: str = "",
) -> dict[str, Any]:
    """导入主流程：解析 → 转写 → 建表 → 灌数 → 登记 + 元信息 → 失效缓存。

    platform 非空或 merge=True 时走增量合并：同一平台按日期覆盖，不同日期追加。
    replace=True 时同名旧表连同登记与元信息一并替换（仅非合并模式）。
    sheet_name/header_row 指定 Excel 工作表与表头所在行（0 基，和预览接口一致）；
    column_map 为「原列名 → 目标字段」的确认映射；skip_total_rows 跳过合计/汇总行。
    """
    if len(content) > 10 * 1024 * 1024:
        raise DataImportError("文件超过 10MB 限制")
    dataframe = _read_dataframe(
        filename, content, sheet_name=sheet_name or None, header_row=header_row
    )
    if skip_total_rows:
        dataframe, _removed_totals = _drop_total_rows(dataframe)
        if dataframe.empty:
            raise DataImportError("去掉合计行后没有可导入的数据行")
    if len(dataframe) > MAX_ROWS:
        raise DataImportError(f"行数 {len(dataframe)} 超过上限 {MAX_ROWS}，请分批导入")
    if len(dataframe.columns) > MAX_COLUMNS:
        raise DataImportError(f"列数 {len(dataframe.columns)} 超过上限 {MAX_COLUMNS}")
    if merge or platform.strip():
        return _import_merge(
            filename,
            dataframe,
            table_name=table_name,
            display_name=display_name,
            platform=platform,
            engine=engine,
            column_map=column_map,
            sheet_name=sheet_name or "",
            operator=operator,
        )

    target = _sanitize_table_name(table_name or Path(filename or "data.csv").stem)
    for prefix in PROTECTED_PREFIXES:
        if target.startswith(prefix):
            raise DataImportError(f"表名 {target} 触碰保留前缀 {prefix}，请换一个名字")
    if target in sql_guard.BASE_ALLOWED_TABLES:
        raise DataImportError(f"表名 {target} 与核心表冲突，请换一个名字")

    columns = map_columns([str(column) for column in dataframe.columns])
    columns = _apply_column_overrides(columns, column_map)
    sql_types: dict[str, str] = {}
    type_notes: dict[str, str] = {}
    for _original, mapped, _hit in columns:
        sql_type, note = _infer_sql_type(dataframe.iloc[:, len(sql_types)])
        sql_types[mapped] = sql_type
        type_notes[mapped] = note
    date_column = next(
        (mapped for _o, mapped, _h in columns if sql_types[mapped] in {"DATE", "DATETIME"}),
        None,
    )

    conn_engine = engine or db.get_rw_engine()
    existed_before = False
    with conn_engine.begin() as conn:
        if _table_exists(conn, target):
            existed_before = True
            if not replace:
                raise DataImportError(
                    f"表 {target} 已存在；可选择覆盖导入（旧表与数据将被替换），或换一个表名"
                )
            conn.execute(text(f"DROP TABLE IF EXISTS `{target}`"))
            conn.execute(
                text("DELETE FROM imported_table WHERE table_name = :t"), {"t": target}
            )
            conn.execute(
                text(
                    "DELETE FROM ad_metric_meta WHERE meta_type = 'table' AND meta_key = :k"
                ),
                {"k": target},
            )
        column_defs = ",\n  ".join(f"`{mapped}` {sql_types[mapped]}" for _o, mapped, _h in columns)
        index_clause = f",\n  KEY `idx_date` (`{date_column}`)" if date_column else ""
        conn.execute(
            text(f"CREATE TABLE `{target}` (\n  {column_defs}{index_clause}\n) "
                 "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")
        )
        # 分批灌数（executemany）
        insert_sql = (
            f"INSERT INTO `{target}` ({', '.join(f'`{m}`' for _o, m, _h in columns)}) "
            f"VALUES ({', '.join(f':{m}' for _o, m, _h in columns)})"
        )
        names = [mapped for _o, mapped, _h in columns]
        batch: list[dict[str, Any]] = []
        for row in dataframe.itertuples(index=False):
            batch.append(
                {
                    mapped: _cell_value(value, sql_types[mapped])
                    for mapped, value in zip(names, row)
                }
            )
            if len(batch) >= 1000:
                conn.execute(text(insert_sql), batch)
                batch = []
        if batch:
            conn.execute(text(insert_sql), batch)

        _ensure_registry(conn_engine)
        doc = build_table_doc(
            display_name or Path(filename or target).stem,
            filename or "",
            len(dataframe),
            columns,
            sql_types,
            date_column,
        )
        conn.execute(
            text(
                "INSERT INTO imported_table (table_name, display_name, description, "
                "source_file, row_count, columns_json) "
                "VALUES (:t, :d, :desc, :f, :n, :cols)"
            ),
            {
                "t": target,
                "d": (display_name or Path(filename or target).stem)[:128],
                "desc": doc,
                "f": (filename or "")[:255],
                "n": len(dataframe),
                "cols": json.dumps(
                    [
                        {"name": mapped, "original": original, "type": sql_types[mapped]}
                        for original, mapped, _hit in columns
                    ],
                    ensure_ascii=False,
                ),
            },
        )
        conn.execute(
            text(
                "INSERT INTO ad_metric_meta "
                "(meta_type, meta_key, display_name, definition, table_name) "
                "VALUES ('table', :k, :d, :def, :t)"
            ),
            {
                "k": target,
                "d": (display_name or Path(filename or target).stem)[:64],
                "def": doc,
                "t": target,
            },
        )

    # 失效缓存：白名单 + information_schema 字段缓存 + 相对时间基准 + 日期覆盖/新鲜度
    fact_sync.invalidate_analysis_caches()
    if engine is None:
        date_values: list[str] = []
        original_date = next((o for o, m, _h in columns if m == date_column), None)
        if original_date:
            try:
                parsed = pd.to_datetime(dataframe[original_date], errors="coerce")
                date_values = sorted({value.date().isoformat() for value in parsed.dropna()})
            except Exception:  # noqa: BLE001 - 仅用于历史记录展示
                date_values = []
        record_import_batch(
            filename=filename,
            table_name=target,
            display_name=display_name or Path(filename or target).stem,
            platform="",
            mode="replace" if existed_before else "new_table",
            date_column=date_column or "",
            imported_rows=len(dataframe),
            replaced_rows=0,
            total_rows=len(dataframe),
            dates=date_values,
            sheet_name=sheet_name or "",
            operator=operator,
        )
    return {
        "table_name": target,
        "display_name": display_name or Path(filename or target).stem,
        "row_count": len(dataframe),
        "date_column": date_column,
        "columns": [
            {"name": mapped, "type": sql_types[mapped], "original": original}
            for original, mapped, _hit in columns
        ],
    }


ATTACHMENT_TABLE_PREFIX = "imp_att_"


def list_imported(engine=None) -> list[dict[str, Any]]:
    if engine is None:
        _ensure_registry()
    # 机会性过期清理：设置保留天数后每次列表（页面加载）顺带清掉到期表；
    # 同时删除原附件已过期/被清理的 imp_att_ 临时表，避免长期堆积
    try:
        purge_expired_imported()
    except Exception:  # 清理失败不阻塞列表
        pass
    try:
        purge_orphan_attachment_tables(engine=engine)
    except Exception:  # 清理失败不阻塞列表
        pass
    conn_engine = engine or db.get_rw_engine()
    with conn_engine.begin() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT table_name, display_name, source_file, row_count, platform, "
                    "last_import_at, created_at "
                    "FROM imported_table "
                    "ORDER BY COALESCE(last_import_at, created_at) DESC"
                )
            )
            .mappings()
            .all()
        )
    return [
        {
            "table_name": str(row["table_name"]),
            "display_name": str(row["display_name"] or ""),
            "source_file": str(row["source_file"] or ""),
            "row_count": int(row["row_count"] or 0),
            "platform": str(row["platform"] or ""),
            "last_import_at": str(row["last_import_at"] or ""),
            "created_at": str(row["created_at"] or ""),
            "is_attachment": str(row["table_name"]).lower().startswith(ATTACHMENT_TABLE_PREFIX),
        }
        for row in rows
    ]


def purge_orphan_attachment_tables(
    engine=None, live_ids: set[str] | None = None
) -> list[str]:
    """清理原附件已过期的 imp_att_ 临时表与登记信息。

    未传 live_ids 时读取附件存储中仍在有效期内的 id；只在明确判定为孤儿时删除，
    任何查询/删除失败都跳过，不影响正常列表加载。
    """
    if live_ids is None:
        from app.core import attachments

        live_ids = attachments.live_file_ids()
    conn_engine = engine or db.get_rw_engine()
    try:
        with conn_engine.connect() as conn:
            names = [
                str(item)
                for item in conn.execute(
                    text(
                        "SELECT table_name FROM imported_table "
                        "WHERE table_name LIKE 'imp\\_att\\_%'"
                    )
                ).scalars()
            ]
    except Exception:
        return []
    dropped: list[str] = []
    for name in names:
        if name.lower().removeprefix(ATTACHMENT_TABLE_PREFIX) in live_ids:
            continue
        try:
            if drop_imported(name, engine=engine):
                dropped.append(name)
        except Exception:
            continue
    if dropped:
        logger.info("purged orphan attachment tables: %s", ", ".join(dropped))
    return dropped


def drop_imported(table_name: str, engine=None) -> bool:
    """删除导入表：仅允许删 imp_ 前缀且已登记的表。"""
    name = (table_name or "").strip().lower()
    if not name.startswith(TABLE_PREFIX) or not _IDENTIFIER_RE.match(name):
        raise DataImportError("只允许删除 imp_ 前缀的导入表")
    conn_engine = engine or db.get_rw_engine()
    with conn_engine.begin() as conn:
        registered = conn.execute(
            text("SELECT 1 FROM imported_table WHERE table_name = :t"), {"t": name}
        ).scalar()
        if not registered:
            return False
        conn.execute(text(f"DROP TABLE IF EXISTS `{name}`"))
        conn.execute(text("DELETE FROM imported_table WHERE table_name = :t"), {"t": name})
        conn.execute(
            text("DELETE FROM ad_metric_meta WHERE meta_type = 'table' AND meta_key = :k"),
            {"k": name},
        )
    if engine is None:
        # 表删了但分析主表里还留着该来源行的话，问答会继续查到“已删除的数据”
        try:
            removed = fact_sync.remove_source(name)
            if removed:
                logger.info("drop imported table %s: removed %s source rows from ad_stat", name, removed)
        except Exception as exc:  # noqa: BLE001 - 来源行清理失败不阻断删表
            logger.warning("清理分析主表来源行失败 %s：%s", name, exc)
    sql_guard.reset_allowed_cache()
    _nodes.reset_schema_cache()
    _nodes.reset_date_cache()
    fact_sync.invalidate_analysis_caches()
    return True


def preview_imported(table_name: str, limit: int = 20, engine=None) -> dict[str, Any]:
    """预览导入表前 N 行：仅允许 imp_ 前缀且已登记的表，防止借预览读任意表。"""
    name = (table_name or "").strip().lower()
    if not name.startswith(TABLE_PREFIX) or not _IDENTIFIER_RE.match(name):
        raise DataImportError("只允许预览 imp_ 前缀的导入表")
    safe_limit = max(1, min(int(limit), 100))
    if engine is None:
        # 旧库可能还没有 columns_json 列，读登记前先确保结构（幂等）
        _ensure_registry()
    conn_engine = engine or db.get_rw_engine()
    with conn_engine.connect() as conn:
        registered = (
            conn.execute(
                text(
                    "SELECT display_name, row_count, columns_json, description, platform "
                    "FROM imported_table WHERE table_name = :t"
                ),
                {"t": name},
            )
            .mappings()
            .first()
        )
        if not registered:
            raise DataImportError(f"表 {name} 未登记或已删除")
        result = conn.execute(text(f"SELECT * FROM `{name}` LIMIT {safe_limit}"))
        columns = [str(key) for key in result.keys()]
        rows = [{key: _preview_value(value) for key, value in row._mapping.items()} for row in result]
    labels = _column_labels(registered.get("columns_json"), registered.get("description"))
    return {
        "table_name": name,
        "display_name": str(registered["display_name"] or name),
        "platform": str(registered.get("platform") or ""),
        "row_count": int(registered["row_count"] or 0),
        "columns": columns,
        # 字段名 -> 原始中文列头（无映射的列不在字典里，前端退化用字段名）
        "labels": labels,
        "rows": rows,
    }


# 行格式「  {字段} {类型}（原列名：{原名}）」：贪婪匹配到行尾最后一个 ），
# 兼容原列名自身含中文括号（如「消耗（元）」）
_ORIGINAL_NAME_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s+\S+.*（原列名：(.+)）\s*$")


def _column_labels(columns_json: Any, description: Any) -> dict[str, str]:
    """字段名 -> 原始中文列头：结构化 columns_json 优先，旧表从表文档解析兜底。"""
    mapping: dict[str, str] = {}
    items: Any = None
    if columns_json:
        try:
            items = json.loads(columns_json) if isinstance(columns_json, str) else columns_json
        except (TypeError, ValueError):
            items = None
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            original = str(item.get("original") or "").strip()
            if name and original and original != name:
                mapping[name] = original
        return mapping
    for line in str(description or "").splitlines():
        match = _ORIGINAL_NAME_RE.match(line)
        if match:
            mapping[match.group(1)] = match.group(2)
    return mapping


def _preview_value(value: Any) -> Any:
    """日期时间转 ISO 字符串、Decimal 转 float，其余原样，方便 JSON 序列化。"""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def purge_expired_imported(engine=None) -> list[str]:
    """按 imported_table_retention_days 清理到期导入表；0 表示永久保留。

    以最近一次导入时间（last_import_at，旧表退化 created_at）起算，返回本次删除的表名列表。
    """
    from app.config import get_settings

    days = int(get_settings().imported_table_retention_days)
    if days <= 0:
        return []
    conn_engine = engine or db.get_rw_engine()
    cutoff = datetime.now() - timedelta(days=days)
    with conn_engine.connect() as conn:
        names = [
            str(item)
            for item in conn.execute(
                text(
                    "SELECT table_name FROM imported_table "
                    "WHERE COALESCE(last_import_at, created_at) < :cutoff "
                    "ORDER BY COALESCE(last_import_at, created_at)"
                ),
                {"cutoff": cutoff},
            ).scalars()
        ]
    dropped: list[str] = []
    for name in names:
        try:
            if drop_imported(name):
                dropped.append(name)
        except DataImportError:
            continue
    if dropped:
        logger.info("purged expired imported tables: %s", ", ".join(dropped))
    return dropped


# ------------------------------------------------------------------ 导入批次记录与撤销

_BATCH_TABLE = "import_batch"
_BATCH_DDL = (
    "CREATE TABLE IF NOT EXISTS import_batch ("
    " id VARCHAR(32) PRIMARY KEY,"
    " created_at DATETIME(6) NOT NULL,"
    " operator VARCHAR(64) NOT NULL DEFAULT '',"
    " filename VARCHAR(255) NOT NULL DEFAULT '',"
    " sheet_name VARCHAR(128) NOT NULL DEFAULT '',"
    " table_name VARCHAR(64) NOT NULL DEFAULT '',"
    " display_name VARCHAR(128) NOT NULL DEFAULT '',"
    " platform VARCHAR(64) NOT NULL DEFAULT '',"
    " mode VARCHAR(16) NOT NULL DEFAULT '',"
    " date_column VARCHAR(64) NOT NULL DEFAULT '',"
    " imported_rows INT NOT NULL DEFAULT 0,"
    " replaced_rows INT NOT NULL DEFAULT 0,"
    " total_rows INT NOT NULL DEFAULT 0,"
    " dates_json TEXT,"
    " undone TINYINT NOT NULL DEFAULT 0,"
    " undone_at DATETIME(6) NULL,"
    " KEY idx_import_batch_table (table_name, created_at)"
    ") COMMENT='导入批次记录（导入历史与撤销）'"
)
_BATCH_COLUMNS = (
    "id, created_at, operator, filename, sheet_name, table_name, display_name, platform, "
    "mode, date_column, imported_rows, replaced_rows, total_rows, dates_json, undone, undone_at"
)
_MODE_LABELS = {
    "new_table": "新建表",
    "replace": "覆盖导入",
    "merge_create": "新建并合并",
    "merge_append": "增量合并",
}
_batch_ensured = False
_batch_ensure_lock = threading.Lock()
_batch_memory_lock = threading.Lock()
_memory_batches: list[dict[str, Any]] = []


def reset_batches_for_tests() -> None:
    """测试辅助：清空进程内批次缓存（不重置建表标记，配合 monkeypatch 使用）。"""
    with _batch_memory_lock:
        _memory_batches.clear()


def _ensure_batch_table() -> bool:
    global _batch_ensured
    if _batch_ensured:
        return True
    with _batch_ensure_lock:
        if _batch_ensured:
            return True
        try:
            with db.get_rw_engine().begin() as conn:
                conn.execute(text(_BATCH_DDL))
            _batch_ensured = True
        except Exception as exc:  # noqa: BLE001 - 建表失败退回进程内存
            logger.warning("导入批次表初始化失败，降级为进程内存：%s", exc)
        return _batch_ensured


def _batch_from_row(row: Any) -> dict[str, Any]:
    mapping = row._mapping if hasattr(row, "_mapping") else row
    try:
        dates = json.loads(mapping.get("dates_json") or "[]")
    except (TypeError, ValueError):
        dates = []
    created = mapping.get("created_at")
    undone_at = mapping.get("undone_at")
    return {
        "id": str(mapping.get("id") or ""),
        "created_at": str(created or "")[:26],
        "operator": str(mapping.get("operator") or ""),
        "filename": str(mapping.get("filename") or ""),
        "sheet_name": str(mapping.get("sheet_name") or ""),
        "table_name": str(mapping.get("table_name") or ""),
        "display_name": str(mapping.get("display_name") or ""),
        "platform": str(mapping.get("platform") or ""),
        "mode": str(mapping.get("mode") or ""),
        "date_column": str(mapping.get("date_column") or ""),
        "imported_rows": int(mapping.get("imported_rows") or 0),
        "replaced_rows": int(mapping.get("replaced_rows") or 0),
        "total_rows": int(mapping.get("total_rows") or 0),
        "dates": dates if isinstance(dates, list) else [],
        "undone": bool(mapping.get("undone")),
        "undone_at": str(undone_at or "")[:26],
    }


def _all_batches_raw() -> list[dict[str, Any]]:
    if not _ensure_batch_table():
        with _batch_memory_lock:
            return [dict(item) for item in _memory_batches]
    try:
        with db.get_read_engine().connect() as conn:
            rows = conn.execute(
                text(f"SELECT {_BATCH_COLUMNS} FROM {_BATCH_TABLE} ORDER BY created_at DESC LIMIT 200")
            ).fetchall()
        return [_batch_from_row(row) for row in rows]
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取导入批次失败，回退进程内存：%s", exc)
        with _batch_memory_lock:
            return [dict(item) for item in _memory_batches]


def _backup_path(batch_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", str(batch_id or ""))
    return _BACKUP_DIR / f"{safe}.json"


def _backup_exists(batch_id: str) -> bool:
    try:
        if not batch_id:
            return False
        path = _backup_path(batch_id)
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _load_backup(batch_id: str) -> dict[str, Any] | None:
    if not _backup_exists(batch_id):
        return None
    try:
        data = json.loads(_backup_path(batch_id).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _coerce_backup_value(value: Any, column_type: str) -> Any:
    if value is None:
        return None
    kind = str(column_type or "").upper()
    if "INT" in kind:
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return value
    if any(token in kind for token in ("DOUBLE", "FLOAT", "DECIMAL")):
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    return value


def _restore_backup_rows(
    conn, table: str, table_columns: dict[str, str], backup: dict[str, Any]
) -> int:
    """把备份快照里的旧行插回导入表（只恢复当前表仍存在的列），返回插入行数。"""
    columns = [str(col) for col in (backup.get("columns") or []) if str(col) in table_columns]
    raw_rows = backup.get("rows") or []
    if not columns or not isinstance(raw_rows, list):
        return 0
    rows_to_insert: list[dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            continue
        rows_to_insert.append(
            {col: _coerce_backup_value(row.get(col), table_columns.get(col, "")) for col in columns}
        )
    if not rows_to_insert:
        return 0
    col_sql = ", ".join(f"`{col}`" for col in columns)
    val_sql = ", ".join(f":{col}" for col in columns)
    conn.execute(text(f"INSERT INTO `{table}` ({col_sql}) VALUES ({val_sql})"), rows_to_insert)
    return len(rows_to_insert)


def _undo_decision(
    batch: dict[str, Any], newer_active: dict[str, Any] | None, *, has_backup: bool = False
) -> tuple[bool, str]:
    """判断一个批次能否撤销：只有“最新且未撤销的活跃批次”才可能撤销。"""
    if batch.get("undone"):
        return False, "该批次已撤销"
    mode = str(batch.get("mode") or "")
    if mode == "replace":
        return False, "覆盖导入替换了旧表，旧表数据无法恢复"
    if newer_active is not None:
        return False, "该表之后又有新的导入，请先撤销更新的批次"
    if mode in ("new_table", "merge_create"):
        return True, ""
    if mode == "merge_append":
        if int(batch.get("replaced_rows") or 0) > 0:
            if has_backup:
                return True, ""
            return False, "该批次覆盖的旧数据没有备份快照（覆盖行数超过上限或备份失败），无法还原，可重新导入原文件修正"
        return True, ""
    return False, "未知的导入方式"


def _decorate_batches(batches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(batches, key=lambda item: str(item.get("created_at") or ""), reverse=True)
    newer_active: dict[str, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for batch in ordered:
        table = str(batch.get("table_name") or "")
        is_undone = bool(batch.get("undone"))
        newer = None if is_undone else newer_active.get(table)
        has_backup = (
            not is_undone
            and str(batch.get("mode") or "") == "merge_append"
            and int(batch.get("replaced_rows") or 0) > 0
            and _backup_exists(str(batch.get("id") or ""))
        )
        can_undo, reason = _undo_decision(batch, newer, has_backup=has_backup)
        mode = str(batch.get("mode") or "")
        out.append(
            {
                "id": batch.get("id", ""),
                "created_at": str(batch.get("created_at") or ""),
                "operator": batch.get("operator", ""),
                "filename": batch.get("filename", ""),
                "sheet_name": batch.get("sheet_name", ""),
                "table_name": table,
                "display_name": batch.get("display_name", ""),
                "platform": batch.get("platform", ""),
                "mode": mode,
                "mode_label": _MODE_LABELS.get(mode, mode),
                "imported_rows": int(batch.get("imported_rows") or 0),
                "replaced_rows": int(batch.get("replaced_rows") or 0),
                "total_rows": int(batch.get("total_rows") or 0),
                "dates": batch.get("dates") or [],
                "has_backup": has_backup,
                "can_undo": can_undo,
                "undo_reason": "" if can_undo else reason,
                "undone": is_undone,
                "undone_at": str(batch.get("undone_at") or ""),
            }
        )
        if not is_undone:
            newer_active[table] = batch
    return out


def list_import_batches(limit: int = 30) -> list[dict[str, Any]]:
    """最近的导入批次记录（含实时计算的 can_undo / undo_reason）。"""
    safe_limit = max(1, min(int(limit or 30), 100))
    return _decorate_batches(_all_batches_raw())[:safe_limit]


def record_import_batch(
    *,
    filename: str,
    table_name: str,
    display_name: str = "",
    platform: str = "",
    mode: str = "new_table",
    date_column: str = "",
    imported_rows: int = 0,
    replaced_rows: int = 0,
    total_rows: int = 0,
    dates: list[str] | None = None,
    sheet_name: str = "",
    operator: str = "",
    backup: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """记录一次成功的导入批次；任何失败只记日志，不影响导入主流程。

    backup 非空时把被替换旧行快照写到 config/import_backups/<batch_id>.json，供撤销时还原。
    """
    try:
        batch = {
            "id": f"ib_{uuid.uuid4().hex[:12]}",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f"),
            "operator": (operator or "")[:64],
            "filename": (filename or "")[:255],
            "sheet_name": (sheet_name or "")[:128],
            "table_name": (table_name or "")[:64],
            "display_name": (display_name or "")[:128],
            "platform": (platform or "")[:64],
            "mode": mode,
            "date_column": (date_column or "")[:64],
            "imported_rows": int(imported_rows or 0),
            "replaced_rows": int(replaced_rows or 0),
            "total_rows": int(total_rows or 0),
            "dates": [str(item) for item in (dates or [])],
            "undone": False,
            "undone_at": "",
        }
        if backup and isinstance(backup.get("rows"), list) and backup["rows"]:
            try:
                _BACKUP_DIR.mkdir(parents=True, exist_ok=True)
                _backup_path(batch["id"]).write_text(
                    json.dumps(backup, ensure_ascii=False, default=str),
                    encoding="utf-8",
                )
            except OSError as exc:
                logger.warning("保存导入备份快照失败 %s：%s", batch["id"], exc)
        stored = False
        if _ensure_batch_table():
            try:
                params = {
                    "id": batch["id"],
                    "created_at": batch["created_at"],
                    "operator": batch["operator"],
                    "filename": batch["filename"],
                    "sheet_name": batch["sheet_name"],
                    "table_name": batch["table_name"],
                    "display_name": batch["display_name"],
                    "platform": batch["platform"],
                    "mode": batch["mode"],
                    "date_column": batch["date_column"],
                    "imported_rows": batch["imported_rows"],
                    "replaced_rows": batch["replaced_rows"],
                    "total_rows": batch["total_rows"],
                    "dates_json": json.dumps(batch["dates"], ensure_ascii=False),
                }
                with db.get_rw_engine().begin() as conn:
                    conn.execute(
                        text(
                            f"INSERT INTO {_BATCH_TABLE} (id, created_at, operator, filename, sheet_name, "
                            "table_name, display_name, platform, mode, date_column, imported_rows, "
                            "replaced_rows, total_rows, dates_json, undone) VALUES (:id, :created_at, "
                            ":operator, :filename, :sheet_name, :table_name, :display_name, :platform, "
                            ":mode, :date_column, :imported_rows, :replaced_rows, :total_rows, "
                            ":dates_json, 0)"
                        ),
                        params,
                    )
                stored = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("写入导入批次失败，改存进程内存：%s", exc)
        if not stored:
            with _batch_memory_lock:
                _memory_batches.insert(0, dict(batch))
                del _memory_batches[200:]
        return batch
    except Exception as exc:  # noqa: BLE001
        logger.warning("记录导入批次失败：%s", exc)
        return None


def _mark_batch_undone(batch_id: str, undone_at: str) -> None:
    updated = False
    if _ensure_batch_table():
        try:
            with db.get_rw_engine().begin() as conn:
                conn.execute(
                    text(f"UPDATE {_BATCH_TABLE} SET undone = 1, undone_at = :now WHERE id = :id"),
                    {"now": undone_at, "id": batch_id},
                )
            updated = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("更新导入批次撤销状态失败：%s", exc)
    with _batch_memory_lock:
        for item in _memory_batches:
            if item.get("id") == batch_id:
                item["undone"] = True
                item["undone_at"] = undone_at
    if updated:
        return


def undo_import_batch(batch_id: str, operator: str = "") -> dict[str, Any]:
    """撤销一个导入批次。

    可撤销条件（实时判断）：批次未撤销、不是覆盖导入、是所在表最新的活跃批次；
    增量合并批次若覆盖过同日期旧数据，需要存在被替换旧行的备份快照（撤销时还原旧行）。
    """
    batches = _all_batches_raw()
    decorated = next((item for item in _decorate_batches(batches) if item.get("id") == batch_id), None)
    if decorated is None:
        raise LookupError("导入记录不存在")
    if not decorated.get("can_undo"):
        raise DataImportError(str(decorated.get("undo_reason") or "该批次不可撤销"))
    raw = next((item for item in batches if item.get("id") == batch_id), {})
    mode = str(raw.get("mode") or "")
    table = str(raw.get("table_name") or "").strip().lower()
    _validate_target(table)
    dates = [str(item) for item in (raw.get("dates") or [])]
    try:
        conn_engine = db.get_rw_engine()
    except Exception as exc:  # noqa: BLE001
        raise DataImportError(f"数据库不可用，暂时无法撤销：{exc}") from exc

    removed_rows = 0
    restored_rows = 0
    if mode in ("new_table", "merge_create"):
        try:
            with conn_engine.begin() as conn:
                registered = (
                    conn.execute(
                        text("SELECT row_count FROM imported_table WHERE table_name = :t"),
                        {"t": table},
                    )
                    .mappings()
                    .first()
                )
                removed_rows = int((registered or {}).get("row_count") or 0)
                conn.execute(text(f"DROP TABLE IF EXISTS `{table}`"))
                conn.execute(text("DELETE FROM imported_table WHERE table_name = :t"), {"t": table})
                conn.execute(
                    text("DELETE FROM ad_metric_meta WHERE meta_type = 'table' AND meta_key = :k"),
                    {"k": table},
                )
        except Exception as exc:  # noqa: BLE001
            raise DataImportError(f"撤销导入失败：{exc}") from exc
        try:
            fact_sync.remove_source(table)
        except Exception as exc:  # noqa: BLE001
            logger.warning("撤销后清理分析主表失败 %s：%s", table, exc)
        sql_guard.reset_allowed_cache()
        _nodes.reset_schema_cache()
        _nodes.reset_date_cache()
        fact_sync.invalidate_analysis_caches()
    elif mode == "merge_append":
        date_column = str(raw.get("date_column") or "")
        platform_name = str(raw.get("platform") or "")
        if not _IDENTIFIER_RE.match(date_column) or not dates:
            raise DataImportError("导入记录缺少日期信息，无法撤销")
        replaced_rows = int(raw.get("replaced_rows") or 0)
        backup = _load_backup(batch_id) if replaced_rows > 0 else None
        if replaced_rows > 0 and not backup:
            raise DataImportError("该批次覆盖的旧数据备份快照缺失，无法还原")
        try:
            with conn_engine.begin() as conn:
                table_columns = _table_columns(conn, table)
                if not table_columns:
                    raise DataImportError(f"表 {table} 不存在，可能已被删除")
                if date_column not in table_columns:
                    raise DataImportError("日期列已不存在，无法撤销")
                params: dict[str, Any] = {f"d{index}": value for index, value in enumerate(dates)}
                if PLATFORM_COLUMN in table_columns and platform_name:
                    params["p"] = platform_name
                    where_sql = f"`{PLATFORM_COLUMN}` = :p AND `{date_column}` IN :dates"
                else:
                    where_sql = f"`{date_column}` IN :dates"
                stmt = text(f"DELETE FROM `{table}` WHERE {where_sql}").bindparams(
                    bindparam("dates", expanding=True)
                )
                result = conn.execute(stmt, {**params, "dates": dates})
                removed_rows = int(getattr(result, "rowcount", 0) or 0)
                if backup:
                    restored_rows = _restore_backup_rows(conn, table, table_columns, backup)
                remaining = int(conn.execute(text(f"SELECT COUNT(*) FROM `{table}`")).scalar() or 0)
                conn.execute(
                    text("UPDATE imported_table SET row_count = :n WHERE table_name = :t"),
                    {"n": remaining, "t": table},
                )
        except DataImportError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise DataImportError(f"撤销导入失败：{exc}") from exc
        try:
            if restored_rows > 0:
                # 旧行已还原，按当前表内容重建该来源在 ad_stat 的行
                fact_sync.sync_table(table)
            else:
                fact_sync.remove_source(table, dates=dates)
        except Exception as exc:  # noqa: BLE001
            logger.warning("撤销后重建分析主表失败 %s：%s", table, exc)
        fact_sync.invalidate_analysis_caches()
    else:  # pragma: no cover - _undo_decision 已拦截
        raise DataImportError("该批次不可撤销")

    undone_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    _mark_batch_undone(batch_id, undone_at)
    if _backup_exists(batch_id):
        try:
            _backup_path(batch_id).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("清理导入备份快照失败 %s：%s", batch_id, exc)
    logger.info(
        "import batch undone id=%s table=%s mode=%s rows=%s restored=%s by=%s",
        batch_id,
        table,
        mode,
        removed_rows,
        restored_rows,
        (operator or "-")[:64],
    )
    return {
        "ok": True,
        "batch_id": batch_id,
        "table_name": table,
        "mode": mode,
        "mode_label": _MODE_LABELS.get(mode, mode),
        "removed_rows": removed_rows,
        "restored_rows": restored_rows,
        "dates": dates,
        "undone_at": undone_at,
    }
