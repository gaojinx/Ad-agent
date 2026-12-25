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
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Iterator

import httpx
import pandas as pd

from app.config import get_settings, update_runtime_settings
from app.core import bilibili_api, data_import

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
    # 窗口内数据源返回 0 行：水位保持不变，避免一次异常空响应把中间日期永久跳过
    empty_window: bool = False
    # 手动指定日期区间补数：只回补目标区间，不改变定时任务的同步水位
    manual: bool = False

    def as_markdown(self) -> str:
        created = "新建" if self.created else "增量更新"
        if self.empty_window:
            return (
                f"## 数据同步完成（窗口内无数据）\n\n"
                f"- 目标表：`{self.table_name}`（{self.platform}）\n"
                f"- 窗口：{self.date_start} ~ {self.date_end}\n"
                f"- 本次数据源未返回任何行，**同步水位保持不变**，下次运行会继续尝试补拉该窗口。\n"
                f"- 如果连续多次为空，请检查数据源配置、令牌是否有效以及对应账号是否有投放数据。\n"
            )
        title = "手动补数完成" if self.manual else "数据同步完成"
        extra = (
            "- 本次为指定区间补数，不改变定时任务原有的同步水位。\n"
            if self.manual
            else ""
        )
        return (
            f"## {title}\n\n"
            f"- 目标表：`{self.table_name}`（{self.platform}，{created}）\n"
            f"- 窗口：{self.date_start} ~ {self.date_end}\n"
            f"- 写入 {self.imported_rows} 行，其中覆盖旧数据 {self.replaced_rows} 行\n"
            f"{extra}"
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

    def _request_params(
        self, start: date, end: date, page: int
    ) -> dict[str, Any]:
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "dimensions": "stat_time,ad_id",
            "metrics": "show_cnt,click_cnt,cost,convert_cnt,leads_cnt,pay_amount",
            "page": page,
            "page_size": PAGE_SIZE,
            "access_token": self.token,
        }

    def _headers(self) -> dict[str, str]:
        return {}

    def _fetch_page(
        self, client: httpx.Client, start: date, end: date, page: int
    ) -> tuple[list[dict[str, Any]], int]:
        params = self._request_params(start, end, page)
        for attempt in range(_MAX_429_RETRIES + 1):
            response = client.get(
                f"{self.base_url}/open_api/v3.0/report/integrated/get/",
                params=params,
                headers=self._headers(),
            )
            if response.status_code == 429 and attempt < _MAX_429_RETRIES:
                wait = _retry_after_seconds(response)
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
        raise DataSourceError("数据源拉取失败")  # 循环内路径必 return/raise，此行仅为类型完整

    @staticmethod
    def _convert_row(item: dict[str, Any]) -> dict[str, Any]:
        # 真实 API 的维度/指标常嵌套在 dimensions / metrics 中，模拟契约为扁平结构，两种都兼容
        flat: dict[str, Any] = {}
        for key, value in item.items():
            if key in {"dimensions", "metrics"} and isinstance(value, dict):
                flat.update(value)
            else:
                flat[key] = value
        row: dict[str, Any] = {}
        for key, value in flat.items():
            mapped = _OCEANENGINE_FIELD_MAP.get(str(key))
            if mapped:
                row[mapped] = value
        # 报表接口可能只返回 ad_id，名称/日期放在维度里或需要单独映射的情况兜底
        if "plan_id" not in row and "ad_id" in flat:
            row["plan_id"] = flat["ad_id"]
        return row


