"""审计日志：记录"谁在什么时候对什么做了什么"。

中间件层兜底记全部 POST/PUT/DELETE；高价值端点（chat/导入/设置/任务）
补 action + detail。写库失败只记 warning，绝不阻断业务。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import threading
from datetime import datetime
from typing import Any

from sqlalchemy import text

from app.core import db

logger = logging.getLogger(__name__)

_ensured = False
_lock = threading.Lock()

# 高价值端点的 action 映射（path 前缀匹配 -> 动作名）
_ACTION_BY_PREFIX = [
    ("/chat", "chat"),
    ("/report", "report"),
    ("/files/parse", "file_parse"),
    ("/data/import", "data_import"),
    ("/data/tables", "data_table_delete"),
    ("/settings", "settings_update"),
    ("/tasks", "task_manage"),
    ("/skills", "skill_manage"),
    ("/mcp", "mcp_manage"),
    ("/auth/login", "login"),
    ("/auth/logout", "logout"),
    ("/memory", "memory_manage"),
    ("/feedback", "feedback"),
    # 知识库：AI 学习相关动作优先匹配，其余归入知识库管理
    ("/knowledge/web-learn/run", "knowledge_learn"),
    ("/knowledge/web-learn/cancel", "knowledge_learn_pause"),
    ("/knowledge/web-learn/mode", "knowledge_learn_mode"),
    ("/knowledge/consolidate", "knowledge_consolidate"),
    ("/knowledge", "knowledge_manage"),
    # 视频渲染：分镜渲染、批量渲染与成片校验统一归为 video_render
    ("/video-render", "video_render"),
    ("/materials/upload", "material_upload"),
    ("/materials", "material_manage"),
]

# detail JSON 落库上限（MySQL JSON 列必须为合法 JSON，超长时保留摘要而不是截断字符串）
_MAX_DETAIL_CHARS = 2000

# 不记录的路径（高频心跳/只读）
_SKIP_PREFIXES = ("/health", "/metrics", "/docs", "/redoc", "/openapi.json", "/assets/", "/static/")


def _ensure_table() -> bool:
    global _ensured
    if _ensured:
        return True
    with _lock:
        if _ensured:
            return True
        try:
            engine = db.get_rw_engine()
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE TABLE IF NOT EXISTS audit_log ("
                        " id         BIGINT AUTO_INCREMENT PRIMARY KEY,"
                        " user_id    VARCHAR(64) NOT NULL DEFAULT '',"
                        " username   VARCHAR(64) NOT NULL DEFAULT '',"
                        " method     VARCHAR(8)  NOT NULL DEFAULT '',"
                        " path       VARCHAR(255) NOT NULL DEFAULT '',"
                        " action     VARCHAR(32) NOT NULL DEFAULT '',"
                        " status_code INT NOT NULL DEFAULT 0,"
                        " request_id VARCHAR(64) NOT NULL DEFAULT '',"
                        " detail     JSON,"
                        " created_at DATETIME DEFAULT CURRENT_TIMESTAMP,"
                        " KEY idx_user_time (user_id, created_at),"
                        " KEY idx_path_time (path, created_at)"
                        ") COMMENT='审计日志'"
                    )
                )
            _ensured = True
            return True
        except Exception as exc:
            logger.warning("audit ensure_table failed: %s", exc)
            return False


def _action_for(path: str) -> str:
    for prefix, action in _ACTION_BY_PREFIX:
        if path.startswith(prefix):
            return action
    return ""


def _detail_json(detail: dict[str, Any] | None) -> str | None:
    """序列化 detail 并控制在落库上限内，保证结果始终是合法 JSON。

    注意不能对序列化后的字符串做字符截断：截断点落在转义序列中间会得到
    非法 JSON，MySQL JSON 列会整条拒收（record 静默吞错，审计就丢了）。
    这里改为迭代缩短 summary 直到能装下，最终兜底也仍是完整 JSON。
    """
    if not detail:
        return None
    raw = json.dumps(detail, ensure_ascii=False, default=str)
    if len(raw) <= _MAX_DETAIL_CHARS:
        return raw
    summary = str(detail.get("summary") or detail.get("message") or "操作详情过长，已省略部分字段")
    slim: dict[str, Any] = {"summary": summary, "truncated": True}
    for key in ("operation", "status", "learned", "titles", "online", "action"):
        if key in detail:
            slim[key] = detail[key]
    # 逐步减半 summary（并逐个丢弃附加键），任何一步装得下就返回
    keep_keys = [key for key in ("operation", "status", "learned", "titles", "online", "action") if key in slim]
    while True:
        candidate = json.dumps(slim, ensure_ascii=False, default=str)
        if len(candidate) <= _MAX_DETAIL_CHARS:
            return candidate
        if keep_keys:
            slim.pop(keep_keys.pop(), None)
            continue
        half = slim["summary"][: max(1, len(str(slim["summary"])) // 2)]
        if str(half) == str(slim["summary"]):
            break
        slim["summary"] = half
    return json.dumps({"summary": "操作详情过长", "truncated": True}, ensure_ascii=False)


def record(
    user_id: str = "",
    username: str = "",
    method: str = "",
    path: str = "",
    status_code: int = 0,
    request_id: str = "",
    detail: dict[str, Any] | None = None,
    action: str = "",
) -> None:
    """写一条审计记录；失败静默（审计不能阻断业务）。

    action 为空时按 path 前缀映射；显式传入 action 用于区分同一前缀下的细分动作。
    """
    if not _ensure_table():
        return
    explicit_action = str(action or "").strip()
    action = explicit_action or _action_for(path)
    try:
        engine = db.get_rw_engine()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_log "
                    "(user_id, username, method, path, action, status_code, request_id, detail) "
                    "VALUES (:u, :n, :m, :p, :a, :s, :r, :d)"
                ),
                {
                    "u": str(user_id or "")[:64],
                    "n": str(username or "")[:64],
                    "m": str(method or "")[:8],
                    "p": str(path or "")[:255],
                    "a": action[:32],
                    "s": int(status_code or 0),
                    "r": str(request_id or "")[:64],
                    "d": _detail_json(detail),
                },
            )
    except Exception as exc:
        logger.warning("audit record failed: %s", exc)


def should_audit(method: str, path: str) -> bool:
    """只记写操作（POST/PUT/DELETE/PATCH），跳过心跳与静态资源。"""
    if method not in {"POST", "PUT", "DELETE", "PATCH"}:
        return False
    if path in _SKIP_PREFIXES or any(path.startswith(p) for p in _SKIP_PREFIXES):
        return False
    return True


def query_logs(
    limit: int = 50,
    user_id: str = "",
    path_prefix: str = "",
    action: str = "",
    keyword: str = "",
) -> list[dict[str, Any]]:
    """查询审计记录（新到旧）。"""
    if not _ensure_table():
        return []
    conditions = []
    params: dict[str, Any] = {"n": limit}
    if user_id:
        conditions.append("user_id = :u")
        params["u"] = user_id
    if path_prefix:
        conditions.append("path LIKE :p")
        params["p"] = f"{path_prefix}%"
    if action:
        conditions.append("action = :a")
        params["a"] = action
    if keyword:
        conditions.append(
            "(username LIKE :k OR path LIKE :k OR request_id LIKE :k OR action LIKE :k "
            "OR CAST(detail AS CHAR) LIKE :k)"
        )
        params["k"] = f"%{keyword}%"
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    try:
        engine = db.get_read_engine()
        with engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        f"SELECT id, user_id, username, method, path, action, "
                        f"status_code, request_id, detail, created_at "
                        f"FROM audit_log {where} ORDER BY id DESC LIMIT :n"
                    ),
                    params,
                )
                .mappings()
                .all()
            )
        return [
            {
                "id": int(row["id"]),
                "user_id": str(row["user_id"] or ""),
                "username": str(row["username"] or ""),
                "method": str(row["method"] or ""),
                "path": str(row["path"] or ""),
                "action": str(row["action"] or ""),
                "status_code": int(row["status_code"] or 0),
                "request_id": str(row["request_id"] or ""),
                "detail": row.get("detail"),
                "created_at": str(row["created_at"] or ""),
            }
            for row in rows
        ]
    except Exception as exc:
        logger.warning("audit query failed: %s", exc)
        return []


def _csv_safe(value: Any) -> str:
    """防 CSV 公式注入：以 = + - @ 等开头的单元格前置单引号，避免被表格软件当公式执行。"""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def export_csv(rows: list[dict[str, Any]]) -> str:
    """把审计记录导出为带 BOM 的 CSV 文本（UTF-8，Excel 直接打开不乱码）。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(["时间", "用户", "账号ID", "动作", "方法", "路径", "状态码", "追踪码", "详情"])
    for row in rows:
        detail = row.get("detail")
        if detail is None:
            detail_text = ""
        elif isinstance(detail, str):
            detail_text = detail
        else:
            detail_text = json.dumps(detail, ensure_ascii=False, default=str)
        writer.writerow(
            [
                _csv_safe(row.get("created_at", "")),
                _csv_safe(row.get("username", "")),
                _csv_safe(row.get("user_id", "")),
                _csv_safe(row.get("action", "")),
                _csv_safe(row.get("method", "")),
                _csv_safe(row.get("path", "")),
                _csv_safe(row.get("status_code", "")),
                _csv_safe(row.get("request_id", "")),
                _csv_safe(detail_text),
            ]
        )
    return "\ufeff" + buffer.getvalue()


