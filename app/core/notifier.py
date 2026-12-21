"""通知外发：把站内通知推到第三方 webhook。

支持按 URL 自动识别平台：
- 企业微信群机器人（qyapi.weixin.qq.com）→ markdown 消息
- 飞书群机器人（open.feishu.cn/open-apis/bot、larksuite）→ text 消息
- 钉钉群机器人（oapi.dingtalk.com）→ markdown 消息
- 其余按通用 JSON 发送（自建接收端、n8n、Server酱 等中转）

约束：外发是增强能力，始终在后台线程执行且吞掉异常，不允许影响站内通知落库，
也不允许拖慢写入通知的请求。地址取 `settings.notify_webhook_url`，总开关取
`settings.notify_webhook_enabled`（设置页可改）；关闭开关时站内通知照常落库、仅不自动外发。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from app.config import get_settings

logger = logging.getLogger("ad_agent.notifier")

TIMEOUT_SEC = 8
# query 里属于密钥的参数名（回显时掩码）
_SECRET_PARAMS = {"key", "access_token", "token", "sign", "secret", "webhook"}

_KIND_LABEL = {
    "anomaly": "指标异常",
    "error": "执行失败",
    "skill": "技能学习",
    "digest": "投放简报",
    "test": "测试推送",
}

# 同一进程内已推送过的通知 id，避免 ON DUPLICATE KEY 重写导致重复外发
_sent: set[str] = set()
_sent_lock = threading.Lock()
_SENT_MAX = 500


def platform_of(url: str) -> str:
    """按 webhook 地址判断平台，决定 payload 结构。"""
    lowered = (url or "").lower()
    if "qyapi.weixin.qq.com" in lowered:
        return "wecom"
    if "feishu" in lowered or "larksuite" in lowered or "/open-apis/bot" in lowered:
        return "feishu"
    if "oapi.dingtalk.com" in lowered:
        return "dingtalk"
    return "generic"


def mask_webhook(url: str) -> str:
    """回显用的脱敏地址：query 密钥与 /hook/ 路径段只留后 4 位。"""
    text = (url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    path = parts.path
    if "/hook/" in path:
        head, _, tail = path.rpartition("/")
        path = f"{head}/****{tail[-4:]}" if len(tail) > 4 else f"{head}/****"
    query: list[tuple[str, str]] = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key.lower() in _SECRET_PARAMS and value:
            value = f"****{value[-4:]}" if len(value) > 4 else "****"
        query.append((key, value))
    # 回显串不参与请求，手工拼接以免掩码里的 * 被 urlencode 成 %2A
    raw_query = "&".join(f"{key}={value}" for key, value in query)
    return urlunsplit((parts.scheme, parts.netloc, path, raw_query, ""))


def format_notice(kind: str, title: str, detail: str = "") -> str:
    """把一条通知格式化成一条消息；企业微信上限 4096 字节，调用方按需截断。"""
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    label = _KIND_LABEL.get(kind, "通知")
    lines = [f"【Ad Agent · {label}】{title or '未命名通知'}", f"时间：{stamp}"]
    if detail:
        lines.append(str(detail)[:800])
    return "\n".join(lines)


def build_payload(
    url: str,
    text: str,
    *,
    event: str = "notice",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按平台生成 payload；generic 分支把 extra 原样并入，方便自建端解析。"""
    platform = platform_of(url)
    if platform == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": text[:4096]}}
    if platform == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if platform == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {"title": "Ad Agent 通知", "text": text[:4096]},
        }
    return {"event": event, "text": text, **(extra or {})}


def _validate_target(url: str) -> None:
    """外发前校验目标地址，阻断指向内网/回环/云元数据的 SSRF。"""
    from app.core.security import validate_webhook_url

    validate_webhook_url(url)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止跟随 3xx 重定向：公网地址 302 到内网/云元数据即可绕过前置 SSRF 校验。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


# 带禁用重定向的 opener；webhook 正常不会返回 3xx，3xx 一律按失败处理
_OPENER = urllib.request.build_opener(_NoRedirect)


def send(url: str, payload: dict[str, Any], timeout: int = TIMEOUT_SEC) -> tuple[bool, str]:
    """同步 POST 一次；返回 (是否成功, 失败原因)。"""
    try:
        _validate_target(url)
    except ValueError as exc:
        return False, str(exc)[:200]
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:  # noqa: S310
            if response.status >= 400:
                return False, f"HTTP {response.status}"
            # 企业微信/飞书失败时仍返回 200，错误码在响应体里
            try:
                body = json.loads(response.read(2000).decode("utf-8", "ignore") or "{}")
            except (json.JSONDecodeError, ValueError, AttributeError):
                return True, "ok"
            if isinstance(body, dict):
                code = body.get("errcode", body.get("code", 0))
                if code not in (0, "0", None):
                    return False, f"errcode={code} {body.get('errmsg', '')}"[:200]
            return True, "ok"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, str(exc)[:200]


def _claim(key: str) -> bool:
    """抢占一个通知 id：返回 True 表示本次该推，False 表示已推过。

    配置 Redis 后改用 SET NX EX 跨进程去重（Web 与调度进程不会重复外发）；
    否则退回进程内集合。
    """
    if not key:
        return True
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            return bool(client.set(f"ad:notice:{key}", "1", nx=True, ex=7 * 24 * 3600))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis 通知去重失败，回退进程内：%s", exc)
    with _sent_lock:
        if key in _sent:
            return False
        _sent.add(key)
        if len(_sent) > _SENT_MAX:
            _sent.clear()
            _sent.add(key)
        return True


def _send_quiet(url: str, payload: dict[str, Any]) -> None:
    ok, message = send(url, payload)
    if ok:
        logger.info("通知已外发：%s", platform_of(url))
    else:
        logger.warning("通知外发失败（%s）：%s", platform_of(url), message)


def push_notice(
    kind: str,
    title: str,
    detail: str = "",
    owner_id: str = "",
    notice_id: str = "",
) -> bool:
    """站内通知旁路外发；返回是否真正发起了推送（未配置、已关闭或已推过为 False）。"""
    settings = get_settings()
    if not bool(getattr(settings, "notify_webhook_enabled", True)):
        return False
    url = str(settings.notify_webhook_url or "").strip()
    if not url:
        return False
    if not _claim(f"{owner_id}:{notice_id}" if notice_id else ""):
        return False
    text = format_notice(kind, title, detail)
    payload = build_payload(
        url,
        text,
        event="notice",
        extra={
            "kind": kind,
            "title": title,
            "detail": str(detail)[:4000],
            "owner_id": owner_id,
        },
    )
    # 后台线程：webhook 慢或不可达时不拖住写通知的请求
    threading.Thread(
        target=_send_quiet,
        args=(url, payload),
        name="notifier-push",
        daemon=True,
    ).start()
    return True


def test_push(url: str | None = None) -> dict[str, Any]:
    """设置页「测试推送」：同步发一条测试消息，把失败原因直接回给用户。"""
    target = (url or get_settings().notify_webhook_url or "").strip()
    if not target:
        return {"ok": False, "platform": "", "message": "未配置 webhook 地址"}
    text = format_notice("test", "这是一条测试通知", "收到这条消息说明 webhook 配置可用。")
    ok, message = send(target, build_payload(target, text, event="notice_test"))
    return {"ok": ok, "platform": platform_of(target), "message": message}


def reset_sent() -> None:
    """测试辅助：清空已推送记录。"""
    with _sent_lock:
        _sent.clear()
