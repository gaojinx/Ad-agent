"""数据源适配器与定时同步引擎（拉式通道）。

个人拿不到巨量/磁力企业 API 资质，所以数据源做成适配器：
- MockOceanEngineProvider 按 Marketing API 公开契约调用本地模拟服务
  （scripts/mock_oceanengine_api.py），分页/限流/token 逻辑与真实接入一致，
  换 base_url + 凭证即接真；
- 同步引擎 run_sync 负责水位推进（任务字段存最近同步日）、按日窗口幂等写回
  （复用 data_import._import_merge 的"平台+日期先删后插"）、成功/失败经
  notifier 推 webhook。

推式通道（文件夹监听）见 app/core/folder_watch.py，与本模块共用 imported_table
登记与元信息注入。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Iterator

import httpx

from app.config import get_settings
from app.core import data_import

logger = logging.getLogger(__name__)

# 巨量 Marketing API 原始字段 -> 项目语义列（Provider 侧转换，与平台报表表头词典同源）
_OCEANENGINE_FIELD_MAP = {
    "stat_time": "stat_date",
    "ad_id": "plan_id",
    "ad_name": "plan_name",
    "campaign_name": "campaign_name",
    "account_name": "account_name",
    "show_cnt": "impression",
    "click_cnt": "click",
    "cost": "cost",
    "convert_cnt": "conversion",
    "leads_cnt": "leads",
    "pay_amount": "revenue",
}

PAGE_SIZE = 100
_MAX_429_RETRIES = 3


class DataSourceError(RuntimeError):
    """数据源拉取失败（网络/鉴权/契约不符），可直接作为任务失败原因。"""


@dataclass
class SyncResult:
    table_name: str
    platform: str
    date_start: str
    date_end: str
    imported_rows: int
    replaced_rows: int
    created: bool

    def as_markdown(self) -> str:
        created = "新建" if self.created else "增量更新"
        return (
            f"## 数据同步完成\n\n"
            f"- 目标表：`{self.table_name}`（{self.platform}，{created}）\n"
            f"- 窗口：{self.date_start} ~ {self.date_end}\n"
            f"- 写入 {self.imported_rows} 行，其中覆盖旧数据 {self.replaced_rows} 行\n"
        )


class DataSourceProvider:
    """数据源适配器接口：按日期窗口拉取，产出语义列名的行批次。"""

    name: str = ""
    platform_label: str = ""

    def fetch_window(self, start: date, end: date) -> Iterator[list[dict[str, Any]]]:
        raise NotImplementedError


def _retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return min(float(value), 10.0)
    except (TypeError, ValueError):
        return None


class MockOceanEngineProvider(DataSourceProvider):
    """模拟巨量引擎数据源：调用本地契约级 mock 服务。

    请求/响应形状、分页（page_info）、access_token 校验、429 限流均按
    Marketing API /v3.0/report/integrated/get 公开契约模拟。
    """

    name = "mock_oceanengine"
    platform_label = "巨量引擎（模拟）"

    def __init__(self, base_url: str = "", token: str = "", timeout: int = 15):
        settings = get_settings()
        self.base_url = (base_url or settings.mock_oe_base_url).rstrip("/")
        self.token = token or settings.mock_oe_token
        self.timeout = timeout

    def fetch_window(self, start: date, end: date) -> Iterator[list[dict[str, Any]]]:
        page = 1
        with httpx.Client(timeout=self.timeout) as client:
            while True:
                rows, total_page = self._fetch_page(client, start, end, page)
                if rows:
                    yield rows
                if page >= total_page:
                    return
                page += 1

    def _fetch_page(
        self, client: httpx.Client, start: date, end: date, page: int
    ) -> tuple[list[dict[str, Any]], int]:
        params = {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "dimensions": "stat_time,ad_id",
            "metrics": "show_cnt,click_cnt,cost,convert_cnt,leads_cnt,pay_amount",
            "page": page,
            "page_size": PAGE_SIZE,
            "access_token": self.token,
        }
        last_error = ""
        for attempt in range(_MAX_429_RETRIES + 1):
            response = client.get(
                f"{self.base_url}/open_api/v3.0/report/integrated/get/", params=params
            )
            if response.status_code == 429 and attempt < _MAX_429_RETRIES:
                wait = _retry_after_seconds(response)
                import time

                time.sleep(wait if wait is not None else 2.0 * (attempt + 1))
                continue
            if response.status_code == 429:
                raise DataSourceError("数据源持续限流（429），已停止重试")
            if response.status_code != 200:
                raise DataSourceError(f"数据源 HTTP {response.status_code}")
            try:
                body = response.json()
            except ValueError as exc:
                raise DataSourceError(f"数据源响应不是 JSON：{exc}") from exc
            if body.get("code") not in (0, "0"):
                raise DataSourceError(
                    f"数据源业务错误：{str(body.get('message'))[:160]}"
                )
            data = body.get("data") or {}
            rows = [self._convert_row(item) for item in (data.get("list") or [])]
            page_info = data.get("page_info") or {}
            total_page = int(page_info.get("total_page") or 1)
            return rows, total_page
        raise DataSourceError(f"数据源拉取失败：{last_error}")

    @staticmethod
    def _convert_row(item: dict[str, Any]) -> dict[str, Any]:
        row: dict[str, Any] = {}
        for key, value in item.items():
            mapped = _OCEANENGINE_FIELD_MAP.get(str(key))
            if mapped:
                row[mapped] = value
        return row


PROVIDERS: dict[str, type[DataSourceProvider]] = {
    MockOceanEngineProvider.name: MockOceanEngineProvider,
}


def get_provider(name: str) -> DataSourceProvider:
    provider_cls = PROVIDERS.get((name or "").strip())
    if provider_cls is None:
        known = "、".join(sorted(PROVIDERS))
        raise DataSourceError(f"未知数据源 {name}；可用：{known}")
    return provider_cls()


def _sync_window(
    last_synced: str | None, lookback_days: int
) -> tuple[date, date]:
    """窗口 = [max(水位+1, 昨天-回看+1), 昨天]；数据平台报表普遍 T+1。"""
    yesterday = date.today() - timedelta(days=1)
    floor = yesterday - timedelta(days=max(lookback_days, 1) - 1)
    if last_synced:
        try:
            watermark = date.fromisoformat(str(last_synced)[:10]) + timedelta(days=1)
        except ValueError:
            watermark = floor
        start = max(watermark, floor)
    else:
        start = floor
    if start > yesterday:
        # 水位已到昨天：本次退化为重拉昨天一天，保证幂等可重跑
        start = yesterday
    return start, yesterday


def run_sync(
    source: str,
    table_name: str,
    display_name: str = "",
    lookback_days: int = 7,
    last_synced: str | None = None,
    engine=None,
) -> tuple[SyncResult, str]:
    """拉取一个窗口并幂等写回；返回 (结果, 新水位日期字符串)。

    写回复用 data_import 的"平台+日期先删后插"合并：同窗口重跑行数不变。
    """
    provider = get_provider(source)
    start, end = _sync_window(last_synced, lookback_days)

    batches = list(provider.fetch_window(start, end))
    total_rows = sum(len(batch) for batch in batches)
    if not batches or total_rows == 0:
        # 空窗口也算成功：只推进水位
        result = SyncResult(
            table_name=table_name,
            platform=provider.platform_label,
            date_start=start.isoformat(),
            date_end=end.isoformat(),
            imported_rows=0,
            replaced_rows=0,
            created=False,
        )
        return result, end.isoformat()

    import pandas as pd

    frame = pd.DataFrame(
        [row for batch in batches for row in batch]
    )
    # 转成 CSV bytes 走 import_table 的 platform 合并通道（列映射/建表/登记全套复用）
    payload = frame.to_csv(index=False).encode("utf-8")
    target_name = table_name or f"{provider.name}_{end.isoformat()}"
    outcome = data_import.import_table(
        f"{provider.name}_{start.isoformat()}_{end.isoformat()}.csv",
        payload,
        table_name=target_name,
        display_name=display_name or provider.platform_label,
        platform=provider.platform_label,
        merge=True,
        engine=engine,
    )
    result = SyncResult(
        table_name=outcome["table_name"],
        platform=provider.platform_label,
        date_start=start.isoformat(),
        date_end=end.isoformat(),
        imported_rows=int(outcome.get("imported_rows", outcome.get("row_count", 0)) or 0),
        replaced_rows=int(outcome.get("replaced_rows", 0) or 0),
        created=bool(outcome.get("created")),
    )
    return result, end.isoformat()