# 审计导出统一列定义：CSV / Excel / JSON 保持同一套字段与中文表头
EXPORT_COLUMNS: list[dict[str, Any]] = [
    {"key": "created_at", "label": "时间", "type": "string"},
    {"key": "username", "label": "用户", "type": "string"},
    {"key": "user_id", "label": "账号ID", "type": "string"},
    {"key": "action", "label": "动作", "type": "string"},
    {"key": "method", "label": "方法", "type": "string"},
    {"key": "path", "label": "路径", "type": "string"},
    {"key": "status_code", "label": "状态码", "type": "number", "precision": 0},
    {"key": "request_id", "label": "追踪码", "type": "string"},
    {"key": "detail", "label": "详情", "type": "string"},
]

# 审计导出支持的格式：media_type 与文件扩展名
EXPORT_FORMATS: dict[str, tuple[str, str]] = {
    "csv": ("text/csv; charset=utf-8", "csv"),
    "xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "xlsx",
    ),
    "json": ("application/json; charset=utf-8", "json"),
}


def _detail_text(detail: Any) -> str:
    if detail is None:
        return ""
    if isinstance(detail, str):
        return detail
    return json.dumps(detail, ensure_ascii=False, default=str)


def export_xlsx(rows: list[dict[str, Any]]) -> bytes:
    """把审计记录导出为 Excel（复用 exporter 样式：标题、导出时间、表头冻结与筛选）。"""
    from app.core import exporter

    data = [
        {
            "created_at": str(row.get("created_at") or ""),
            "username": str(row.get("username") or ""),
            "user_id": str(row.get("user_id") or ""),
            "action": str(row.get("action") or ""),
            "method": str(row.get("method") or ""),
            "path": str(row.get("path") or ""),
            "status_code": row.get("status_code") or 0,
            "request_id": str(row.get("request_id") or ""),
            "detail": _detail_text(row.get("detail")),
        }
        for row in rows
    ]
    return exporter.build_xlsx(
        title="操作审计记录",
        question="",
        report="",
        date_start="",
        date_end="",
        columns=EXPORT_COLUMNS,
        rows=data,
        source_note="按导出时的筛选条件生成",
        sheet_title="审计记录",
    )


def export_json(rows: list[dict[str, Any]]) -> str:
    """把审计记录导出为 JSON：便于程序处理，detail 尽量还原为结构化对象。"""
    items: list[dict[str, Any]] = []
    for row in rows:
        detail = row.get("detail")
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except (TypeError, ValueError):
                pass
        try:
            status_code = int(row.get("status_code") or 0)
        except (TypeError, ValueError):
            status_code = 0
        items.append(
            {
                "created_at": str(row.get("created_at") or ""),
                "username": str(row.get("username") or ""),
                "user_id": str(row.get("user_id") or ""),
                "action": str(row.get("action") or ""),
                "method": str(row.get("method") or ""),
                "path": str(row.get("path") or ""),
                "status_code": status_code,
                "request_id": str(row.get("request_id") or ""),
                "detail": detail,
            }
        )
    payload = {
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(items),
        "items": items,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