class OceanEngineProvider(MockOceanEngineProvider):
    """真实巨量引擎 Marketing API 数据源（OAuth 访问令牌 + 广告主 ID）。

    与模拟源共用分页 / 429 退避 / 字段映射逻辑；在
    「设置 → AI 与数据 → 数据源」页面配置访问令牌与广告主 ID 后即可使用，
    任务同步选择数据源「oceanengine」。
    """

    name = "oceanengine"
    platform_label = "巨量引擎"

    def __init__(self, base_url: str = "", token: str = "", advertiser_id: str = "", timeout: int = 0):
        settings = get_settings()
        self.base_url = (base_url or settings.oceanengine_base_url).rstrip("/")
        self.token = token or settings.oceanengine_access_token
        self.advertiser_id = str(advertiser_id or settings.oceanengine_advertiser_id).strip()
        self.timeout = timeout or int(settings.oceanengine_timeout_sec or 30)
        if not self.token:
            raise DataSourceError(
                "未配置巨量引擎访问令牌，请到「设置 → AI 与数据 → 数据源」页面填写")

        if not self.advertiser_id:
            raise DataSourceError(
                "未配置巨量引擎广告主 ID，请到「设置 → AI 与数据 → 数据源」页面填写")


    def _request_params(self, start: date, end: date, page: int) -> dict[str, Any]:
        params = super()._request_params(start, end, page)
        params.pop("access_token", None)
        params["advertiser_id"] = self.advertiser_id
        return params

    def _headers(self) -> dict[str, str]:
        return {"Access-Token": self.token}

    def _fetch_page(
        self, client: httpx.Client, start: date, end: date, page: int
    ) -> tuple[list[dict[str, Any]], int]:
        try:
            return super()._fetch_page(client, start, end, page)
        except DataSourceError as exc:
            if "401" in str(exc) or "403" in str(exc):
                raise DataSourceError(
                    "巨量引擎令牌无效或已过期，请到「设置 → AI 与数据 → 数据源」页面更新访问令牌"
                ) from exc
            raise


def _persist_bilibili_tokens(fields: dict[str, str]) -> None:
    """令牌刷新后写回运行时配置（runtime_settings.json），供后续同步复用新令牌。"""
    update_runtime_settings(fields)


class BilibiliProvider(DataSourceProvider):
    """真实哔哩哔哩 MAPI 数据源（OAuth 2.0 令牌 + 自定义报表 v3）。

    依据 B站《开发者接入最佳实践》：用 access_token（失效自动用 refresh_token
    刷新）调用 `/takumi/api/open_api/report/v3/custom/query` 拉取账户日报。
    报表接口单次只允许查询 1 天，因此按日期逐日拉取、按账户逐页翻页。
    """

    name = "bilibili"
    platform_label = "哔哩哔哩"

    def __init__(
        self,
        base_url: str = "",
        access_token: str = "",
        refresh_token: str = "",
        account_ids: str = "",
        subject_type: str = "",
        subject_id: str = "",
        timeout: int = 0,
        on_token_refresh=None,
    ):
        settings = get_settings()
        self.base_url = (
            base_url or settings.bilibili_base_url or bilibili_api.DEFAULT_BASE_URL
        ).rstrip("/")
        self.access_token = (access_token or settings.bilibili_access_token or "").strip()
        self.refresh_token = (refresh_token or settings.bilibili_refresh_token or "").strip()
        self.timeout = timeout or int(settings.bilibili_timeout_sec or 30)
        if not self.access_token and not self.refresh_token:
            raise DataSourceError(
                "未配置哔哩哔哩 MAPI 令牌，请到「设置 → 数据源」页面完成 OAuth 授权"
            )
        raw_ids = account_ids if account_ids != "" else settings.bilibili_account_ids
        try:
            self.account_ids = bilibili_api.parse_account_ids(raw_ids)
        except bilibili_api.BilibiliApiError as exc:
            raise DataSourceError(str(exc)) from exc
        self.subject_type = str(
            subject_type if subject_type != "" else settings.bilibili_subject_type or ""
        ).strip()
        self.subject_id = str(
            subject_id if subject_id != "" else settings.bilibili_subject_id or ""
        ).strip()
        self.client = bilibili_api.BilibiliClient(
            base_url=self.base_url,
            access_token=self.access_token,
            refresh_token=self.refresh_token,
            timeout=self.timeout,
            subject_type=self.subject_type,
            subject_id=self.subject_id,
            on_token_refresh=on_token_refresh or _persist_bilibili_tokens,
        )

    def _resolve_accounts(self) -> list[tuple[str, str]]:
        advertisers: list[dict[str, Any]] = []
        try:
            advertisers = self.client.list_all_advertisers()
        except bilibili_api.BilibiliApiError as exc:
            if not self.account_ids:
                raise DataSourceError(str(exc)) from exc
            logger.warning("bilibili list advertisers failed, fallback to account_ids: %s", exc)
        name_by_id = {
            str(item.get("account_id")): str(item.get("account_name") or "").strip()
            for item in advertisers
            if item.get("account_id") not in (None, "")
        }
        if self.account_ids:
            return [
                (account_id, name_by_id.get(account_id, ""))
                for account_id in self.account_ids
            ]
        accounts = [
            (str(item.get("account_id")), str(item.get("account_name") or "").strip())
            for item in advertisers
            if item.get("account_id") not in (None, "")
        ]
        if not accounts:
            raise DataSourceError(
                "当前授权范围内没有可用广告账户，请在 B站授权页选择要授权的账户后重新授权"
            )
        return accounts

    def fetch_window(self, start: date, end: date) -> Iterator[list[dict[str, Any]]]:
        try:
            accounts = self._resolve_accounts()
            day = start
            while day <= end:
                day_rows: list[dict[str, Any]] = []
                for account_id, account_name in accounts:
                    day_rows.extend(
                        self.client.fetch_report_day(
                            account_id=account_id,
                            day=day,
                            account_name=account_name,
                        )
                    )
                if day_rows:
                    yield day_rows
                day += timedelta(days=1)
        except bilibili_api.BilibiliApiError as exc:
            raise DataSourceError(f"哔哩哔哩数据拉取失败：{exc}") from exc
        except ValueError as exc:
            raise DataSourceError(f"哔哩哔哩广告账户 ID 不合法：{exc}") from exc


