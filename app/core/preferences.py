"""用户偏好与提醒状态：按账号落库，换浏览器 / 清缓存不丢。

只保存非敏感的界面偏好与提醒去重状态（主题、回答模式、侧栏折叠、
看板筛选、新手引导、已提示过的自动技能、已推送失败提醒的任务）；
令牌、密码等凭据不进这里。数据库不可用时退化为进程内存，接口行为不变。
"""

from __future__ import annotations

import json
import logging
import threading
from typing import Any

from sqlalchemy import text

from app.core import db

logger = logging.getLogger("ad_agent.preferences")

_TABLE = "app_user_preference"
_ensured = False
_ensure_lock = threading.Lock()
_memory: dict[str, dict[str, Any]] = {}
_memory_lock = threading.Lock()

_THEMES = {"light", "dark", "system"}
_THINKING_MODES = {"fast", "deep", "auto"}
_SEND_KEYS = {"enter", "ctrl_enter"}
_DEFAULT_PAGES = {"chat", "dashboard", "tasks", "automation", "skills"}
_TABLE_PAGE_SIZES = {20, 50, 100}
_TABLE_DENSITIES = {"comfortable", "compact"}


def _rw_engine():
    return db.get_rw_engine()


def _ro_engine():
    return db.get_read_engine()


def clear() -> None:
    """测试隔离：清空进程内降级数据。"""
    with _memory_lock:
        _memory.clear()


def ensure_schema() -> bool:
    """懒建表；失败时本进程走内存降级。"""
    global _ensured
    if _ensured:
        return True
    with _ensure_lock:
        if _ensured:
            return True
        try:
            with _rw_engine().begin() as conn:
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                        "owner_id VARCHAR(64) PRIMARY KEY, "
                        "prefs_json MEDIUMTEXT NOT NULL, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP)"
                    )
                )
            _ensured = True
        except Exception as exc:
            logger.warning("用户偏好表初始化失败，降级为进程内存：%s", exc)
        return _ensured


def _clean_text_list(value: Any, *, max_items: int, max_len: int) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("列表格式不正确")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("列表项必须是文本")
        text_value = item.strip()
        if not text_value:
            continue
        if len(text_value) > max_len:
            raise ValueError(f"列表项长度不能超过 {max_len} 个字符")
        if text_value not in result:
            result.append(text_value)
    return result[:max_items]


