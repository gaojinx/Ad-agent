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

import io
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text

from app.core import db, sql_guard
from app.core import nodes as _nodes

MAX_COLUMNS = 64
MAX_ROWS = 200_000
MAX_TABLE_NAME_LEN = 60
TABLE_PREFIX = "imp_"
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
    "消耗（元）": "cost",
    "消耗(元)": "cost",
    "花费（元）": "cost",
    "总消耗": "cost",
    "展示次数": "impression",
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
    "转化数": "conversion",
    "转化量": "conversion",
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
    cleaned = re.sub(r"[（(]\s*(元|条|次|%|个)\s*[)）]", "", cleaned)
    cleaned = cleaned.rstrip("%")
    return cleaned


def map_columns(columns: list[str]) -> list[tuple[str, str, str]]:
    """返回 [(原始列名, 英文列名, 命中方式)]。

    命中方式：dict=词典转写 / identifier=原文即合法标识符 / fallback=退化 colN。
    fallback 列的原名会写进表文档，供 NL2SQL 理解。
    """
    aliases = _header_aliases()
    used: set[str] = set()
    result: list[tuple[str, str, str]] = []
    fallback_index = 0
    for original in columns:
        cleaned = _normalize_header(original)
        lowered = cleaned.lower()
        mapped = aliases.get(cleaned) or aliases.get(lowered)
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


def _cell_value(value: Any, sql_type: str) -> Any:
    """把 pandas 值转成可参数化绑定的原生 Python 值。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        if sql_type == "DATE":
            return value.date()
        return value.to_pydatetime()
    if isinstance(value, (date, datetime)):
        return value
    if hasattr(value, "item"):
        return value.item()
    return value


def _ensure_registry(engine=None) -> None:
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
                " created_at DATETIME DEFAULT CURRENT_TIMESTAMP"
                ") COMMENT='数据导入登记（sql_guard 动态白名单来源）'"
            )
        )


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


def build_table_doc(
    display_name: str,
    source_file: str,
    row_count: int,
    columns: list[tuple[str, str, str]],
    sql_types: dict[str, str],
    date_column: str | None,
) -> str:
    """表文档：进 ad_metric_meta.definition，search_meta 会全量注入 prompt。"""
    lines = [f"{display_name}：由文件 {source_file} 导入，共 {row_count} 行。"]
    if date_column:
        lines.append(
            f"时间列：{date_column}（DATE，格式 YYYY-MM-DD）；"
            "相对时间一律使用[已解析时间范围]给出的日期区间，禁止把中文时间词写进 SQL。"
        )
    else:
        lines.append("无日期列，请按具体值过滤，不要写时间范围条件。")
    lines.append("字段：")
    for original, mapped, kind in columns:
        note = f"（原列名：{original}）" if kind in {"dict", "fallback"} else ""
        label = _LABELS.get(sql_types[mapped], sql_types[mapped])
        lines.append(f"  {mapped} {label}{note}")
    return "\n".join(lines)


_LABELS = {"BIGINT": "整数", "DOUBLE": "小数", "DATE": "日期", "DATETIME": "日期时间"}


def import_table(
    filename: str,
    content: bytes,
    *,
    table_name: str = "",
    display_name: str = "",
    engine=None,
) -> dict[str, Any]:
    """导入主流程：解析 → 转写 → 建表 → 灌数 → 登记 + 元信息 → 失效缓存。"""
    if len(content) > 10 * 1024 * 1024:
        raise DataImportError("文件超过 10MB 限制")
    dataframe = _read_dataframe(filename, content)
    if len(dataframe) > MAX_ROWS:
        raise DataImportError(f"行数 {len(dataframe)} 超过上限 {MAX_ROWS}，请分批导入")
    if len(dataframe.columns) > MAX_COLUMNS:
        raise DataImportError(f"列数 {len(dataframe.columns)} 超过上限 {MAX_COLUMNS}")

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
            raise DataImportError(
                f"表 {target} 已存在；如需覆盖请先在「数据管理」删除旧表，或换一个表名"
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
                "source_file, row_count) VALUES (:t, :d, :desc, :f, :n)"
            ),
            {
                "t": target,
                "d": (display_name or Path(filename or target).stem)[:128],
                "desc": doc,
                "f": (filename or "")[:255],
                "n": len(dataframe),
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

    # 失效缓存：白名单 + information_schema 字段缓存
    sql_guard.reset_allowed_cache()
    _nodes.reset_schema_cache()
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


def list_imported(engine=None) -> list[dict[str, Any]]:
    conn_engine = engine or db.get_rw_engine()
    with conn_engine.begin() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT table_name, display_name, source_file, row_count, created_at "
                    "FROM imported_table ORDER BY created_at DESC"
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
            "created_at": str(row["created_at"] or ""),
        }
        for row in rows
    ]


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
    return True
