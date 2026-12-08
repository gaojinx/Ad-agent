"""命令行冒烟入口：python -m app.cli "上周各计划消耗和线索成本"."""

from __future__ import annotations

import argparse
import json

from app.core.graph import run_agent


def main() -> None:
    parser = argparse.ArgumentParser(description="短视频投放数据分析 Agent CLI")
    parser.add_argument("question", help="自然语言问题")
    parser.add_argument("--json", action="store_true", help="输出完整 JSON 调试信息")
    args = parser.parse_args()

    result = run_agent(args.question)

    if args.json:
        payload = {
            "request_id": result.get("request_id"),
            "intent": result.get("intent"),
            "sql": result.get("sql"),
            "sql_valid": result.get("sql_valid"),
            "retry_count": result.get("retry_count"),
            "row_count": len(result.get("rows", [])),
            "anomaly_count": len(result.get("anomalies", [])),
            "latency_ms": result.get("latency_ms"),
            "report": result.get("report"),
            "trace": result.get("trace", []),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print(result.get("report", ""))
    if result.get("sql"):
        print(f"\n---\nSQL: {result['sql']}")
        print(f"耗时: {result.get('latency_ms')} ms，返回 {len(result.get('rows', []))} 行")


if __name__ == "__main__":
    main()
