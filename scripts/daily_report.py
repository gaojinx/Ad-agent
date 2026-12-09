"""每日投放日报：生成 Markdown 落盘，可选推送企业微信群机器人。

用法：
    python scripts/daily_report.py                      # 写 reports/日报-YYYYMMDD.md
    python scripts/daily_report.py --push               # 推送到 WECOM_WEBHOOK 环境变量指定的机器人
    python scripts/daily_report.py --wecom-webhook URL  # 显式指定 webhook
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.graph import run_agent
from app.core.meta_store import build_column_meta

REPORT_DIR = Path("reports")
WECOM_MARKDOWN_LIMIT = 4096  # 企业微信 markdown 消息字节上限
TABLE_ROW_LIMIT = 15


def _fmt(value) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, float):
        return f"{value:,.2f}"
    return str(value)


def _data_table(columns: list[str], rows: list[dict], limit: int = TABLE_ROW_LIMIT) -> str:
    """核心数据表：column_meta 中文标签，最多 limit 行。"""
    if not rows:
        return "_无数据_"
    meta = {item["key"]: item for item in build_column_meta(columns)}
    preferred = ("plan_name", "channel", "creative_title", "cost", "leads", "cpl",
                 "ctr", "cvr", "roi", "cpm", "impression", "click", "revenue")
    selected = [column for column in columns if column in preferred] or columns[:6]
    header = [meta.get(column, {}).get("label", column) for column in selected]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in selected) + " |",
    ]
    for row in rows[:limit]:
        cells = []
        for column in selected:
            raw = row.get(column)
            if meta.get(column, {}).get("type") == "percent" and isinstance(raw, (int, float)):
                cells.append(f"{raw * 100:.2f}%")
            else:
                cells.append(_fmt(raw))
        lines.append("| " + " | ".join(cells) + " |")
    if len(rows) > limit:
        lines.append(f"\n_仅展示前 {limit} 行，共 {len(rows)} 行。_")
    return "\n".join(lines)


def _anomaly_table(anomalies: list[dict], limit: int = 10) -> str:
    if not anomalies:
        return "无"
    lines = ["| 指标 | 对象 | 当前值 | 阈值 | 偏离 |", "| --- | --- | --- | --- | --- |"]
    for item in anomalies[:limit]:
        level = "高" if item.get("level") == "high" else "低"
        label = item.get("metric_label") or item.get("metric_name") or item.get("metric", "")
        lines.append(
            f"| {label} [{level}] | {item.get('object', '')} | {item.get('value', '')}"
            f" | {item.get('threshold', '')} | {item.get('ratio') or item.get('deviation') or '-'} |"
        )
    return "\n".join(lines)


def build_report(question: str) -> tuple[str, str]:
    """报告 = 对话式结论 + 核心数据表 + 异常表（落盘文件给人离线看，不能只有结论）。"""
    result = run_agent(question)
    report = result.get("report", "")
    rows = result.get("rows", [])
    sections = [report]
    if rows:
        sections.append("## 核心数据\n\n" + _data_table(result.get("columns", []), rows))
        sections.append("## 异常提醒\n\n" + _anomaly_table(result.get("anomalies", [])))
    return "\n\n".join(sections), result.get("request_id", "")


def push_wecom(content: str, webhook: str) -> None:
    payload = json.dumps(
        {"msgtype": "markdown", "markdown": {"content": content[:WECOM_MARKDOWN_LIMIT]}}
    ).encode("utf-8")
    request = urllib.request.Request(
        webhook, data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("errcode") != 0:
        raise RuntimeError(f"企业微信推送失败：{body}")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成并推送每日投放日报")
    parser.add_argument("--question", default="生成昨日投放日报")
    parser.add_argument("--out-dir", default=str(REPORT_DIR))
    parser.add_argument("--push", action="store_true", help="推送到 WECOM_WEBHOOK 指定的机器人")
    parser.add_argument("--wecom-webhook", default="", help="企业微信群机器人 webhook")
    args = parser.parse_args()

    report, request_id = build_report(args.question)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"日报-{datetime.now():%Y%m%d}.md"
    path.write_text(report, encoding="utf-8")
    print(f"[daily_report] 已生成 {path}（request_id={request_id}）")

    webhook = args.wecom_webhook or os.getenv("WECOM_WEBHOOK", "")
    if args.push and not webhook:
        raise RuntimeError("未配置企业微信 webhook：请设置 WECOM_WEBHOOK 或传入 --wecom-webhook")
    if webhook:
        push_wecom(report, webhook)
        print("[daily_report] 已推送企业微信")


if __name__ == "__main__":
    main()
