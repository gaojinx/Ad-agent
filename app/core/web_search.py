"""联网检索：为通用问答补充实时外部信息。

设计原则：
- 失败不抛异常，返回 ok=False + error，由调用方降级为“未能获取实时信息”，绝不编造数据或链接。
- 主源为博查搜索 API（国内服务，中文检索质量好，需在设置里填 API Key）。
- 未配置 Key 时直接返回明确原因，不做任何猜测性检索。
- 结果统一成 {title, url, snippet, date}，便于拼进提示词。
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings

BOCHA_ENDPOINT = "https://api.bochaai.com/v1/web-search"
ARK_CHAT_ENDPOINT = "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
_TIMEOUT = 12

_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class WebSearchResult:
    ok: bool
    provider: str = ""
    results: list[dict[str, str]] = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "results": self.results,
            "error": self.error,
        }


def _clean(text: str, limit: int = 400) -> str:
    value = html.unescape(str(text or ""))
    value = _TAG_RE.sub("", value)
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _search_bocha(query: str, api_key: str, count: int, freshness: str) -> WebSearchResult:
    try:
        response = httpx.post(
            BOCHA_ENDPOINT,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "query": query[:200],
                "freshness": freshness or "oneMonth",
                "summary": True,
                "count": max(1, min(count, 20)),
            },
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        detail = "密钥无效或额度不足" if code in (401, 403) else f"HTTP {code}"
        return WebSearchResult(ok=False, provider="bocha", error=f"检索失败：{detail}")
    except (httpx.HTTPError, ValueError) as exc:
        return WebSearchResult(
            ok=False, provider="bocha", error=f"检索失败：{type(exc).__name__}"
        )

    pages = (((payload or {}).get("data") or {}).get("webPages") or {}).get("value") or []
    items: list[dict[str, str]] = []
    for page in pages[:count]:
        title = _clean(page.get("name") or page.get("title") or "", 120)
        url = str(page.get("url") or "").strip()
        snippet = _clean(page.get("summary") or page.get("snippet") or "")
        if not (title or snippet):
            continue
        items.append(
            {
                "title": title or url,
                "url": url,
                "snippet": snippet,
                "date": str(page.get("datePublished") or "")[:10],
            }
        )
    if not items:
        return WebSearchResult(ok=False, provider="bocha", error="检索未返回可用结果")
    return WebSearchResult(ok=True, provider="bocha", results=items)


def _key_for(provider: str, settings: Any) -> str:
    """按搜索源取密钥；博查兼容早期的单 Key 字段。"""
    keys = getattr(settings, "web_search_keys", None) or {}
    key = str((keys or {}).get(provider) or "").strip()
    if not key and provider == "bocha":
        key = str(getattr(settings, "web_search_api_key", "") or "").strip()
    return key


def _search_doubao(
    query: str, api_key: str, count: int, model: str
) -> WebSearchResult:
    """火山方舟（豆包）联网搜索：由方舟模型执行搜索并给出带引用的回答。

    方舟的联网能力挂在对话接口上（web_search_options），返回的 citations
    在 message.annotations.url_citation 里，据此还原来源列表。
    """
    try:
        response = httpx.post(
            ARK_CHAT_ENDPOINT,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": query[:200]}],
                "web_search_options": {},
                "max_tokens": 900,
            },
            timeout=_TIMEOUT * 2,
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (401, 403):
            detail = "密钥无效或无权限"
        elif code == 404:
            detail = "模型 ID 不存在或无权限"
        else:
            detail = f"HTTP {code}"
        return WebSearchResult(ok=False, provider="doubao", error=f"检索失败：{detail}")
    except (httpx.HTTPError, ValueError) as exc:
        return WebSearchResult(
            ok=False, provider="doubao", error=f"检索失败：{type(exc).__name__}"
        )

    choices = (payload or {}).get("choices") or []
    message = (choices[0] if choices else {}).get("message") or {}
    answer = _clean(message.get("content") or "", 900)
    citations = message.get("annotations") or []
    items: list[dict[str, str]] = []
    for cite in citations[:count]:
        info = (cite or {}).get("url_citation") or {}
        url = str(info.get("url") or "").strip()
        title = _clean(info.get("title") or "", 120)
        if not url:
            continue
        items.append(
            {
                "title": title or url,
                "url": url,
                "snippet": answer[:300],
                "date": "",
            }
        )
    if not items and answer:
        # 有回答但没引用：仍把回答作为来源，注明无具体链接
        items.append(
            {"title": "豆包联网搜索结果", "url": "", "snippet": answer[:400], "date": ""}
        )
    if not items:
        return WebSearchResult(ok=False, provider="doubao", error="检索未返回可用结果")
    # 首个结果带上完整回答，避免只注入截断片段
    items[0]["snippet"] = answer or items[0]["snippet"]
    return WebSearchResult(ok=True, provider="doubao", results=items)


def search(query: str) -> WebSearchResult:
    """按配置检索外部资料；开关关闭或未配密钥时不发起请求。"""
    settings = get_settings()
    text = str(query or "").strip()
    if not text:
        return WebSearchResult(ok=False, error="检索词为空")
    if not bool(getattr(settings, "web_search_enabled", True)):
        return WebSearchResult(ok=False, error="联网检索已关闭")

    provider = str(getattr(settings, "web_search_provider", "bocha") or "bocha").lower()
    api_key = _key_for(provider, settings)
    count = int(getattr(settings, "web_search_max_results", 8) or 8)

    if provider == "doubao":
        if not api_key:
            return WebSearchResult(ok=False, provider="doubao", error="未配置火山方舟 API Key")
        model = str(
            getattr(settings, "web_search_doubao_model", "") or ""
        ).strip() or "doubao-seed-2-1-pro-260915"
        return _search_doubao(text, api_key, count, model)

    if not api_key:
        return WebSearchResult(ok=False, provider="bocha", error="未配置博查 API Key")
    freshness = str(getattr(settings, "web_search_recency", "oneMonth") or "oneMonth")
    return _search_bocha(text, api_key, count, freshness)


def build_context(query: str, result: WebSearchResult, max_chars: int = 2600) -> str:
    """把检索结果整理成提示词片段，附来源链接便于模型引用。"""
    if not result.ok or not result.results:
        return ""
    lines = [f"【联网检索结果】（检索词：{query[:80]}）"]
    for index, item in enumerate(result.results, start=1):
        date = f" · {item['date']}" if item.get("date") else ""
        lines.append(f"{index}. {item['title']}{date}\n   {item['snippet']}\n   {item['url']}")
    return "\n".join(lines)[:max_chars]
