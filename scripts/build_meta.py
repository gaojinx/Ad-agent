"""把 config/*.yaml 中的表结构与指标口径写入 ad_metric_meta，并构建向量。

用法：
    python scripts/build_meta.py
    python scripts/build_meta.py --no-embed
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine

from app.core import db, meta_store


def main() -> None:
    parser = argparse.ArgumentParser(description="构建元信息与向量")
    parser.add_argument("--no-embed", action="store_true", help="跳过 embedding，仅入库")
    parser.add_argument("--url", default="", help="覆盖数据库 URL")
    args = parser.parse_args()

    engine = create_engine(args.url) if args.url else db.get_rw_engine()
    result = meta_store.build_meta_store(engine, with_embed=not args.no_embed)

    print(
        f"[build_meta] docs={result['docs']} embedded={result['embedded']} "
        f"embedding_status={result['embedding_status']}"
    )
    if not result["embedded"]:
        print("[build_meta] embedding 未启用；可在 .env 设置 EMBEDDING_ENABLED=true 后重建")


if __name__ == "__main__":
    main()
