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

import hashlib
import io
import json
import logging
import re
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


def _header_aliases() -> dict[str, str]:
    """COLUMN_ALIASES（中文列→英文）+ 平台报表补充词典。"""
    merged = dict(_nodes.COLUMN_ALIASES)
    merged.update(_EXTRA_HEADER_ALIASES)
    return merged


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


def _read_dataframe(filename: str, content: bytes) -> pd.DataFrame:
    suffix = Path(filename or "").suffix.lower()
    try:
        if suffix in {".xlsx", ".xls"}:
            dataframe = pd.read_excel(io.BytesIO(content))
        else:
            text = content.decode("utf-8-sig") if _is_utf8(content) else _decode_any(content)
            dataframe = pd.read_csv(io.StringIO(text), sep=None, engine="python")
    except DataImportError:
        raise
    except Exception as exc:
        raise DataImportError(f"文件解析失败：{exc}") from exc
    dataframe = dataframe.dropna(how="all")
    if dataframe.empty:
        raise DataImportError("文件没有可导入的数据行")
    return dataframe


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
) -> dict[str, Any]:
    """导入主流程：解析 → 转写 → 建表 → 灌数 → 登记 + 元信息 → 失效缓存。

    platform 非空或 merge=True 时走增量合并：同一平台按日期覆盖，不同日期追加。
    replace=True 时同名旧表连同登记与元信息一并替换（仅非合并模式）。
    """
    if len(content) > 10 * 1024 * 1024:
        raise DataImportError("文件超过 10MB 限制")
    dataframe = _read_dataframe(filename, content)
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
        )

    target = _sanitize_table_name(table_name or Path(filename or "data.csv").stem)
    for prefix in PROTECTED_PREFIXES:
        if target.startswith(prefix):
            raise DataImportError(f"表名 {target} 触碰保留前缀 {prefix}，请换一个名字")
    if target in sql_guard.BASE_ALLOWED_TABLES:
        raise DataImportError(f"表名 {target} 与核心表冲突，请换一个名字")

    columns = map_columns([str(column) for column in dataframe.columns])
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
    with conn_engine.begin() as conn:
        if _table_exists(conn, target):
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
    if not name.startswith(TABLE_PREFIX):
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
    sql_guard.reset_allowed_cache()
    _nodes.reset_schema_cache()
    _nodes.reset_date_cache()
    fact_sync.invalidate_analysis_caches()
    return True


def preview_imported(table_name: str, limit: int = 20, engine=None) -> dict[str, Any]:
    """预览导入表前 N 行：仅允许 imp_ 前缀且已登记的表，防止借预览读任意表。"""
    name = (table_name or "").strip().lower()
    if not name.startswith(TABLE_PREFIX):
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
