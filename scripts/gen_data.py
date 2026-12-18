"""生成 90 天模拟投放数据（CLI 薄壳，逻辑在 app/core/demo_data.py）。

用法：
    python scripts/gen_data.py            # 重建（先清空）
    python scripts/gen_data.py --append   # 追加
    python scripts/gen_data.py --url sqlite:///./dev.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.demo_data import generate_demo_data


def main() -> None:
    parser = argparse.ArgumentParser(description="生成模拟投放数据")
    parser.add_argument("--url", default="", help="覆盖数据库 URL，例如 sqlite:///./dev.db")
    parser.add_argument("--append", action="store_true", help="追加数据，不清空已有数据")
    args = parser.parse_args()

    result = generate_demo_data(append=args.append, url=args.url)
    print(
        f"[gen_data] plans={result['plans']} creatives={result['creatives']} "
        f"stats={result['stats']} range={result['date_start']} ~ {result['date_end']}"
    )
    print(f"[gen_data] 已埋异常：{result['anomalies']}")


if __name__ == "__main__":
    main()