def _clean_dashboard_view(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("看板视图格式不正确")
    result: dict[str, Any] = {}
    if "days" in value:
        days = value.get("days")
        if not isinstance(days, int) or isinstance(days, bool) or not (1 <= days <= 370):
            raise ValueError("看板时间范围不正确")
        result["days"] = days
    if "custom" in value:
        custom = value.get("custom")
        if not isinstance(custom, bool):
            raise ValueError("自定义区间开关格式不正确")
        result["custom"] = custom
    if "custom_range" in value:
        custom_range = value.get("custom_range")
        if custom_range is None:
            result["custom_range"] = None
        elif (
            isinstance(custom_range, list)
            and len(custom_range) == 2
            and all(isinstance(item, str) and item.strip() for item in custom_range)
        ):
            result["custom_range"] = [str(item).strip()[:32] for item in custom_range]
        else:
            raise ValueError("自定义日期区间格式不正确")
    if "metrics" in value:
        metrics = value.get("metrics")
        if not isinstance(metrics, list):
            raise ValueError("指标勾选格式不正确")
        result["metrics"] = _clean_text_list(metrics, max_items=30, max_len=64)
    return result


def validate_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """只接受白名单字段并做类型/范围校验；未知字段直接丢弃。"""
    if not isinstance(patch, dict):
        raise ValueError("偏好格式不正确")
    cleaned: dict[str, Any] = {}
    if "theme" in patch:
        theme = patch["theme"]
        if not isinstance(theme, str) or theme not in _THEMES:
            raise ValueError("主题只能是 light / dark / system")
        cleaned["theme"] = theme
    if "thinking_mode" in patch:
        mode = patch["thinking_mode"]
        if not isinstance(mode, str) or mode not in _THINKING_MODES:
            raise ValueError("回答模式只能是 fast / deep / auto")
        cleaned["thinking_mode"] = mode
    if "sider_collapsed" in patch:
        if not isinstance(patch["sider_collapsed"], bool):
            raise ValueError("侧栏折叠状态格式不正确")
        cleaned["sider_collapsed"] = patch["sider_collapsed"]
    if "onboarding_seen" in patch:
        if not isinstance(patch["onboarding_seen"], bool):
            raise ValueError("新手引导状态格式不正确")
        cleaned["onboarding_seen"] = patch["onboarding_seen"]
    if "dashboard_view" in patch:
        cleaned["dashboard_view"] = _clean_dashboard_view(patch["dashboard_view"])
    if "known_auto_skills" in patch:
        cleaned["known_auto_skills"] = _clean_text_list(
            patch["known_auto_skills"], max_items=200, max_len=80
        )
    if "notified_task_failures" in patch:
        cleaned["notified_task_failures"] = _clean_text_list(
            patch["notified_task_failures"], max_items=200, max_len=64
        )
    if "send_key" in patch:
        send_key = patch["send_key"]
        if not isinstance(send_key, str) or send_key not in _SEND_KEYS:
            raise ValueError("发送方式只能是 enter / ctrl_enter")
        cleaned["send_key"] = send_key
    if "auto_scroll" in patch:
        if not isinstance(patch["auto_scroll"], bool):
            raise ValueError("自动滚动设置格式不正确")
        cleaned["auto_scroll"] = patch["auto_scroll"]
    if "reasoning_expanded" in patch:
        if not isinstance(patch["reasoning_expanded"], bool):
            raise ValueError("思考过程展开设置格式不正确")
        cleaned["reasoning_expanded"] = patch["reasoning_expanded"]
    if "default_page" in patch:
        page = patch["default_page"]
        if not isinstance(page, str) or page not in _DEFAULT_PAGES:
            raise ValueError("默认首页不在可选范围内")
        cleaned["default_page"] = page
    if "table_page_size" in patch:
        size = patch["table_page_size"]
        if not isinstance(size, int) or isinstance(size, bool) or size not in _TABLE_PAGE_SIZES:
            raise ValueError("表格每页行数只能是 20 / 50 / 100")
        cleaned["table_page_size"] = size
    if "table_density" in patch:
        density = patch["table_density"]
        if not isinstance(density, str) or density not in _TABLE_DENSITIES:
            raise ValueError("表格密度只能是 comfortable / compact")
        cleaned["table_density"] = density
    if "reduced_motion" in patch:
        if not isinstance(patch["reduced_motion"], bool):
            raise ValueError("减少动画设置格式不正确")
        cleaned["reduced_motion"] = patch["reduced_motion"]
    if "show_trace_rows" in patch:
        if not isinstance(patch["show_trace_rows"], bool):
            raise ValueError("数据核对行显示设置格式不正确")
        cleaned["show_trace_rows"] = patch["show_trace_rows"]
    return cleaned


def _memory_get(owner_id: str) -> dict[str, Any]:
    with _memory_lock:
        return dict(_memory.get(owner_id, {}))


def _memory_merge(owner_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    with _memory_lock:
        merged = {**_memory.get(owner_id, {}), **patch}
        _memory[owner_id] = merged
        return dict(merged)


def get_preferences(owner_id: str) -> dict[str, Any]:
    owner = (owner_id or "local").strip()[:64] or "local"
    if not ensure_schema():
        return _memory_get(owner)
    try:
        with _ro_engine().connect() as conn:
            raw = conn.execute(
                text(f"SELECT prefs_json FROM {_TABLE} WHERE owner_id = :owner"),
                {"owner": owner},
            ).scalar()
        if not raw:
            return {}
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except Exception as exc:
        logger.warning("用户偏好读取失败，回退进程内存：%s", exc)
        return _memory_get(owner)


def update_preferences(owner_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    owner = (owner_id or "local").strip()[:64] or "local"
    cleaned = validate_patch(patch)
    if not cleaned:
        return get_preferences(owner)
    if not ensure_schema():
        return _memory_merge(owner, cleaned)
    try:
        with _rw_engine().begin() as conn:
            raw = conn.execute(
                text(f"SELECT prefs_json FROM {_TABLE} WHERE owner_id = :owner FOR UPDATE"),
                {"owner": owner},
            ).scalar()
            current: dict[str, Any] = {}
            if raw:
                try:
                    parsed = json.loads(str(raw))
                    if isinstance(parsed, dict):
                        current = parsed
                except ValueError:
                    current = {}
            merged = {**current, **cleaned}
            payload = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
            if len(payload.encode("utf-8")) > 200_000:
                raise ValueError("偏好内容过大")
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (owner_id, prefs_json) VALUES (:owner, :payload) "
                    "ON DUPLICATE KEY UPDATE prefs_json = VALUES(prefs_json)"
                ),
                {"owner": owner, "payload": payload},
            )
        return merged
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("用户偏好写入失败，回退进程内存：%s", exc)
        return _memory_merge(owner, cleaned)