PROVIDERS: dict[str, type[DataSourceProvider]] = {
    MockOceanEngineProvider.name: MockOceanEngineProvider,
    OceanEngineProvider.name: OceanEngineProvider,
    BilibiliProvider.name: BilibiliProvider,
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


def _manual_window(date_start: str, date_end: str) -> tuple[date, date]:
    """校验手动补数区间：格式合法、起止不倒挂、跨度不超过 90 天、不晚于今天。"""
    try:
        start = date.fromisoformat(str(date_start)[:10])
        end = date.fromisoformat(str(date_end)[:10])
    except ValueError as exc:
        raise DataSourceError("补数日期格式应为 YYYY-MM-DD") from exc
    if start > end:
        raise DataSourceError("补数开始日期不能晚于结束日期")
    if end > date.today():
        raise DataSourceError("补数结束日期不能晚于今天")
    if (end - start).days > 90:
        raise DataSourceError("单次补数范围不能超过 90 天，请分段补数")
    return start, end


def run_sync(
    source: str,
    table_name: str,
    display_name: str = "",
    lookback_days: int = 7,
    last_synced: str | None = None,
    engine=None,
    date_start: str | None = None,
    date_end: str | None = None,
) -> tuple[SyncResult, str]:
    """拉取一个窗口并幂等写回；返回 (结果, 新水位日期字符串)。

    普通模式按水位窗口拉取；传入 date_start/date_end 时为手动补数，只回补指定区间。
    写回复用 data_import 的"平台+日期先删后插"合并：同窗口重跑行数不变。
    窗口内 0 行不会推进水位（SyncResult.empty_window=True），由调度器保留原水位。
    """
    provider = get_provider(source)
    manual = bool(date_start and date_end)
    if date_start or date_end:
        if not (date_start and date_end):
            raise DataSourceError("补数需要同时指定开始日期和结束日期")
        start, end = _manual_window(date_start, date_end)
    else:
        start, end = _sync_window(last_synced, lookback_days)

    batches = list(provider.fetch_window(start, end))
    total_rows = sum(len(batch) for batch in batches)
    if not batches or total_rows == 0:
        result = SyncResult(
            table_name=table_name or f"{provider.name}_{end.isoformat()}",
            platform=provider.platform_label,
            date_start=start.isoformat(),
            date_end=end.isoformat(),
            imported_rows=0,
            replaced_rows=0,
            created=False,
            empty_window=True,
            manual=manual,
        )
        return result, end.isoformat()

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
        manual=manual,
    )
    return result, end.isoformat()
