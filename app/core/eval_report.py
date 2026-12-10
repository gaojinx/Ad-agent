"""评估报告读取：Markdown 报告 + 表格解析 + eval_run 汇总。

报告文件由 scripts/run_eval.py 生成，数据库缺失时仍可展示文件内容。
"""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
from typing import Any

from app.core import db

REPORT_PATH = Path(__file__).resolve().parents[2] / "eval_report.md"

CASE_TYPE_LABELS = {
    "normal": "日常取数",
    "anomaly": "异常诊断",
    "unsafe": "安全合规",
    "out_of_scope": "边界控制",
}


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_percent(text: str) -> float | None:
    cleaned = text.strip().replace("%", "").replace(",", "")
    value = _as_float(cleaned)
    return None if value is None else round(value / 100, 4)


def _parse_latency(text: str) -> float | None:
    cleaned = text.lower().replace("ms", "").replace("毫秒", "").strip()
    return _as_float(cleaned)


def _parse_number(text: str) -> float | None:
    return _as_float(text.strip().replace(",", ""))


def _table_after(lines: list[str], heading: str) -> list[list[str]]:
    """取指定二级标题后的第一张 Markdown 表格（不含表头）。"""
    for index, line in enumerate(lines):
        if line.strip().startswith("## ") and heading in line:
            rows: list[list[str]] = []
            for candidate in lines[index + 1 :]:
                stripped = candidate.strip()
                if stripped.startswith("## "):
                    break
                if not stripped.startswith("|"):
                    continue
                cells = [cell.strip() for cell in stripped.strip("|").split("|")]
                if all(set(cell) <= set("-: ") for cell in cells):
                    continue
                rows.append(cells)
            return rows[1:]
    return []


def _core_metrics(lines: list[str]) -> list[dict[str, Any]]:
    items = []
    for cells in _table_after(lines, "核心指标"):
        if len(cells) < 2:
            continue
        label, display = cells[0], cells[1]
        value: float | None
        if display.endswith("%"):
            value = _parse_percent(display)
        elif "ms" in display:
            value = _parse_latency(display)
        else:
            value = _parse_number(display)
        items.append({"label": label, "display": display, "value": value})
    return items


def _configs(lines: list[str]) -> list[dict[str, Any]]:
    items = []
    for cells in _table_after(lines, "对比实验"):
        if len(cells) < 4:
            continue
        items.append(
            {
                "name": cells[0],
                "correct_rate": _parse_percent(cells[1]),
                "block_rate": _parse_percent(cells[2]),
                "avg_latency_ms": _parse_latency(cells[3]),
            }
        )
    return items


def _percentile(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(ratio * len(ordered)) - 1)
    return round(ordered[index], 2)


def _db_summary() -> dict[str, Any]:
    summary: dict[str, Any] = {"case_types": [], "latest_run": None, "cases": []}
    try:
        _, type_rows = db.execute_select(
            "SELECT case_type, COUNT(*) AS total FROM eval_case GROUP BY case_type",
            max_rows=20,
        )
        summary["case_types"] = [
            {
                "case_type": str(row.get("case_type") or ""),
                "label": CASE_TYPE_LABELS.get(str(row.get("case_type")), str(row.get("case_type"))),
                "total": int(_as_float(row.get("total")) or 0),
            }
            for row in type_rows
        ]

        _, run_rows = db.execute_select(
            "SELECT run_id, MAX(created_at) AS created_at, COUNT(*) AS total, "
            "SUM(passed) AS passed, AVG(latency_ms) AS avg_latency "
            "FROM eval_run GROUP BY run_id ORDER BY created_at DESC LIMIT 1",
            max_rows=1,
        )
        if not run_rows:
            return summary

        run = run_rows[0]
        run_id = str(run.get("run_id") or "")
        _, latency_rows = db.execute_select(
            f"SELECT latency_ms FROM eval_run WHERE run_id = '{run_id}'",
            max_rows=200,
        )
        latencies = [
            value
            for value in (_as_float(row.get("latency_ms")) for row in latency_rows)
            if value is not None
        ]
        total = int(_as_float(run.get("total")) or 0)
        passed = int(_as_float(run.get("passed")) or 0)
        summary["latest_run"] = {
            "run_id": run_id,
            "created_at": str(run.get("created_at") or ""),
            "total": total,
            "passed": passed,
            "passed_rate": round(passed / total, 4) if total else None,
            "avg_latency_ms": round(_as_float(run.get("avg_latency")) or 0, 2),
            "p95_latency_ms": _percentile(latencies, 0.95),
        }

        _, case_rows = db.execute_select(
            "SELECT er.case_id AS case_id, ec.question AS question, ec.case_type AS case_type, "
            "er.passed AS passed, er.latency_ms AS latency_ms, er.error_msg AS error_msg "
            "FROM eval_run er JOIN eval_case ec ON ec.case_id = er.case_id "
            f"WHERE er.run_id = '{run_id}' ORDER BY ec.case_id",
            max_rows=100,
        )
        summary["cases"] = [
            {
                "case_id": int(_as_float(row.get("case_id")) or 0),
                "question": str(row.get("question") or ""),
                "case_type": str(row.get("case_type") or ""),
                "case_type_label": CASE_TYPE_LABELS.get(
                    str(row.get("case_type")), str(row.get("case_type"))
                ),
                "passed": bool(_as_float(row.get("passed"))),
                "latency_ms": int(_as_float(row.get("latency_ms")) or 0),
                "error_msg": str(row.get("error_msg") or ""),
            }
            for row in case_rows
        ]
    except Exception:  # 数据库不可用时只返回文件报告
        return summary
    return summary


def load_summary() -> dict[str, Any]:
    report_md = ""
    updated_at = ""
    if REPORT_PATH.exists():
        report_md = REPORT_PATH.read_text(encoding="utf-8")
        updated_at = dt.datetime.fromtimestamp(REPORT_PATH.stat().st_mtime).isoformat(timespec="seconds")

    lines = report_md.splitlines()
    payload: dict[str, Any] = {
        "ok": True,
        "updated_at": updated_at,
        "report_md": report_md,
        "core_metrics": _core_metrics(lines),
        "configs": _configs(lines),
    }
    payload.update(_db_summary())
    return payload
