"""契约级模拟巨量引擎数据源（演示用途）。

按 Marketing API /v3.0/report/integrated/get/ 公开契约的形状实现：
- 参数：start_date / end_date / dimensions / metrics / page / page_size / access_token
- 响应：{"code":0,"message":"success","data":{"list":[...],"page_info":{...}}}
- 行为：确定性数据（按日期种子，同步可复现）、每页 page_size 行强制翻页、
  token 错误返回业务错误码、按 MOCK_OE_429_RATE 概率返回 429 + Retry-After。

数据完全合成，仅用于验证同步管道；换真实 base_url + 凭证即可接真。

用法：
    python scripts/mock_oceanengine_api.py            # 默认 127.0.0.1:8021
    MOCK_OE_PORT=8030 MOCK_OE_429_RATE=0 python scripts/mock_oceanengine_api.py
"""

from __future__ import annotations

import os
import random
from datetime import date, timedelta

from fastapi import FastAPI, Query, Response

app = FastAPI(title="Mock OceanEngine Data Source", version="demo")

TOKEN = os.getenv("MOCK_OE_TOKEN", "demo-token")
RATE_429 = float(os.getenv("MOCK_OE_429_RATE", "0.0"))  # 默认不限流，测试时按需调

_PLANS = [
    ("1001", "春季新品爆量计划"),
    ("1002", "本地生活探店"),
    ("1003", "小红书种草季"),
    ("1004", "大促预热蓄水"),
    ("1005", "老客复购召回"),
]
_ACCOUNTS = ["巨量演示账户A", "巨量演示账户B"]


def _rows_for_day(day: date) -> list[dict]:
    """确定性生成某天每个计划的指标行（种子=日期序号）。"""
    rng = random.Random(day.toordinal())
    rows = []
    for account in _ACCOUNTS:
        for plan_id, plan_name in _PLANS:
            impression = rng.randint(40000, 220000)
            ctr = rng.uniform(0.008, 0.032)
            click = max(50, int(impression * ctr))
            leads = rng.randint(5, 90)
            cost = round(leads * rng.uniform(55, 150) + click * 0.25, 2)
            rows.append(
                {
                    "stat_time": day.isoformat(),
                    "ad_id": plan_id,
                    "ad_name": plan_name,
                    "account_name": account,
                    "show_cnt": impression,
                    "click_cnt": click,
                    "cost": cost,
                    "convert_cnt": int(leads * rng.uniform(0.3, 0.75)),
                    "leads_cnt": leads,
                    "pay_amount": round(cost * rng.uniform(0.6, 1.8), 2),
                }
            )
    return rows


@app.get("/open_api/v3.0/report/integrated/get/")
def report_integrated_get(
    response: Response,
    start_date: str = Query(...),
    end_date: str = Query(...),
    dimensions: str = Query(default=""),
    metrics: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=200),
    access_token: str = Query(default=""),
):
    if RATE_429 > 0 and random.random() < RATE_429:
        response.status_code = 429
        response.headers["Retry-After"] = "1"
        return {"code": -1, "message": "rate limited"}
    if access_token != TOKEN:
        return {"code": 40105, "message": "access_token invalid"}
    try:
        day_start = date.fromisoformat(start_date[:10])
        day_end = date.fromisoformat(end_date[:10])
    except ValueError:
        return {"code": 40001, "message": "date range invalid"}

    all_rows: list[dict] = []
    current = day_start
    while current <= day_end:
        all_rows.extend(_rows_for_day(current))
        current += timedelta(days=1)

    total_number = len(all_rows)
    total_page = max(1, (total_number + page_size - 1) // page_size)
    chunk = all_rows[(page - 1) * page_size : page * page_size]
    return {
        "code": 0,
        "message": "success",
        "data": {
            "list": chunk,
            "page_info": {
                "page": page,
                "page_size": page_size,
                "total_page": total_page,
                "total_number": total_number,
            },
        },
    }


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("MOCK_OE_PORT", "8021"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
