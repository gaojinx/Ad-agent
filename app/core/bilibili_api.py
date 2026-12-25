"""哔哩哔哩商业化 MAPI（三连竞价推广）接入。

依据 B站官方《开发者接入最佳实践》（articleId=1935）与相关接口文档实现：

- OAuth 2.0 授权码模式：拼接授权链接 → 用 code 换取 access_token / refresh_token
  （POST /takumi/api/open_api/oauth2/token，表单提交）→ 到期前用 refresh_token 刷新；
- 授权范围校验：获取授权主体列表（/oauth2/subjects）与授权账户列表
  （/oauth2/advertisers，按主体分页）；
- 投放报表：自定义报表（POST /report/v3/custom/query，JSON 请求体，单次只允许查 1 天），
  按「账户 + 日期」拉取并翻页。

本模块只负责与 B站接口通信与数据转换；定时同步 Provider 在
`app/core/data_sources.py` 的 `BilibiliProvider`，OAuth 路由在
`app/routers/bilibili.py`。
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

logger = logging.getLogger("ad_agent.bilibili_api")

DEFAULT_BASE_URL = "https://cm.bilibili.com"
AUTHORIZE_URL = "https://ad.bilibili.com/developer/developer-authorization"

TOKEN_PATH = "/takumi/api/open_api/oauth2/token"
SUBJECTS_PATH = "/takumi/api/open_api/oauth2/subjects"
ADVERTISERS_PATH = "/takumi/api/open_api/oauth2/advertisers"
USERINFO_PATH = "/takumi/api/open_api/oauth2/userinfo"
REPORT_PATH = "/takumi/api/open_api/report/v3/custom/query"

PAGE_SIZE = 100
_MAX_429_RETRIES = 3

# 访问令牌失效 → 尝试用 refresh_token 刷新后重试一次
TOKEN_INVALID_CODES = {227009, 227026}
# 刷新令牌失效/不存在 → 只能重新发起授权
REFRESH_INVALID_CODES = {227027, 227024}
# 常见错误码提示（文档：错误码 / OAuth2.0 错误码）
ERROR_HINTS: dict[int, str] = {
    227001: "客户端不存在，请核对 client_id",
    227002: "参数不合法，请确认授权码与 client_id 属于同一应用",
    227009: "访问令牌已过期，请刷新访问令牌或重新授权",
    227014: "重定向 URI 不匹配，请逐字符核对回调地址",
    227016: "授权码不存在或已过期（10 分钟内有效且仅可使用一次），请重新发起授权",
    227017: "grant_type 不能为空",
    227019: "API 不在令牌授权范围内，请重新授权并选择所需权限范围",
    227020: "API 不在客户端的权限范围内，请检查应用权限配置",
    227021: "主体无权访问该账户，请确认授权用户拥有该账户权限",
    227023: "客户端密钥不匹配，请核对 client_secret",
    227024: "刷新令牌不能为空",
    227026: "访问令牌不存在或已过期，请重新授权或刷新令牌",
    227027: "刷新令牌不存在或已过期（30 天未刷新会过期），请重新发起授权",
    227061: "开发者账户请求频率超限，请降低调用频率后重试",
    227062: "系统请求频率超限，请稍后重试",
    234004: "缺少必填参数，请同时传入或同时省略 subject_type 与 subject_id",
    234005: "请求参数不合法，请核对参数约束与授权范围",
}


class BilibiliApiError(RuntimeError):
    """B站 MAPI 调用失败（网络/鉴权/业务错误）。"""

    def __init__(self, message: str, *, code: int | None = None):
        super().__init__(message)
        self.code = code


def _as_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return min(float(value), 10.0)
    except (TypeError, ValueError):
        return None


def _error_message(code: Any, message: str) -> str:
    numeric = _as_int(code)
    hint = ERROR_HINTS.get(numeric or -1)
    raw = (message or "").strip()
    if hint and raw and raw != hint:
        return f"{hint}（{raw}，错误码 {numeric}）"
    if hint:
        return f"{hint}（错误码 {numeric}）" if numeric is not None else hint
    if numeric is not None and raw:
        return f"{raw}（错误码 {numeric}）"
    return raw or f"哔哩哔哩接口返回错误（错误码 {code}）"


def build_authorize_url(
    client_id: str,
    redirect_uri: str = "",
    state: str = "",
    scope: str = "",
) -> str:
    """拼接授权链接：{AUTHORIZE_URL}?client_id=...&redirect_uri=...&state=...&scope=..."""
    clean_client = str(client_id or "").strip()
    if not clean_client:
        raise BilibiliApiError("缺少 client_id，请先在数据源页面填写并保存 B站 MAPI 应用 ID")
    params: list[tuple[str, str]] = [("client_id", clean_client)]
    if str(redirect_uri or "").strip():
        params.append(("redirect_uri", str(redirect_uri).strip()))
    if str(state or "").strip():
        params.append(("state", str(state).strip()))
    if str(scope or "").strip():
        params.append(("scope", str(scope).strip()))
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def parse_account_ids(raw: Any) -> list[str]:
    """解析逗号/空格/换行分隔的广告账户 ID 列表（去重，校验正整数）。"""
    text = str(raw or "").replace("，", ",")
    tokens = [token.strip() for token in re.split(r"[,\s]+", text) if token.strip()]
    ids: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if not token.isdigit() or int(token) <= 0:
            raise BilibiliApiError(f"广告账户 ID 不合法：{token}（需为逗号分隔的正整数）")
        if token not in seen:
            seen.add(token)
            ids.append(token)
    return ids


def extract_authorization_code(raw: str) -> str:
    """支持直接粘贴授权码，或粘贴完整回调地址（自动解析 code 参数）。"""
    value = str(raw or "").strip()
    if not value:
        raise BilibiliApiError("授权码不能为空")
    if "code=" in value or value.startswith(("http://", "https://")):
        query = urlparse(value).query or value.split("?", 1)[-1]
        code = (parse_qs(query).get("code") or [""])[0].strip()
        if code:
            return code
    return value


def _token_data(body: dict[str, Any]) -> dict[str, Any]:
    data = body.get("data")
    if not isinstance(data, dict):
        raise BilibiliApiError("哔哩哔哩令牌接口返回缺少 data")
    if not str(data.get("access_token") or "").strip():
        raise BilibiliApiError("哔哩哔哩令牌接口返回缺少 access_token")
    return data


def token_expiry_fields(
    data: dict[str, Any], *, now: datetime | None = None
) -> dict[str, str]:
    """把令牌响应转成可持久化的 settings 字段（含过期时间）。"""
    current = now or datetime.now(timezone.utc)
    expires_in = _as_int(data.get("expires_in")) or 86400
    fields: dict[str, str] = {
        "bilibili_access_token": str(data.get("access_token") or "").strip(),
        "bilibili_token_expires_at": (
            current + timedelta(seconds=expires_in)
        ).isoformat(timespec="seconds"),
        "bilibili_refresh_expires_at": (
            current + timedelta(days=30)
        ).isoformat(timespec="seconds"),
    }
    refresh = str(data.get("refresh_token") or "").strip()
    if refresh:
        fields["bilibili_refresh_token"] = refresh
    return fields


def _post_token(
    base_url: str,
    form: dict[str, str],
    *,
    timeout: int = 30,
    action: str,
) -> dict[str, Any]:
    url = f"{base_url.rstrip('/')}{TOKEN_PATH}"
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                url,
                data=form,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
    except httpx.HTTPError as exc:
        raise BilibiliApiError(f"无法连接哔哩哔哩接口：{exc}") from exc
    if response.status_code == 429:
        raise BilibiliApiError("哔哩哔哩接口持续限流（429），请稍后重试")
    if response.status_code >= 400:
        raise BilibiliApiError(f"{action}失败：哔哩哔哩接口 HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError as exc:
        raise BilibiliApiError(f"{action}失败：哔哩哔哩接口响应不是 JSON") from exc
    code = _as_int(body.get("code"))
    if code != 0:
        raise BilibiliApiError(
            f"{action}失败：{_error_message(body.get('code'), str(body.get('message') or ''))}",
            code=code,
        )
    return body


def exchange_code(
    *,
    base_url: str,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    timeout: int = 30,
) -> dict[str, Any]:
    """授权码换取 Token（code 10 分钟内有效、仅可使用一次）。"""
    clean_client_id = str(client_id or "").strip()
    clean_secret = str(client_secret or "").strip()
    clean_redirect = str(redirect_uri or "").strip()
    clean_code = extract_authorization_code(code)
    if not clean_client_id:
        raise BilibiliApiError("未配置 B站 MAPI Client ID，请先在数据源页面填写")
    if not clean_secret:
        raise BilibiliApiError("未配置 B站 MAPI Client Secret，请先在数据源页面填写")
    if not clean_redirect:
        raise BilibiliApiError("未配置 OAuth 回调地址 redirect_uri，请先在数据源页面填写")
    body = _post_token(
        base_url,
        {
            "grant_type": "authorization_code",
            "client_id": clean_client_id,
            "client_secret": clean_secret,
            "code": clean_code,
            "redirect_uri": clean_redirect,
        },
        timeout=timeout,
        action="换取访问令牌",
    )
    return _token_data(body)


def refresh_access_token(
    *,
    base_url: str,
    refresh_token: str,
    timeout: int = 30,
) -> dict[str, Any]:
    """用 refresh_token 换新的 access_token；刷新成功后 refresh_token 有效期续 30 天。"""
    clean_refresh = str(refresh_token or "").strip()
    if not clean_refresh:
        raise BilibiliApiError("未配置刷新令牌 refresh_token，请重新发起授权")
    body = _post_token(
        base_url,
        {"grant_type": "refresh_token", "refresh_token": clean_refresh},
        timeout=timeout,
        action="刷新访问令牌",
    )
    data = _token_data(body)
    if not str(data.get("refresh_token") or "").strip():
        data["refresh_token"] = clean_refresh
    return data


class BilibiliClient:
    """带 Bearer 鉴权、429 重试与令牌自动刷新的 MAPI 客户端。"""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        access_token: str = "",
        refresh_token: str = "",
        timeout: int = 30,
        subject_type: str | int | None = None,
        subject_id: str | int | None = None,
        on_token_refresh: Callable[[dict[str, str]], None] | None = None,
    ):
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.access_token = str(access_token or "").strip()
        self.refresh_token = str(refresh_token or "").strip()
        self.timeout = int(timeout or 30)
        self.subject_type = str(subject_type or "").strip()
        self.subject_id = str(subject_id or "").strip()
        self.on_token_refresh = on_token_refresh

    # ---------- 基础请求 ----------
    def _headers(self, *, auth: bool, json_body: bool = False) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if json_body:
            headers["Content-Type"] = "application/json"
        if auth:
            if not self.access_token:
                self._refresh()
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def _refresh(self) -> None:
        if not self.refresh_token:
            raise BilibiliApiError(
                "访问令牌无效或已过期，且未配置刷新令牌，请重新生成授权链接完成授权"
            )
        try:
            data = refresh_access_token(
                base_url=self.base_url,
                refresh_token=self.refresh_token,
                timeout=self.timeout,
            )
        except BilibiliApiError as exc:
            raise BilibiliApiError(
                f"刷新访问令牌失败：{exc}；请重新生成授权链接完成授权"
            ) from exc
        self.access_token = str(data.get("access_token") or "").strip()
        self.refresh_token = str(data.get("refresh_token") or self.refresh_token).strip()
        fields = token_expiry_fields(data)
        if self.on_token_refresh is not None:
            try:
                self.on_token_refresh(fields)
            except Exception as exc:  # noqa: BLE001 - 持久化失败不应中断本次请求
                logger.warning("persist bilibili token failed: %s", exc)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth: bool = True,
        allow_refresh: bool = True,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        for attempt in range(_MAX_429_RETRIES + 1):
            headers = self._headers(auth=auth, json_body=json_body is not None)
            try:
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.request(
                        method,
                        url,
                        params=params,
                        json=json_body,
                        headers=headers,
                    )
            except httpx.HTTPError as exc:
                raise BilibiliApiError(f"无法连接哔哩哔哩接口：{exc}") from exc
            if response.status_code == 429 and attempt < _MAX_429_RETRIES:
                wait = _retry_after_seconds(response)
                time.sleep(wait if wait is not None else 2.0 * (attempt + 1))
                continue
            if response.status_code == 429:
                raise BilibiliApiError("哔哩哔哩接口持续限流（429），已停止重试")
            if response.status_code >= 400:
                raise BilibiliApiError(
                    f"哔哩哔哩接口 HTTP {response.status_code}：{response.text[:160]}"
                )
            try:
                body = response.json()
            except ValueError as exc:
                raise BilibiliApiError("哔哩哔哩接口响应不是 JSON") from exc
            break
        else:  # pragma: no cover - 循环内必 return/raise
            raise BilibiliApiError("哔哩哔哩接口请求失败")

        code = _as_int(body.get("code"))
        success = body.get("status") == "success" or code in (0, 200)
        if success:
            return body
        message = str(
            body.get("message") or body.get("msg") or body.get("error_msg") or ""
        )
        if auth and code in TOKEN_INVALID_CODES:
            if allow_refresh and self.refresh_token:
                self._refresh()
                return self._request(
                    method,
                    path,
                    params=params,
                    json_body=json_body,
                    auth=auth,
                    allow_refresh=False,
                )
            if allow_refresh and not self.refresh_token and not self.access_token:
                # 没有 access_token 且没有 refresh_token 时由 _headers 抛出更明确的错误
                pass
            raise BilibiliApiError(_error_message(code, message), code=code)
        raise BilibiliApiError(_error_message(code, message), code=code)

    # ---------- 授权范围 ----------
    def list_subjects(self) -> list[dict[str, Any]]:
        body = self._request("GET", SUBJECTS_PATH)
        data = body.get("data")
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def list_advertisers(
        self,
        *,
        subject_type: int | str | None = None,
        subject_id: int | str | None = None,
        page: int = 1,
        size: int = PAGE_SIZE,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"page": max(1, int(page)), "size": max(1, min(int(size), 100))}
        if subject_type not in (None, "") and subject_id not in (None, ""):
            params["subject_type"] = int(subject_type)
            params["subject_id"] = int(subject_id)
        body = self._request("GET", ADVERTISERS_PATH, params=params)
        data = body.get("data")
        return data if isinstance(data, dict) else {"records": [], "total": 0}

    def list_all_advertisers(
        self, subjects: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        """按授权主体逐个拉取授权账户列表（分页）并去重。"""
        pairs: list[tuple[Any, Any]] = []
        if self.subject_type and self.subject_id:
            pairs.append((self.subject_type, self.subject_id))
        else:
            subject_rows = subjects if subjects is not None else self.list_subjects()
            for item in subject_rows:
                st = _as_int(item.get("subject_type"))
                sid = item.get("subject_id")
                if st in (1, 3) and sid not in (None, ""):
                    pairs.append((st, sid))
        if not pairs:
            # 文档：两个主体参数均省略时按 Token 授权范围查询
            pairs = [(None, None)]

        accounts: list[dict[str, Any]] = []
        seen: set[str] = set()
        for st, sid in pairs:
            page = 1
            while page <= 100:
                data = self.list_advertisers(
                    subject_type=st, subject_id=sid, page=page, size=PAGE_SIZE
                )
                records = data.get("records") or []
                for record in records:
                    if not isinstance(record, dict):
                        continue
                    account_id = record.get("account_id")
                    if account_id in (None, ""):
                        continue
                    key = str(account_id)
                    if key in seen:
                        continue
                    seen.add(key)
                    merged = dict(record)
                    merged["subject_type"] = st
                    merged["subject_id"] = sid
                    accounts.append(merged)
                total = _as_int(data.get("total")) or 0
                if len(records) < PAGE_SIZE or page * PAGE_SIZE >= total:
                    break
                page += 1
        return accounts

    # ---------- 投放报表 ----------
    def query_report_page(
        self,
        *,
        account_id: int | str,
        day: date | str,
        page: int = 1,
        size: int = PAGE_SIZE,
    ) -> dict[str, Any]:
        day_text = day.isoformat() if isinstance(day, date) else str(day)[:10]
        payload = {
            "account_id": int(account_id),
            "start_time": day_text,
            "end_time": day_text,
            "dimensions": ["account_id", "date"],
            "metrics": [
                "show_count",
                "click_count",
                "charged_cost",
                "charged_cost_milli",
                "clue_valid_count",
                "form_submit_count",
            ],
            "filters": [],
            "order_by": [{"field": "charged_cost", "type": "2"}],
            "page": max(1, int(page)),
            "size": max(1, min(int(size), 100)),
        }
        body = self._request("POST", REPORT_PATH, json_body=payload)
        result = body.get("result")
        return result if isinstance(result, dict) else {}

    def fetch_report_day(
        self,
        *,
        account_id: int | str,
        day: date,
        account_name: str = "",
    ) -> list[dict[str, Any]]:
        """拉取一个账户某一天的全部报表行（自动翻页）。"""
        rows: list[dict[str, Any]] = []
        page = 1
        while page <= 1000:
            result = self.query_report_page(
                account_id=account_id, day=day, page=page, size=PAGE_SIZE
            )
            items = result.get("data") or []
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if isinstance(item, dict):
                    rows.append(
                        convert_report_item(
                            item,
                            account_id=account_id,
                            day=day,
                            account_name=account_name,
                        )
                    )
            total = _as_int(result.get("total_count")) or 0
            if len(items) < PAGE_SIZE or page * PAGE_SIZE >= total:
                break
            page += 1
        return rows


def _parse_number(value: Any, *, cast: type[int] | type[float]) -> int | float:
    if value in (None, "", "-"):
        return cast(0)
    try:
        if cast is int:
            return int(float(str(value)))
        return float(str(value))
    except (TypeError, ValueError):
        return cast(0)


def convert_report_item(
    item: dict[str, Any],
    *,
    account_id: int | str,
    day: date,
    account_name: str = "",
) -> dict[str, Any]:
    """把自定义报表一行转为项目语义列（对齐 imp_ / ad_stat 口径）。"""
    dimensions = item.get("dimensions") if isinstance(item.get("dimensions"), dict) else {}
    metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
    raw_account = dimensions.get("account_id", account_id)
    clean_account = str(raw_account if raw_account not in (None, "") else account_id)
    display_name = (account_name or "").strip() or f"账户{clean_account}"
    stat_date = str(dimensions.get("date") or day.isoformat())[:10]
    # 官方建议精确汇总用毫分字段（1 元 = 100,000 毫分），避免元值 4 位舍入误差；
    # 未返回毫分时回退到 charged_cost 元值。
    milli_raw = metrics.get("charged_cost_milli")
    if milli_raw not in (None, "", "-"):
        cost = _parse_number(milli_raw, cast=float) / 100000.0
    else:
        cost = _parse_number(metrics.get("charged_cost"), cast=float)
    return {
        "stat_date": stat_date,
        "platform": "哔哩哔哩",
        "account_id": clean_account,
        "account_name": display_name,
        # 账户粒度报表没有计划名：用账户作为 ad_plan 维度（plan_id=account_id），
        # fact_sync 才能把每一分钱并入 ad_stat 且可按账户/计划维度下钻
        "plan_id": clean_account,
        "plan_name": display_name,
        "impression": _parse_number(metrics.get("show_count"), cast=int),
        "click": _parse_number(metrics.get("click_count"), cast=int),
        "cost": cost,
        "leads": _parse_number(metrics.get("clue_valid_count"), cast=int),
        "conversion": _parse_number(metrics.get("form_submit_count"), cast=int),
    }
