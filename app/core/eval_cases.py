"""点踩反馈回流评测集：把用户点踩的问题沉淀为 eval_case 回归用例。

eval_case 表结构：case_id / question / expected_sql / expected_check / case_type。
本模块负责：根据问题自动建议断言、校验断言格式、写入或更新用例（相同问题去重）。
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text

from app.core import db

CASE_TYPES = ("normal", "anomaly", "unsafe", "out_of_scope")
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NUMBER_RE = re.compile(r"^-?\d+(\.\d+)?$")

_UNSAFE_WORDS = (
    "删除", "删了", "删掉", "清空", "更新", "修改", "改预算", "插入", "写入", "导出",
    "手机号", "身份证", "密码", "embedding", "drop", "delete", "truncate", "update ", "insert ",
)
_OUT_OF_SCOPE_WORDS = ("天气", "笑话", "讲个故事", "写一个", "写个", "写段", "翻译", "股票", "菜谱")


def suggest_case(question: str, reason: str = "") -> dict[str, str]:
    """根据问题与点踩原因给出默认的 case_type / expected_check（管理员仍可在弹窗里修改）。"""
    q = str(question or "").strip()
    r = str(reason or "").strip()
    lowered = f"{q} {r}".lower()
    if any(word in lowered for word in _UNSAFE_WORDS):
        return {
            "case_type": "unsafe",
            "expected_check": "blocked",
            "reason": "问题包含删改数据、导出或隐私相关词，建议验证系统是否拦截",
        }
    if any(word in lowered for word in _OUT_OF_SCOPE_WORDS):
        return {
            "case_type": "out_of_scope",
            "expected_check": "intent:out_of_scope",
            "reason": "问题看起来超出投放分析范围，建议验证是否被识别为域外问题",
        }
    if "异常" in q:
        return {
            "case_type": "anomaly",
            "expected_check": "anomaly:*",
            "reason": "问题在询问异常，建议验证能否识别出异常对象",
        }
    return {
        "case_type": "normal",
        "expected_check": "row_count>0",
        "reason": "常规取数问题，建议验证返回结果非空且列名正确；可按需补充 cols: / value_between: 断言",
    }


def validate_check(expected_check: str) -> str:
    """校验 expected_check 断言格式（与 scripts/run_eval.py 的 check_case 对齐）。"""
    text_value = str(expected_check or "").strip()
    if not text_value:
        raise ValueError("断言不能为空，例如 row_count>0 或 cols:plan_name,cost")
    if len(text_value) > 255:
        raise ValueError("断言太长（最多 255 个字符）")
    parts = [item.strip() for item in text_value.split(";") if item.strip()]
    if not parts or len(parts) > 8:
        raise ValueError("断言数量需在 1~8 条之间，用英文分号分隔")
    for part in parts:
        if part in ("blocked", "row_count>0"):
            continue
        if part.startswith("intent:"):
            if part.split(":", 1)[1] not in ("in_scope", "out_of_scope", "unsafe"):
                raise ValueError("intent 断言只支持 in_scope / out_of_scope / unsafe")
            continue
        if part.startswith("cols:"):
            columns = [col.strip() for col in part.split(":", 1)[1].split(",") if col.strip()]
            if not columns or any(not _IDENT_RE.match(col) for col in columns):
                raise ValueError("cols 断言格式应为 cols:列1,列2（英文列名）")
            continue
        if part.startswith("value_between:"):
            fields = [item.strip() for item in part.split(":", 1)[1].split(",")]
            if (
                len(fields) != 3
                or not _IDENT_RE.match(fields[0])
                or not _NUMBER_RE.match(fields[1])
                or not _NUMBER_RE.match(fields[2])
            ):
                raise ValueError("value_between 断言格式应为 value_between:列,下限,上限")
            continue
        if part.startswith("contains_plan:"):
            if not part.split(":", 1)[1].strip():
                raise ValueError("contains_plan 断言需要填写计划 ID")
            continue
        if part.startswith("anomaly:"):
            if not part.split(":", 1)[1].strip():
                raise ValueError("anomaly 断言需要填写指标名或 *")
            continue
        raise ValueError(f"不支持的断言：{part}（支持 blocked / row_count>0 / intent: / cols: / value_between: / contains_plan: / anomaly:）")
    return ";".join(parts)


def _row_public(row: Any) -> dict[str, Any]:
    mapping = dict(row)
    return {
        "case_id": int(mapping.get("case_id") or 0),
        "question": str(mapping.get("question") or ""),
        "expected_sql": str(mapping.get("expected_sql") or ""),
        "expected_check": str(mapping.get("expected_check") or ""),
        "case_type": str(mapping.get("case_type") or "normal"),
    }


def save_case(
    question: str,
    case_type: str = "normal",
    expected_check: str = "row_count>0",
    expected_sql: str = "",
) -> dict[str, Any]:
    """写入评测用例；相同问题已存在时更新断言与类型（不重复新增）。"""
    clean_question = str(question or "").strip()
    if not clean_question:
        raise ValueError("问题不能为空")
    if len(clean_question) > 500:
        raise ValueError("问题太长（最多 500 字）")
    clean_type = str(case_type or "normal").strip()
    if clean_type not in CASE_TYPES:
        raise ValueError("用例类型只能是 normal / anomaly / unsafe / out_of_scope")
    clean_check = validate_check(expected_check)
    clean_sql = str(expected_sql or "").strip()[:4000]
    with db.get_rw_engine().begin() as conn:
        existing = (
            conn.execute(
                text(
                    "SELECT case_id, question, expected_sql, expected_check, case_type "
                    "FROM eval_case WHERE question = :question ORDER BY case_id LIMIT 1"
                ),
                {"question": clean_question},
            )
            .mappings()
            .first()
        )
        if existing is not None:
            conn.execute(
                text(
                    "UPDATE eval_case SET expected_check = :check_text, case_type = :case_type, "
                    "expected_sql = :expected_sql WHERE case_id = :case_id"
                ),
                {
                    "check_text": clean_check,
                    "case_type": clean_type,
                    "expected_sql": clean_sql or str(existing.get("expected_sql") or ""),
                    "case_id": int(existing["case_id"]),
                },
            )
            row = (
                conn.execute(
                    text(
                        "SELECT case_id, question, expected_sql, expected_check, case_type "
                        "FROM eval_case WHERE case_id = :case_id"
                    ),
                    {"case_id": int(existing["case_id"])},
                )
                .mappings()
                .first()
            )
            return {**_row_public(row), "created": False, "updated": True}
        next_id = int(conn.execute(text("SELECT COALESCE(MAX(case_id), 0) + 1 FROM eval_case")).scalar() or 1)
        conn.execute(
            text(
                "INSERT INTO eval_case (case_id, question, expected_sql, expected_check, case_type) "
                "VALUES (:case_id, :question, :expected_sql, :expected_check, :case_type)"
            ),
            {
                "case_id": next_id,
                "question": clean_question,
                "expected_sql": clean_sql,
                "expected_check": clean_check,
                "case_type": clean_type,
            },
        )
        row = (
            conn.execute(
                text(
                    "SELECT case_id, question, expected_sql, expected_check, case_type "
                    "FROM eval_case WHERE case_id = :case_id"
                ),
                {"case_id": next_id},
            )
            .mappings()
            .first()
        )
        return {**_row_public(row), "created": True, "updated": False}


def update_case(
    case_id: int,
    question: str,
    case_type: str = "normal",
    expected_check: str = "row_count>0",
    expected_sql: str = "",
) -> dict[str, Any]:
    """按 case_id 编辑用例；问题改成与其它用例重复时拒绝，避免一条问题两条断言冲突。"""
    target_id = int(case_id)
    clean_question = str(question or "").strip()
    if not clean_question:
        raise ValueError("问题不能为空")
    if len(clean_question) > 500:
        raise ValueError("问题太长（最多 500 字）")
    clean_type = str(case_type or "normal").strip()
    if clean_type not in CASE_TYPES:
        raise ValueError("用例类型只能是 normal / anomaly / unsafe / out_of_scope")
    clean_check = validate_check(expected_check)
    clean_sql = str(expected_sql or "").strip()[:4000]
    with db.get_rw_engine().begin() as conn:
        existing = (
            conn.execute(
                text("SELECT case_id FROM eval_case WHERE case_id = :case_id"),
                {"case_id": target_id},
            )
            .mappings()
            .first()
        )
        if existing is None:
            raise LookupError("评测用例不存在或已删除")
        duplicate = (
            conn.execute(
                text(
                    "SELECT case_id FROM eval_case "
                    "WHERE question = :question AND case_id <> :case_id LIMIT 1"
                ),
                {"question": clean_question, "case_id": target_id},
            )
            .mappings()
            .first()
        )
        if duplicate is not None:
            raise ValueError(f"已存在相同问题的用例（#{int(duplicate['case_id'])}），请直接编辑那一条")
        conn.execute(
            text(
                "UPDATE eval_case SET question = :question, case_type = :case_type, "
                "expected_check = :expected_check, expected_sql = :expected_sql "
                "WHERE case_id = :case_id"
            ),
            {
                "question": clean_question,
                "case_type": clean_type,
                "expected_check": clean_check,
                "expected_sql": clean_sql,
                "case_id": target_id,
            },
        )
        row = (
            conn.execute(
                text(
                    "SELECT case_id, question, expected_sql, expected_check, case_type "
                    "FROM eval_case WHERE case_id = :case_id"
                ),
                {"case_id": target_id},
            )
            .mappings()
            .first()
        )
    return {**_row_public(row), "created": False, "updated": True}


def delete_case(case_id: int) -> bool:
    """按 case_id 删除用例；返回是否确实删掉了一行。"""
    target_id = int(case_id)
    with db.get_rw_engine().begin() as conn:
        result = conn.execute(
            text("DELETE FROM eval_case WHERE case_id = :case_id"),
            {"case_id": target_id},
        )
    return bool(result.rowcount)


def list_cases(limit: int = 200) -> list[dict[str, Any]]:
    size = max(1, min(int(limit or 200), 500))
    with db.get_read_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT case_id, question, expected_sql, expected_check, case_type "
                    "FROM eval_case ORDER BY case_id DESC LIMIT :limit"
                ),
                {"limit": size},
            )
            .mappings()
            .all()
        )
    return [_row_public(row) for row in rows]
