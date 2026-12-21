"""IM 双向机器人：接收飞书 / 钉钉 / 企业微信 / 通用回调消息并调用 Agent 回复。

配置在「设置 → 数据管理 → 通知推送 → IM 双向机器人」：
- 启用开关 im_bot_enabled；
- 校验令牌 im_bot_verify_token（飞书/钉钉回调里的 token，或通用请求头 X-Im-Token）；
- 群回复 Webhook im_bot_reply_webhook（可选，飞书/钉钉/企微群机器人地址，用于把回答发回群里）；
- 允许的外部用户 im_bot_allowed_users（逗号分隔，留空不限制）；
- 调用账号 im_bot_account_username（留空则用第一个启用中的超级管理员，消耗其额度/记录会话）。

公开入口：POST /im/webhook/{platform}，platform 支持 generic / feishu / dingtalk / wecom。
每次调用按「平台 + chat_id」复用会话上下文，并用内部账号身份执行走完整 Agent 链路（NL2SQL、积分、
记忆与追踪码）。网络/权限/积分错误转成中文提示直接回给机器人。
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import threading
import time
from typing import Any

from app.config import get_settings
from app.core import notifier

logger = logging.getLogger(__name__)

SUPPORTED_PLATFORMS = ("generic", "feishu", "dingtalk", "wecom")
_IM_SESSION_PREFIX = "im_"
_REPLY_MAX_CHARS = 3500
_QUESTION_MAX_CHARS = 2000
_MENTION_RE = re.compile(r"@_user_\d+\s*|@_all\s*")
_LEADING_MENTION_RE = re.compile(r"^@\S+\s+")
_DEDUPE_TTL_SEC = 600
_seen_lock = threading.Lock()
_seen_messages: dict[str, float] = {}


class ImBotError(ValueError):
    """IM 机器人业务错误：message 可直接作为中文提示返回给调用方。"""


def _setting(name: str, default: Any = "") -> Any:
    return getattr(get_settings(), name, default)


def _claim_message(platform: str, message_id: str) -> bool:
    """回调去重：IM 平台超时重试时同一 message_id 只处理一次，避免重复调用 Agent 扣积分。"""
    clean = (message_id or "").strip()
    if not clean:
        return True
    key = f"im:msg:{platform}:{clean[:120]}"
    from app.core import shared_state

    client = shared_state.get_redis()
    if client is not None:
        try:
            return bool(client.set(key, "1", nx=True, ex=_DEDUPE_TTL_SEC))
        except Exception as exc:  # noqa: BLE001 - Redis 异常回退内存去重
            logger.warning("IM 去重失败，回退进程内：%s", exc)
    now = time.time()
    with _seen_lock:
        expired = [k for k, ts in _seen_messages.items() if now - ts > _DEDUPE_TTL_SEC]
        for k in expired:
            _seen_messages.pop(k, None)
        if key in _seen_messages:
            return False
        _seen_messages[key] = now
        return True


def _clean_question(raw: str) -> str:
    text = _MENTION_RE.sub("", str(raw or ""))
    text = _LEADING_MENTION_RE.sub("", text.strip(), count=1)
    return text.strip()


def _verify_token(platform: str, payload: dict[str, Any], presented: str = "") -> None:
    expected = str(_setting("im_bot_verify_token", "") or "").strip()
    if not expected:
        # 公开回调必须 fail-closed：未配置校验令牌时任何人都能触发内部超管调用 Agent
        raise ImBotError("IM 机器人校验令牌未配置，请先在设置页填写后再启用回调")
    candidates = [
        presented,
        str(payload.get("token") or ""),
        str(payload.get("verify_token") or ""),
        str(payload.get("header", {}).get("token") if isinstance(payload.get("header"), dict) else ""),
    ]
    if not any(candidate and hmac.compare_digest(expected, candidate.strip()) for candidate in candidates):
        raise ImBotError("IM 机器人校验令牌不正确")


def _parse_feishu(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("type") == "url_verification" or "challenge" in payload:
        return {"challenge": str(payload.get("challenge") or ""), "verify_only": True}
    event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    content = message.get("content")
    question = ""
    if isinstance(content, str):
        try:
            decoded = json.loads(content)
            if isinstance(decoded, dict):
                question = str(decoded.get("text") or "").strip()
        except (ValueError, TypeError):
            question = content.strip()
    elif isinstance(content, dict):
        question = str(content.get("text") or "").strip()
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    sender_id = sender.get("sender_id") if isinstance(sender.get("sender_id"), dict) else {}
    return {
        "question": question,
        "chat_id": str(message.get("chat_id") or event.get("chat_id") or ""),
        "external_user": str(sender_id.get("open_id") or sender_id.get("user_id") or ""),
        "reply_url": str(_setting("im_bot_reply_webhook", "") or ""),
        "message_id": str(message.get("message_id") or ""),
    }


def _parse_dingtalk(payload: dict[str, Any]) -> dict[str, Any]:
    text = payload.get("text") if isinstance(payload.get("text"), dict) else {}
    question = str(text.get("content") or payload.get("content") or "").strip()
    return {
        "question": question,
        "chat_id": str(payload.get("conversationId") or payload.get("conversation_id") or ""),
        "external_user": str(
            payload.get("senderStaffId") or payload.get("senderId") or payload.get("from_user") or ""
        ),
        "reply_url": str(
            payload.get("sessionWebhook")
            or payload.get("session_webhook")
            or _setting("im_bot_reply_webhook", "")
            or ""
        ),
        "message_id": str(payload.get("msgId") or payload.get("msg_id") or ""),
    }


def _parse_wecom(payload: dict[str, Any]) -> dict[str, Any]:
    text = payload.get("text") if isinstance(payload.get("text"), dict) else {}
    sender = payload.get("from") if isinstance(payload.get("from"), dict) else {}
    return {
        "question": str(text.get("content") or payload.get("content") or "").strip(),
        "chat_id": str(payload.get("chat_id") or payload.get("conversation_id") or ""),
        "external_user": str(
            sender.get("userid") or payload.get("from_user") or payload.get("userid") or ""
        ),
        "reply_url": str(payload.get("reply_url") or _setting("im_bot_reply_webhook", "") or ""),
        "message_id": str(payload.get("msg_id") or ""),
    }


def _parse_generic(payload: dict[str, Any]) -> dict[str, Any]:
    question = payload.get("question") or payload.get("text") or payload.get("message") or ""
    if isinstance(question, dict):
        question = question.get("content") or question.get("text") or ""
    return {
        "question": str(question).strip(),
        "chat_id": str(payload.get("chat_id") or payload.get("session_id") or ""),
        "external_user": str(payload.get("user_id") or payload.get("from_user") or ""),
        "reply_url": str(payload.get("reply_url") or ""),
        "message_id": str(payload.get("message_id") or ""),
    }


def parse_incoming(platform: str, payload: dict[str, Any]) -> dict[str, Any]:
    if platform not in SUPPORTED_PLATFORMS:
        raise ImBotError("暂不支持该 IM 平台，可选 generic / feishu / dingtalk / wecom")
    if platform == "feishu":
        return _parse_feishu(payload)
    if platform == "dingtalk":
        return _parse_dingtalk(payload)
    if platform == "wecom":
        return _parse_wecom(payload)
    return _parse_generic(payload)


def _reply_to_url(url: str, text: str) -> None:
    """向群机器人 webhook / 钉钉 sessionWebhook 回发纯文本。"""
    target = str(url or "").strip()
    if not target:
        return
    if "dingtalk.com" in target or "oapi.dingtalk.com" in target:
        ok, message = notifier.send(target, {"msgtype": "text", "text": {"content": text}})
    else:
        payload = notifier.build_payload(target, text, event="notice", extra={"kind": "im_reply"})
        ok, message = notifier.send(target, payload)
    if not ok:
        logger.warning("IM 回复发送失败（%s）：%s", notifier.platform_of(target), message)


def _resolve_agent_user() -> str:
    """内部调用账号：优先配置的账号用户名，其次第一个启用中的超级管理员。"""
    if not get_settings().auth_enabled:
        return ""
    try:
        from app.core import auth

        users = auth.list_users()
    except Exception:  # pragma: no cover - 账号表不可用时按单机模式执行
        users = []
    preferred = str(_setting("im_bot_account_username", "") or "").strip()
    if preferred:
        match = next((item for item in users if item.username == preferred), None)
        if match is not None and match.status == "active":
            return match.id
    for item in users:
        if item.role == auth.ROLE_SUPER_ADMIN and item.status == "active":
            return item.id
    return ""


def _resolve_session_and_user(platform: str, parsed: dict[str, Any]) -> tuple[str, str]:
    external_user = str(parsed.get("external_user") or "").strip()
    chat_id = str(parsed.get("chat_id") or external_user or "default")[:80]
    session_id = f"{_IM_SESSION_PREFIX}{platform}_{chat_id}"
    user_id = _resolve_agent_user()
    if get_settings().auth_enabled and not user_id:
        raise ImBotError("未找到可用的内部调用账号（需要一个启用中的超级管理员）")
    return session_id, user_id


def _generate_reply(platform: str, question: str, session_id: str, user_id: str) -> dict[str, Any]:
    from app.core import graph

    try:
        result = graph.run_agent(
            question,
            session_id=session_id,
            user_id=user_id,
            source=f"im:{platform}",
            timeout_sec=min(int(getattr(get_settings(), "reply_timeout_sec", 1800) or 1800), 180),
        )
    except Exception as exc:  # noqa: BLE001 - 把错误转成中文回复，避免 IM 回调 500 重试
        text = str(exc)
        if "积分" in text or "credit" in text.lower():
            reply = "内部调用账号积分不足或额度已用尽，请联系管理员在「用户管理」分配积分。"
        elif "忙碌" in text or "busy" in text.lower():
            reply = "当前系统并发已满，请稍后再试一次。"
        else:
            reply = f"处理失败：{text[:300] or '未知错误'}"
        logger.warning("IM 机器人处理失败 platform=%s session=%s: %s", platform, session_id, exc)
        return {"ok": False, "reply": reply, "request_id": ""}

    reply = str(
        result.get("report") or result.get("answer") or result.get("summary") or "（没有生成回答）"
    ).strip()
    if len(reply) > _REPLY_MAX_CHARS:
        reply = reply[: _REPLY_MAX_CHARS - 20] + "\n…（内容较长，已截断）"
    trace_id = str(result.get("request_id") or "")
    return {"ok": True, "reply": reply, "request_id": trace_id}


def _background_answer(
    platform: str,
    question: str,
    parsed: dict[str, Any],
    session_id: str,
    user_id: str,
) -> None:
    reply_url = str(parsed.get("reply_url") or "").strip()
    try:
        result = _generate_reply(platform, question, session_id, user_id)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "reply": f"处理失败：{str(exc)[:200]}", "request_id": ""}
    text = result["reply"]
    if result.get("request_id") and platform == "generic":
        text = f"{text}\n\n追踪码：{result['request_id']}"
    _reply_to_url(reply_url, text)


def handle_event(
    platform: str, payload: dict[str, Any], *, presented_token: str = ""
) -> dict[str, Any]:
    """处理一次 IM 回调：校验 → 去重 → 调 Agent → 发回群（或把回复放在响应体）。"""
    if not bool(_setting("im_bot_enabled", False)):
        raise ImBotError("IM 双向机器人未启用，请到「设置 → 数据管理 → 通知推送」开启")
    _verify_token(platform, payload, presented_token)
    parsed = parse_incoming(platform, payload)
    if parsed.get("verify_only"):
        return {"challenge": parsed.get("challenge") or ""}
    if not _claim_message(platform, str(parsed.get("message_id") or "")):
        return {"ok": True, "duplicate": True, "reply": ""}

    question = _clean_question(str(parsed.get("question") or ""))
    if not question:
        return {"ok": True, "reply": "未识别到文本问题，请直接发送投放数据问题（例如：昨天消耗最高的计划）"}
    if len(question) > _QUESTION_MAX_CHARS:
        reply = f"问题内容超过 {_QUESTION_MAX_CHARS} 字上限，请精简后重新发送。"
        _reply_to_url(str(parsed.get("reply_url") or ""), reply)
        return {"ok": False, "reply": reply}
    external_user = str(parsed.get("external_user") or "").strip()
    allowed_raw = str(_setting("im_bot_allowed_users", "") or "").strip()
    allowed = {item.strip() for item in allowed_raw.replace("，", ",").split(",") if item.strip()}
    if allowed and external_user not in allowed:
        reply = "当前账号未加入 IM 机器人白名单，请联系管理员在设置页配置。"
        return {"ok": False, "reply": reply}

    session_id, user_id = _resolve_session_and_user(platform, parsed)
    reply_url = str(parsed.get("reply_url") or "").strip()

    # 飞书/钉钉事件回调要求快速响应（否则会重试）：有回复地址时立即应答并后台分析
    if reply_url and platform in ("feishu", "dingtalk"):
        threading.Thread(
            target=_background_answer,
            args=(platform, question, parsed, session_id, user_id),
            name="im-answer",
            daemon=True,
        ).start()
        return {"ok": True, "accepted": True, "reply": "已收到，正在分析，结果将发送到群里。"}

    result = _generate_reply(platform, question, session_id, user_id)
    text = result["reply"]
    if result.get("request_id") and platform == "generic":
        text = f"{text}\n\n追踪码：{result['request_id']}"
    if reply_url:
        threading.Thread(
            target=_reply_to_url, args=(reply_url, text), name="im-reply", daemon=True
        ).start()
    return {"ok": result["ok"], "reply": text, "request_id": result.get("request_id") or ""}
