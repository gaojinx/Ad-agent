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

REPORT_DIR = Path("reports")
WECOM_MARKDOWN_LIMIT = 4096  # 企业微信 markdown 消息字节上限


def build_report(question: str) -> tuple[str, str]:
    result = run_agent(question)
    return result.get("report", ""), result.get("request_id", "")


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
