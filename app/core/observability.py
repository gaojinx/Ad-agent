from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


def langfuse_configured() -> bool:
    settings = get_settings()
    return bool(
        settings.langfuse_enabled
        and settings.langfuse_public_key
        and settings.langfuse_secret_key
    )


def send_langfuse_trace(record: dict[str, Any]) -> bool:
    """可选上报 Langfuse；未启用或失败时静默降级，JSONL 仍是主链路。"""
    settings = get_settings()
    if not settings.langfuse_enabled:
        return False
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        logger.warning("Langfuse 已启用但缺少 public/secret key，跳过上报")
        return False

    trace_id = str(record.get("request_id") or uuid.uuid4().hex)
    body: dict[str, Any] = {
        "id": trace_id,
        "name": "ad-agent-chat",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "input": {"question": record.get("question", "")},
        "output": {
            "report": record.get("report", ""),
            "row_count": record.get("row_count", 0),
        },
        "metadata": {
            "intent": record.get("intent", ""),
            "sql": record.get("sql", ""),
            "sql_valid": record.get("sql_valid", False),
            "retry_count": record.get("retry_count", 0),
            "anomaly_count": record.get("anomaly_count", 0),
            "latency_ms": record.get("latency_ms", 0),
            "model": record.get("model", ""),
            "trace": record.get("trace", []),
        },
    }
    if record.get("session_id"):
        body["userId"] = record["session_id"]

    payload = {
        "batch": [
            {
                "id": uuid.uuid4().hex,
                "type": "trace-create",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "body": body,
            }
        ]
    }

    url = f"{settings.langfuse_host.rstrip('/')}/api/public/ingestion"
    try:
        response = httpx.post(
            url,
            json=payload,
            auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
            timeout=5,
        )
        if response.status_code >= 400:
            logger.warning("Langfuse 上报失败：HTTP %s", response.status_code)
            return False
        return True
    except Exception as exc:  # 可观测性失败不能影响主流程
        logger.warning("Langfuse 上报异常：%s", exc)
        return False
