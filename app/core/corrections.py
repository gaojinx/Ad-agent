"""用户级纠错规则库：把用户指出的 AI 错误沉淀成可复用的结构化规则。

职责：
- 从用户的纠错表达中抽取「适用场景 / 错误做法 / 正确做法 / 目标节点」；
- 持久化到 MySQL ``correction_rules`` 表（DB 不可用时退化进程内存）；
- 每轮对话按用户加载启用规则，再按执行节点与问题相关性注入提示词；
- 提供管理端所需的列表、新增、更新、删除与命中统计。

与长期记忆的区别：长期记忆保存偏好/画像/事实，纠错规则专门约束
"以后不要再犯这个错"，并在提示词里以高优先级约束出现。
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text

from app.config import get_settings
from app.core import db
from app.core import memory as memory_store

logger = logging.getLogger(__name__)

_TABLE = "correction_rules"
_MAX_TRIGGER = 300
_MAX_WRONG = 500
_MAX_CORRECT = 500
_MAX_EXAMPLES = 800
_DEFAULT_TOP_K = 5
_DEFAULT_MAX_PROMPT_CHARS = 900
_DEFAULT_MAX_ITEMS_PER_USER = 200
_GLOBAL_KEY = "__global__"

NODE_ALL = "all"
NODE_UNDERSTAND = "understand"
NODE_GEN_SQL = "gen_sql"
NODE_GEN_REPORT = "gen_report"
NODE_GENERAL_ANSWER = "general_answer"
NODE_CONFIG_ANSWER = "config_answer"

SUPPORTED_NODES: tuple[str, ...] = (
    NODE_ALL,
    NODE_UNDERSTAND,
    NODE_GEN_SQL,
    NODE_GEN_REPORT,
    NODE_GENERAL_ANSWER,
    NODE_CONFIG_ANSWER,
)

NODE_LABELS: dict[str, str] = {
    NODE_ALL: "全部节点",
    NODE_UNDERSTAND: "问题理解",
    NODE_GEN_SQL: "取数生成",
    NODE_GEN_REPORT: "报告回答",
    NODE_GENERAL_ANSWER: "通用问答",
    NODE_CONFIG_ANSWER: "配置指引",
}

_NODE_ALIASES = {
    "": NODE_ALL,
    "all": NODE_ALL,
    "any": NODE_ALL,
    "global": NODE_ALL,
    "understand": NODE_UNDERSTAND,
    "intent": NODE_UNDERSTAND,
    "gen_sql": NODE_GEN_SQL,
    "sql": NODE_GEN_SQL,
    "gen_query": NODE_GEN_SQL,
    "gen_mcp_query": NODE_GEN_SQL,
    "gen_report": NODE_GEN_REPORT,
    "report": NODE_GEN_REPORT,
    "general_answer": NODE_GENERAL_ANSWER,
    "config_answer": NODE_CONFIG_ANSWER,
    "config": NODE_CONFIG_ANSWER,
}

_ensure_lock = threading.Lock()
_ensured = False
_fallback_lock = threading.RLock()
_fallback: dict[str, list[dict[str, Any]]] = {}

_hit_lock = threading.RLock()
_hit_buffer: dict[str, set[str]] = {}
# 每轮实际注入到提示词的规则摘要（按 request_id 暂存，_finalize 时转成响应里的 corrections_applied）
_applied_buffer: dict[str, list[dict[str, Any]]] = {}

_HASH_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)

# 明确的“纠正/以后保持”信号；普通取数请求（如“不要抖音，看快手”）不触发自动沉淀。
_STRONG_CORRECTION_RE = re.compile(
    r"(错了|不对|写错|说错|弄错|搞错|算错|理解错|记错|搞反"
    r"|纠正|更正|记住|记一下|不要再|别再"
    r"|口径(?:是|为|以|按|改为|改成|应为|统一)|规则(?:是|改为|改成|应为)"
    r"|(?:应|应该)改(?:成|为)?|该改"
    r"|不是[^。！!\n]{1,120}?(?:而是|而应|应该是)"
    r"|(?:我要的是|要的是|需要的是|应该是|口径是)[^。！!\n]{1,80}?[，,\s]*(?:而)?不是"
    r"|(?:以后|今后|下次|往后)(?!的|数据|时间|日期|一周|一个月|每天))"
)

_PREFER_NOT_RE = re.compile(
    r"(?:我要的是|要的是|需要的是|应该是|口径是)\s*([^，,。；;\n]{1,120})"
    r"[，,；;\s]*(?:而)?不是\s*([^。！!\n]{1,120})"
)
_DONT_X_DO_Y_RE = re.compile(
    r"(?:不要再|别再|不要|别)\s*([^，,。；;\n]{2,120})[，,；;\s]+"
    r"((?:应该|应|改为|改成|而是|要|改用|换成|用|看|按|查|回答|写|给)[^。！!\n]{1,240})"
)
_NOT_PATTERN_RE = re.compile(
    r"不是(.{1,120}?)(?:[，,；;\s]*(?:而是|而应|应该是)|[，,；;]\s*是)(.{2,240})"
)
_BUT_PATTERN_RE = re.compile(
    r"(?:错了|不对|写错|说错|弄错|搞错)[，,：:\s]*(?:应该|应|要|改为|改成)(.{2,240})"
)
_SHOULD_PATTERN_RE = re.compile(r"(?:应该|应)(?:是|用|按|先|看|查|回答|写|给)?([^。！!\n]{2,240})")
_CHANGE_PATTERN_RE = re.compile(r"(?:应该|该|应)改(?:成|为)?([^。！!\n]{2,240})")
_AFTER_PATTERN_RE = re.compile(
    r"(?:以后|今后|下次|往后)(?:都|也|请|麻烦|要|一定|记得)?(?:不要|别|不能|先|按|用|看|回答|写|给|把)?([^。！!\n]{2,260})"
)
_NO_MORE_PATTERN_RE = re.compile(r"(?:不要再|别再|以后不要|以后别|下次不要|下次别)([^。！!\n]{2,240})")
_MEMORIZE_PATTERN_RE = re.compile(r"(?:记住(?:了)?|记一下)[：:，,\s]*(.{4,260})")
_MISREPORT_PATTERN_RE = re.compile(
    r"把(.{1,60}?)(?:说成|写成|当成|算成|理解成|搞成)(.{1,60}?)(?:了|[，,。；;\s]|$)"
)
_NOT_WRONG_RE = re.compile(r"不是(.{1,120}?)(?:[，,；;。\n]|$)")
_SENTENCE_SPLIT_RE = re.compile(r"[。！!\n；;]+")
# 明确的“此前做错了”信号；用于区分普通问句/选择句（如“应该看哪张表”“用 A 还是 B”）
_ERROR_SIGNAL_RE = re.compile(
    r"(错了|不对|写错|说错|弄错|搞错|算错|理解错|记错|搞反|反了|纠正|更正)"
)
_QUESTION_OR_CHOICE_RE = re.compile(r"[?？]|怎么|如何|什么|哪|吗|呢|还是|是否|多少")
_GENERIC_WRONG = {"错了", "不对", "你错了", "刚才错了", "搞错了", "弄错了", "说错了", "写错了", "算错了"}

_SQL_HINT_RE = re.compile(
    r"(?i)(sql|select|数据表|导入表|表名|表结构|字段|查询|取数|统计|筛选|过滤|where|group|join|ad_stat|imp_"
    r"|(?<![列图报代发仪外])表(?!格|示|达|现|情|面|白|演|率)"
    r"|日期|时间|天数|区间|口径|指标|近\s*\d+\s*天|\d+\s*天)"
)
_CONFIG_HINT_RE = re.compile(r"(?i)(配置|接入|设置|地址|路径|接口|令牌|token|密钥)")
_UNDERSTAND_HINT_RE = re.compile(r"(理解|指代|反问|意图|改写|识别成|识别为|搞混.*平台|平台.*搞混)")
_REPORT_HINT_RE = re.compile(
    r"(回答|回复|报告|正文|结论|建议|排版|格式|语气|简洁|详细|表格|单位|表述|用词|别写|不要写)"
)

# 明确的“禁止使用某张表”指令 → 用于 SQL 生成后的确定性守卫。
_FORBIDDEN_TABLE_RE = re.compile(
    r"(?:不要|别|禁止|不可|不能|勿)\s*(?:再)?\s*(?:使用|用|查|查询|看|走)\s*[「『\"'`]?"
    r"([a-zA-Z_][a-zA-Z0-9_]{1,63})[」』\"'`]?\s*(?:表)?",
    re.IGNORECASE,
)
_SQL_IDENTIFIER_STOPWORDS = {
    "select", "from", "where", "join", "left", "right", "inner", "outer", "full",
    "group", "order", "by", "limit", "offset", "union", "all", "as", "on", "and",
    "or", "not", "in", "like", "having", "distinct", "case", "when", "then", "else",
    "end", "table", "tables", "sql", "markdown", "json", "excel", "csv", "html",
}
_NO_TABLE_OUTPUT_RE = re.compile(
    r"(?:不要|别|禁止|不能|不可|勿)\s*(?:再)?\s*(?:使用|用|输出|生成|写|画)?\s*(?:markdown\s*)?表格",
    re.IGNORECASE,
)


def _setting(name: str, default: Any) -> Any:
    try:
        return getattr(get_settings(), name, default)
    except Exception:
        return default


def normalize_user_id(raw: str | None) -> str:
    return memory_store.normalize_user_id(raw)


def normalize_target_node(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    return _NODE_ALIASES.get(raw, NODE_ALL)


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _now() -> datetime:
    return datetime.now()


def _text_key(value: str) -> str:
    return _HASH_PUNCT_RE.sub("", (value or "").lower())


def rule_hash(
    *,
    trigger: str,
    wrong_behavior: str,
    correct_behavior: str,
    target_node: str,
) -> str:
    raw = "|".join(
        [
            normalize_target_node(target_node),
            _text_key(trigger),
            _text_key(wrong_behavior),
            _text_key(correct_behavior),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _ro_engine():
    return db.get_read_engine()


def _rw_engine():
    return db.get_rw_engine()


def _ensure_table() -> bool:
    """懒建表；失败时本进程降级内存。"""
    global _ensured
    if not bool(_setting("corrections_enabled", True)):
        return False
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
                        "id VARCHAR(40) PRIMARY KEY, "
                        "user_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "scope VARCHAR(16) NOT NULL DEFAULT 'user', "
                        "trigger_text VARCHAR(300) NOT NULL DEFAULT '', "
                        "wrong_behavior VARCHAR(500) NOT NULL DEFAULT '', "
                        "correct_behavior VARCHAR(500) NOT NULL, "
                        "examples VARCHAR(800) NOT NULL DEFAULT '', "
                        "target_node VARCHAR(32) NOT NULL DEFAULT 'all', "
                        "enabled TINYINT(1) NOT NULL DEFAULT 1, "
                        "priority INT NOT NULL DEFAULT 50, "
                        "hit_count INT NOT NULL DEFAULT 0, "
                        "source VARCHAR(16) NOT NULL DEFAULT 'auto', "
                        "normalized_hash CHAR(64) NOT NULL, "
                        "source_session_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "source_request_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP, "
                        "last_used_at DATETIME NULL, "
                        "deleted_at DATETIME NULL, "
                        "UNIQUE KEY uq_correction_owner_hash (user_id, normalized_hash), "
                        "KEY idx_correction_owner_active (user_id, deleted_at, enabled, target_node), "
                        "KEY idx_correction_scope (scope, deleted_at, enabled))"
                    )
                )
            _ensured = True
        except Exception as exc:  # noqa: BLE001 - DB 不可用时降级
            logger.warning("纠错规则表初始化失败，降级为进程内存：%s", exc)
        return _ensured


def _priority_int(value: Any, default: int = 50) -> int:
    """优先级数值化：0 是合法的最低优先级，只有缺失/非数值才回退默认值。"""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _row_dict(row: Any) -> dict[str, Any]:
    item = dict(row)
    if "trigger_text" in item:
        item["trigger"] = item.pop("trigger_text")
    item.setdefault("trigger", "")
    item["scope"] = str(item.get("scope") or "user")
    item["target_node"] = normalize_target_node(str(item.get("target_node") or NODE_ALL))
    item["enabled"] = bool(item.get("enabled", True))
    item["priority"] = int(item.get("priority") or 0)
    item["hit_count"] = int(item.get("hit_count") or 0)
    return item




def _owner_key(user_id: str, scope: str = "user") -> str:
    return _GLOBAL_KEY if str(scope or "user").lower() == "global" else user_id


def _fallback_rows_for(uid: str, *, include_deleted: bool = False) -> list[dict[str, Any]]:
    keys = [uid] if uid else []
    keys.append(_GLOBAL_KEY)
    rows: list[dict[str, Any]] = []
    with _fallback_lock:
        for key in keys:
            for item in _fallback.get(key, []):
                if not include_deleted and item.get("deleted_at"):
                    continue
                rows.append(dict(item))
    return rows


def _load_rows(user_id: str, *, include_deleted: bool = False) -> list[dict[str, Any]]:
    uid = normalize_user_id(user_id)
    if _ensure_table():
        try:
            where = "(user_id = :uid OR scope = 'global')"
            if not include_deleted:
                where += " AND deleted_at IS NULL"
            sql = (
                "SELECT id, user_id, scope, trigger_text, wrong_behavior, correct_behavior, "
                "examples, target_node, enabled, priority, hit_count, source, normalized_hash, "
                "source_session_id, source_request_id, created_at, updated_at, last_used_at, "
                f"deleted_at FROM {_TABLE} WHERE {where}"
            )
            with _ro_engine().connect() as conn:
                rows = conn.execute(text(sql), {"uid": uid}).mappings().all()
            return [_row_dict(item) for item in rows]
        except Exception as exc:  # noqa: BLE001
            logger.warning("纠错规则读取失败，降级进程内存：%s", exc)
    return _fallback_rows_for(uid, include_deleted=include_deleted)


def _fallback_save(row: dict[str, Any]) -> None:
    key = _owner_key(row.get("user_id", ""), row.get("scope", "user"))
    with _fallback_lock:
        rows = _fallback.setdefault(key, [])
        for index, item in enumerate(rows):
            if item.get("id") == row["id"]:
                rows[index] = {**item, **row, "created_at": item.get("created_at") or row.get("created_at")}
                return
        rows.append(dict(row))


def _fallback_find(rule_id: str, uid: str, *, allow_global: bool = False) -> dict[str, Any] | None:
    keys = [uid] + ([_GLOBAL_KEY] if allow_global else [])
    with _fallback_lock:
        for key in keys:
            for item in _fallback.get(key, []):
                if item.get("id") == rule_id and not item.get("deleted_at"):
                    return dict(item)
    return None


def _find_by_hash(
    uid: str,
    digest: str,
    scope: str = "user",
    *,
    exclude_id: str = "",
    include_deleted: bool = False,
) -> dict[str, Any] | None:
    owner_key = _owner_key(uid, scope)
    for item in _load_rows(uid if scope != "global" else "", include_deleted=include_deleted):
        if item.get("id") == exclude_id:
            continue
        if _owner_key(item.get("user_id", ""), item.get("scope", "user")) != owner_key:
            continue
        if item.get("normalized_hash") == digest:
            return item
    return None


def _find_same_scene(
    uid: str,
    trigger: str,
    target_node: str,
    *,
    exclude_id: str = "",
) -> dict[str, Any] | None:
    key = _text_key(trigger)
    if not key:
        return None
    for item in _load_rows(uid):
        if item.get("id") == exclude_id:
            continue
        if str(item.get("scope") or "user") != "user":
            continue
        if normalize_target_node(str(item.get("target_node") or "")) != target_node:
            continue
        if _text_key(str(item.get("trigger") or "")) == key:
            return item
    return None


def _insert_row(row: dict[str, Any]) -> bool:
    if not _ensure_table():
        return False
    params = {
        "id": row["id"],
        "user_id": row.get("user_id", ""),
        "scope": row.get("scope", "user"),
        "trigger_text": row.get("trigger", ""),
        "wrong_behavior": row.get("wrong_behavior", ""),
        "correct_behavior": row.get("correct_behavior", ""),
        "examples": row.get("examples", ""),
        "target_node": row.get("target_node", NODE_ALL),
        "enabled": 1 if row.get("enabled", True) else 0,
        "priority": _priority_int(row.get("priority")),
        "hit_count": int(row.get("hit_count") or 0),
        "source": row.get("source", "auto"),
        "normalized_hash": row.get("normalized_hash", ""),
        "source_session_id": row.get("source_session_id", ""),
        "source_request_id": row.get("source_request_id", ""),
        "created_at": row.get("created_at") or _now(),
        "updated_at": row.get("updated_at") or row.get("created_at") or _now(),
    }
    try:
        with _rw_engine().begin() as conn:
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} "
                    "(id, user_id, scope, trigger_text, wrong_behavior, correct_behavior, "
                    "examples, target_node, enabled, priority, hit_count, source, normalized_hash, "
                    "source_session_id, source_request_id, created_at, updated_at) "
                    "VALUES (:id, :user_id, :scope, :trigger_text, :wrong_behavior, :correct_behavior, "
                    ":examples, :target_node, :enabled, :priority, :hit_count, :source, :normalized_hash, "
                    ":source_session_id, :source_request_id, :created_at, :updated_at)"
                ),
                params,
            )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("纠错规则写入失败，降级进程内存：%s", exc)
        return False


def _update_row_db(
    row: dict[str, Any],
    *,
    release_deleted: dict[str, Any] | None = None,
) -> bool:
    """更新数据库中的规则行。

    返回 True 表示已更新；False 表示表不可用或目标行不在数据库（调用方降级到进程内存储）。
    SQL 异常原样抛出，避免数据库写入失败却被进程内写入掩盖成“保存成功”。
    """
    if not _ensure_table():
        return False
    params = {
        "id": row["id"],
        "user_id": row.get("user_id", ""),
        "trigger_text": row.get("trigger", ""),
        "wrong_behavior": row.get("wrong_behavior", ""),
        "correct_behavior": row.get("correct_behavior", ""),
        "examples": row.get("examples", ""),
        "target_node": row.get("target_node", NODE_ALL),
        "enabled": 1 if row.get("enabled", True) else 0,
        "priority": _priority_int(row.get("priority")),
        "normalized_hash": row.get("normalized_hash", ""),
        "source_session_id": row.get("source_session_id", ""),
        "source_request_id": row.get("source_request_id", ""),
        "updated_at": row.get("updated_at") or _now(),
    }
    try:
        with _rw_engine().begin() as conn:
            release = release_deleted or {}
            release_id = str(release.get("id") or "")
            if release_id and release_id != str(row.get("id") or ""):
                old_hash = str(release.get("normalized_hash") or "")
                tombstone = hashlib.sha256(
                    f"deleted:{release_id}:{old_hash}".encode("utf-8")
                ).hexdigest()
                # 已软删的旧行仍占用 (user_id, normalized_hash) 唯一键：把它的哈希
                # 改成确定性墓碑值，腾出唯一键给当前更新（与主更新同一事务）。
                conn.execute(
                    text(
                        f"UPDATE {_TABLE} SET normalized_hash=:tombstone "
                        "WHERE id=:release_id AND user_id=:release_uid AND deleted_at IS NOT NULL"
                    ),
                    {
                        "tombstone": tombstone,
                        "release_id": release_id,
                        "release_uid": release.get("user_id", ""),
                    },
                )
            result = conn.execute(
                text(
                    f"UPDATE {_TABLE} SET trigger_text=:trigger_text, "
                    "wrong_behavior=:wrong_behavior, correct_behavior=:correct_behavior, "
                    "examples=:examples, target_node=:target_node, enabled=:enabled, "
                    "priority=:priority, normalized_hash=:normalized_hash, "
                    "source_session_id=:source_session_id, source_request_id=:source_request_id, "
                    "updated_at=:updated_at, deleted_at=NULL "
                    "WHERE id=:id AND user_id=:user_id"
                ),
                params,
            )
        return bool(getattr(result, "rowcount", 0))
    except Exception as exc:  # noqa: BLE001
        logger.warning("纠错规则更新失败：%s", exc)
        raise


def _validate_texts(
    trigger: str,
    wrong_behavior: str,
    correct_behavior: str,
    examples: str = "",
) -> tuple[str, str, str, str] | None:
    trigger = _clip(trigger, _MAX_TRIGGER)
    wrong = _clip(wrong_behavior, _MAX_WRONG)
    correct = _clip(correct_behavior, _MAX_CORRECT)
    examples = _clip(examples, _MAX_EXAMPLES)
    if len(correct) < 2 or (len(correct) < 4 and len(trigger) < 4):
        return None
    if any(memory_store.is_sensitive(part) for part in (trigger, wrong, correct, examples)):
        return None
    return trigger, wrong, correct, examples


def _enforce_limit(uid: str) -> None:
    limit = max(1, int(_setting("corrections_max_items_per_user", _DEFAULT_MAX_ITEMS_PER_USER)))
    rows = [item for item in _load_rows(uid) if str(item.get("scope") or "user") == "user"]
    if len(rows) <= limit:
        return
    rows.sort(
        key=lambda item: (
            1 if str(item.get("source") or "") == "manual" else 0,
            int(item.get("priority") or 0),
            str(item.get("updated_at") or ""),
        )
    )
    for item in rows[: len(rows) - limit]:
        _soft_delete(str(item.get("id") or ""), uid, allow_global=False)


def _soft_delete(rule_id: str, uid: str, *, allow_global: bool = False) -> bool:
    if not rule_id:
        return False
    if _ensure_table():
        try:
            where = "(user_id = :uid AND scope = 'user')"
            if allow_global:
                where = f"({where} OR scope = 'global')"
            with _rw_engine().begin() as conn:
                result = conn.execute(
                    text(
                        f"UPDATE {_TABLE} SET deleted_at=NOW() "
                        f"WHERE id=:id AND deleted_at IS NULL AND {where}"
                    ),
                    {"id": rule_id, "uid": uid},
                )
            if result.rowcount:
                return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("纠错规则删除失败：%s", exc)
    keys = [uid] + ([_GLOBAL_KEY] if allow_global else [])
    with _fallback_lock:
        for key in keys:
            for item in _fallback.get(key, []):
                if item.get("id") == rule_id and not item.get("deleted_at"):
                    item["deleted_at"] = _now()
                    return True
    return False


def create_rule(
    owner_id: str,
    *,
    trigger: str = "",
    wrong_behavior: str = "",
    correct_behavior: str = "",
    examples: str = "",
    target_node: str = NODE_ALL,
    priority: int = 50,
    enabled: bool = True,
    scope: str = "user",
    source: str = "manual",
    source_session_id: str = "",
    source_request_id: str = "",
    rule_id: str | None = None,
) -> dict[str, Any] | None:
    """新增或合并一条纠错规则。全局规则由路由层校验管理员权限。"""
    if not bool(_setting("corrections_enabled", True)):
        return None
    scope = "global" if str(scope or "").lower() == "global" else "user"
    uid = normalize_user_id(owner_id)
    if scope == "global":
        uid = ""
    elif not uid:
        return None
    validated = _validate_texts(trigger, wrong_behavior, correct_behavior, examples)
    if validated is None:
        return None
    trigger, wrong, correct, examples = validated
    node = normalize_target_node(target_node)
    if not trigger:
        trigger = correct[:120]
    priority = max(0, min(100, int(priority)))
    digest = rule_hash(
        trigger=trigger,
        wrong_behavior=wrong,
        correct_behavior=correct,
        target_node=node,
    )
    existing = _find_by_hash(uid, digest, scope)
    if existing is None and scope == "user":
        existing = _find_same_scene(uid, trigger, node)
    if existing is None:
        # 软删除后重新提出同一规则时复用原行，避免触发 (user_id, normalized_hash) 唯一键冲突
        existing = _find_by_hash(uid, digest, scope, include_deleted=True)
    now = _now()
    if existing is not None:
        merged = {
            **existing,
            "trigger": trigger,
            "wrong_behavior": wrong,
            "correct_behavior": correct,
            "examples": examples or str(existing.get("examples") or ""),
            "target_node": node,
            "enabled": bool(enabled),
            "priority": max(priority, int(existing.get("priority") or 0)) if source == "auto" else priority,
            "source": str(existing.get("source") or source),
            "normalized_hash": digest,
            "source_session_id": _clip(source_session_id, 64),
            "source_request_id": _clip(source_request_id, 64),
            "updated_at": now,
            "deleted_at": None,
        }
        # 同场景合并后新哈希可能命中已软删的旧行，更新前先定位并腾出唯一键
        release_deleted = _find_by_hash(
            uid,
            digest,
            scope,
            exclude_id=str(existing.get("id") or ""),
            include_deleted=True,
        )
        if release_deleted is not None and not release_deleted.get("deleted_at"):
            release_deleted = None
        try:
            persisted = _update_row_db(merged, release_deleted=release_deleted)
        except Exception as exc:  # noqa: BLE001
            raise ValueError("纠错规则保存失败，请稍后重试") from exc
        if not persisted:
            _fallback_save(merged)
        return merged

    row: dict[str, Any] = {
        "id": rule_id or f"corr_{uuid.uuid4().hex[:24]}",
        "user_id": uid,
        "scope": scope,
        "trigger": trigger,
        "wrong_behavior": wrong,
        "correct_behavior": correct,
        "examples": examples,
        "target_node": node,
        "enabled": bool(enabled),
        "priority": priority,
        "hit_count": 0,
        "source": source,
        "normalized_hash": digest,
        "source_session_id": _clip(source_session_id, 64),
        "source_request_id": _clip(source_request_id, 64),
        "created_at": now,
        "updated_at": now,
        "last_used_at": None,
        "deleted_at": None,
    }
    if not _insert_row(row):
        _fallback_save(row)
    if scope == "user":
        _enforce_limit(uid)
    return row


def update_rule(
    owner_id: str,
    rule_id: str,
    payload: dict[str, Any],
    *,
    allow_global: bool = False,
) -> dict[str, Any] | None:
    uid = normalize_user_id(owner_id)
    if not rule_id or (not uid and not allow_global):
        return None
    target: dict[str, Any] | None = None
    if _ensure_table():
        try:
            where = "(user_id = :uid AND scope = 'user')"
            if allow_global:
                where = f"({where} OR scope = 'global')"
            with _ro_engine().connect() as conn:
                row = conn.execute(
                    text(
                        "SELECT id, user_id, scope, trigger_text, wrong_behavior, correct_behavior, "
                        "examples, target_node, enabled, priority, hit_count, source, normalized_hash, "
                        "source_session_id, source_request_id, created_at, updated_at, last_used_at, "
                        f"deleted_at FROM {_TABLE} WHERE id=:id AND deleted_at IS NULL AND {where}"
                    ),
                    {"id": rule_id, "uid": uid},
                ).mappings().first()
            if row:
                target = _row_dict(row)
        except Exception as exc:  # noqa: BLE001
            logger.warning("纠错规则更新前读取失败，降级进程内存：%s", exc)
    if target is None:
        target = _fallback_find(rule_id, uid, allow_global=allow_global)
    if target is None:
        return None

    merged = {**target}
    if "trigger" in payload:
        merged["trigger"] = _clip(payload["trigger"], _MAX_TRIGGER)
    if "wrong_behavior" in payload:
        merged["wrong_behavior"] = _clip(payload["wrong_behavior"], _MAX_WRONG)
    if "correct_behavior" in payload:
        merged["correct_behavior"] = _clip(payload["correct_behavior"], _MAX_CORRECT)
    if "examples" in payload:
        merged["examples"] = _clip(payload["examples"], _MAX_EXAMPLES)
    if "target_node" in payload:
        merged["target_node"] = normalize_target_node(str(payload["target_node"]))
    if "priority" in payload:
        merged["priority"] = max(0, min(100, int(payload["priority"])))
    if "enabled" in payload:
        merged["enabled"] = bool(payload["enabled"])
    validated = _validate_texts(
        str(merged.get("trigger") or ""),
        str(merged.get("wrong_behavior") or ""),
        str(merged.get("correct_behavior") or ""),
        str(merged.get("examples") or ""),
    )
    if validated is None:
        return None
    trigger, wrong, correct, examples = validated
    if not trigger:
        trigger = correct[:120]
    merged.update(
        {
            "trigger": trigger,
            "wrong_behavior": wrong,
            "correct_behavior": correct,
            "examples": examples,
            "target_node": normalize_target_node(str(merged.get("target_node") or "")),
            "normalized_hash": rule_hash(
                trigger=trigger,
                wrong_behavior=wrong,
                correct_behavior=correct,
                target_node=str(merged.get("target_node") or ""),
            ),
            "updated_at": _now(),
        }
    )
    owner_key = _owner_key(str(target.get("user_id") or ""), str(target.get("scope") or "user"))
    duplicate = _find_by_hash(
        uid,
        str(merged["normalized_hash"]),
        str(target.get("scope") or "user"),
        exclude_id=rule_id,
    )
    if duplicate is not None and _owner_key(str(duplicate.get("user_id") or ""), str(duplicate.get("scope") or "user")) == owner_key:
        raise ValueError("已存在相同的纠错规则")
    # MySQL 唯一键 (user_id, normalized_hash) 不区分是否软删：若新哈希与某条已软删规则
    # 相同，先释放墓碑行的哈希占用，避免 UPDATE 触发 1062 后被静默降级导致更新丢失。
    release_deleted = _find_by_hash(
        uid,
        str(merged["normalized_hash"]),
        str(target.get("scope") or "user"),
        exclude_id=rule_id,
        include_deleted=True,
    )
    if release_deleted is not None and (
        not release_deleted.get("deleted_at")
        or _owner_key(
            str(release_deleted.get("user_id") or ""),
            str(release_deleted.get("scope") or "user"),
        )
        != owner_key
    ):
        release_deleted = None
    try:
        persisted = _update_row_db(merged, release_deleted=release_deleted)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("纠错规则保存失败，请稍后重试") from exc
    if not persisted:
        _fallback_save(merged)
    return merged


def delete_rule(owner_id: str, rule_id: str, *, allow_global: bool = False) -> bool:
    uid = normalize_user_id(owner_id)
    return _soft_delete(rule_id, uid, allow_global=allow_global)


def list_rules(
    owner_id: str,
    *,
    include_disabled: bool = True,
    include_global: bool = True,
) -> list[dict[str, Any]]:
    if not bool(_setting("corrections_enabled", True)):
        return []
    uid = normalize_user_id(owner_id)
    rows = _load_rows(uid)
    items: list[dict[str, Any]] = []
    for item in rows:
        scope = str(item.get("scope") or "user")
        if scope == "global" and not include_global:
            continue
        if scope == "user" and str(item.get("user_id") or "") != uid:
            continue
        if not include_disabled and not item.get("enabled"):
            continue
        items.append(item)
    items.sort(
        key=lambda item: (
            0 if str(item.get("scope") or "") == "global" else 1,
            0 if item.get("enabled") else 1,
            -int(item.get("priority") or 0),
            str(item.get("updated_at") or ""),
        )
    )
    return items


def load_for_turn(user_id: str, *, max_rules: int = 80) -> list[dict[str, Any]]:
    """一轮对话开始时一次性加载当前用户 + 全局启用规则，后续按节点本地筛选。"""
    if not bool(_setting("corrections_enabled", True)):
        return []
    uid = normalize_user_id(user_id)
    rows = _load_rows(uid)
    items = [
        item
        for item in rows
        if item.get("enabled")
        and (
            (str(item.get("scope") or "user") == "global")
            or (uid and str(item.get("user_id") or "") == uid)
        )
    ]
    items.sort(
        key=lambda item: (
            0 if str(item.get("scope") or "") == "global" else 1,
            -int(item.get("priority") or 0),
            str(item.get("updated_at") or ""),
        )
    )
    return items[: max(1, int(max_rules))]


def _keyword_overlap(question: str, body: str) -> float:
    if not question or not body:
        return 0.0
    tokens = set(re.findall(r"[\u4e00-\u9fff]|[a-zA-Z0-9_]+", question.lower()))
    if not tokens:
        return 0.0
    haystack = body.lower()
    hit = sum(1 for token in tokens if token in haystack)
    return min(1.0, hit / max(1, len(tokens)))


def _rule_score(rule: dict[str, Any], question: str) -> float:
    body = " ".join(
        [
            str(rule.get("trigger") or ""),
            str(rule.get("wrong_behavior") or ""),
            str(rule.get("correct_behavior") or ""),
        ]
    )
    overlap = _keyword_overlap(question, body)
    priority_raw = rule.get("priority")
    priority = float(_priority_int(priority_raw)) / 100.0
    updated = rule.get("updated_at") or _now()
    if isinstance(updated, str):
        try:
            updated = datetime.fromisoformat(updated)
        except ValueError:
            updated = _now()
    age_days = max(0.0, (_now() - updated).total_seconds() / 86400) if isinstance(updated, datetime) else 0.0
    recency = math.exp(-age_days / 120.0)
    hits = min(int(rule.get("hit_count") or 0), 20) / 100.0
    # 手动规则是用户明确表达的约束，同等条件下优先于自动抽取的规则，避免被 top_k 挤掉
    manual_bonus = 0.25 if str(rule.get("source") or "") == "manual" else 0.0
    return round(overlap * 2.0 + priority * 0.7 + recency * 0.15 + hits + manual_bonus, 4)


def _format_rule_line(rule: dict[str, Any]) -> str:
    trigger = _clip(rule.get("trigger"), 80)
    wrong = _clip(rule.get("wrong_behavior"), 110)
    correct = _clip(rule.get("correct_behavior"), 240)
    bits: list[str] = []
    if trigger:
        bits.append(f"场景：{trigger}")
    if wrong:
        bits.append(f"错误做法：{wrong}")
    bits.append(f"正确做法：{correct}")
    return "- " + "；".join(bits)


def _note_hits(request_id: str, rule_ids: list[str]) -> None:
    if not request_id or not rule_ids:
        return
    with _hit_lock:
        _hit_buffer.setdefault(request_id, set()).update(rule_ids)


def _note_applied(request_id: str, rules: list[dict[str, Any]]) -> None:
    if not request_id or not rules:
        return
    summaries: list[dict[str, Any]] = []
    for item in rules:
        rule_id = str(item.get("id") or "")
        if not rule_id:
            continue
        node = normalize_target_node(str(item.get("target_node") or ""))
        summaries.append(
            {
                "id": rule_id,
                "trigger": _clip(item.get("trigger"), 80),
                "correct_behavior": _clip(item.get("correct_behavior"), 120),
                "target_node": node,
                "target_node_label": NODE_LABELS.get(node, NODE_LABELS[NODE_ALL]),
                "source": str(item.get("source") or "auto"),
            }
        )
    if not summaries:
        return
    with _hit_lock:
        bucket = _applied_buffer.setdefault(request_id, [])
        seen = {str(entry.get("id") or "") for entry in bucket}
        for summary in summaries:
            if summary["id"] in seen:
                continue
            seen.add(summary["id"])
            bucket.append(summary)
        if len(bucket) > 12:
            del bucket[12:]
        # 异常请求可能没有走到 _finalize，限制缓冲规模避免常驻内存增长
        while len(_applied_buffer) > 256 and next(iter(_applied_buffer)) != request_id:
            _applied_buffer.pop(next(iter(_applied_buffer)), None)


def consume_applied(request_id: str) -> list[dict[str, Any]]:
    """取出本轮实际注入过的规则摘要（每个 request_id 只消费一次）。"""
    if not request_id:
        return []
    with _hit_lock:
        return list(_applied_buffer.pop(request_id, []))


def _consume_hits(request_id: str) -> list[str]:
    if not request_id:
        return []
    with _hit_lock:
        return list(_hit_buffer.pop(request_id, set()))


def _flush_hits_now(rule_ids: list[str]) -> None:
    if not rule_ids:
        return
    if _ensure_table():
        try:
            with _rw_engine().begin() as conn:
                for rule_id in rule_ids:
                    conn.execute(
                        text(
                            f"UPDATE {_TABLE} SET hit_count = hit_count + 1, "
                            "last_used_at = NOW() WHERE id = :id"
                        ),
                        {"id": rule_id},
                    )
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning("纠错规则命中统计写入失败：%s", exc)
    now = _now()
    with _fallback_lock:
        for rows in _fallback.values():
            for item in rows:
                if item.get("id") in rule_ids:
                    item["hit_count"] = int(item.get("hit_count") or 0) + 1
                    item["last_used_at"] = now


def flush_hits_async(request_id: str) -> None:
    rule_ids = _consume_hits(request_id)
    with _hit_lock:
        _applied_buffer.pop(request_id, None)
    if not rule_ids:
        return

    def worker() -> None:
        _flush_hits_now(rule_ids)

    threading.Thread(target=worker, daemon=True, name="correction-hit").start()


def active_rules(
    rules: list[dict[str, Any]] | None,
    node: str,
) -> list[dict[str, Any]]:
    """返回目标节点（或全节点）下已启用的规则，不应用条数与字符预算。"""
    node_key = normalize_target_node(node)
    return [
        item
        for item in (rules or [])
        if item.get("enabled", True)
        and normalize_target_node(str(item.get("target_node") or "")) in {node_key, NODE_ALL}
    ]


def prompt_block(
    rules: list[dict[str, Any]] | None,
    node: str,
    question: str = "",
    *,
    request_id: str = "",
    max_chars: int | None = None,
    top_k: int | None = None,
) -> str:
    """把当前节点适用的纠错规则拼成紧凑提示块；无规则返回空串。"""
    if not rules:
        return ""
    candidates = active_rules(rules, node)
    if not candidates:
        return ""
    limit = max(1, int(top_k or _setting("corrections_top_k", _DEFAULT_TOP_K)))
    char_limit = max(120, int(max_chars or _setting("corrections_max_prompt_chars", _DEFAULT_MAX_PROMPT_CHARS)))
    candidates.sort(
        key=lambda item: (
            _rule_score(item, question),
            int(item.get("priority") or 0),
            str(item.get("updated_at") or ""),
        ),
        reverse=True,
    )
    header = "【纠错规则（必须遵守；与此前错误做法冲突时以正确做法为准，不要复述规则）】"
    lines: list[str] = []
    used = len(header)
    selected: list[str] = []
    selected_rules: list[dict[str, Any]] = []
    for item in candidates[:limit]:
        line = _format_rule_line(item)
        if used + len(line) + 1 > char_limit:
            continue
        lines.append(line)
        used += len(line) + 1
        selected.append(str(item.get("id") or ""))
        selected_rules.append(item)
    if not lines:
        return ""
    _note_hits(request_id, selected)
    _note_applied(request_id, selected_rules)
    return header + "\n" + "\n".join(lines)


def forbidden_tables(
    rules: list[dict[str, Any]] | None,
    node: str = NODE_GEN_SQL,
) -> dict[str, dict[str, Any]]:
    """从纠错规则文本中解析明确禁止使用的数据表（表名 → 规则）。"""
    banned: dict[str, dict[str, Any]] = {}
    for rule in active_rules(rules, node):
        text = " ".join(
            str(rule.get(key) or "")
            for key in ("trigger", "wrong_behavior", "correct_behavior", "examples")
        )
        for match in _FORBIDDEN_TABLE_RE.finditer(text):
            name = match.group(1).lower()
            if name in _SQL_IDENTIFIER_STOPWORDS:
                continue
            banned.setdefault(name, rule)
    return banned


_SQL_FROM_JOIN_RE = re.compile(
    r"(?is)\b(?:from|join)\s+(?P<name>`?[a-zA-Z_][\w$]*`?(?:\s*\.\s*`?[a-zA-Z_][\w$]*`?)?)"
)


def _fallback_sql_table_names(sql: str) -> set[str]:
    cleaned = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    cleaned = re.sub(r"--[^\n]*", " ", cleaned)
    cleaned = re.sub(r"'(?:''|[^'])*'", "''", cleaned)
    names: set[str] = set()
    for match in _SQL_FROM_JOIN_RE.finditer(cleaned):
        raw_name = match.group("name").replace("`", "").strip()
        name = raw_name.split(".")[-1].strip().lower()
        if name:
            names.add(name)
    return names


def sql_table_names(sql: str) -> set[str]:
    """解析 SQL 中真实引用的物理表名（排除 CTE 名、列名、表别名与字符串）。"""
    text_sql = (sql or "").strip()
    if not text_sql:
        return set()
    try:
        import sqlglot
        from sqlglot import exp as sqlglot_exp
    except Exception:  # pragma: no cover - sqlglot 为既有依赖
        return _fallback_sql_table_names(text_sql)
    try:
        statements = [stmt for stmt in sqlglot.parse(text_sql, read="mysql") if stmt is not None]
    except Exception:
        return _fallback_sql_table_names(text_sql)
    names: set[str] = set()
    for statement in statements:
        cte_names = {
            str(cte.alias_or_name or "").lower()
            for cte in statement.find_all(sqlglot_exp.CTE)
            if cte.alias_or_name
        }
        for table in statement.find_all(sqlglot_exp.Table):
            name = str(table.name or "").lower()
            if not name or name in cte_names:
                continue
            names.add(name)
    return names


def sql_table_violations(
    sql: str,
    rules: list[dict[str, Any]] | None,
    node: str = NODE_GEN_SQL,
    *,
    tables: list[str] | None = None,
) -> list[dict[str, str]]:
    """检查 SQL 引用的物理表是否命中纠错规则禁表；别名/列名/字符串值不算引用。"""
    banned = forbidden_tables(rules, node)
    if not banned:
        return []
    referenced = {
        str(name or "").strip().lower()
        for name in (tables or [])
        if str(name or "").strip()
    }
    if not referenced:
        referenced = sql_table_names(sql)
    if not referenced:
        return []
    violations: list[dict[str, str]] = []
    for table, rule in banned.items():
        if table in referenced:
            violations.append(
                {
                    "table": table,
                    "correct_behavior": _clip(rule.get("correct_behavior"), 160),
                }
            )
    return violations


def sql_guard_message(violations: list[dict[str, str]]) -> str:
    if not violations:
        return ""
    parts: list[str] = []
    for item in violations:
        table = str(item.get("table") or "")
        correct = str(item.get("correct_behavior") or "").strip()
        detail = f"（规则：{correct}）" if correct else ""
        parts.append(f"不要使用表 {table}{detail}")
    return (
        "触发纠错规则："
        + "；".join(parts)
        + "。请改用符合规则的可用表重新生成 SQL，不得再次引用被禁止的表。"
    )


def _table_cells(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith("|"):
        raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    return [cell.strip() for cell in raw.split("|")]


def _is_table_separator(line: str) -> bool:
    if "|" not in line:
        return False
    cells = _table_cells(line)
    return len(cells) >= 2 and all(re.fullmatch(r":?-{2,}:?", cell or "") for cell in cells)


def _is_table_start(lines: list[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and "|" in lines[index]
        and bool(lines[index].strip())
        and _is_table_separator(lines[index + 1])
    )


def has_markdown_table(text: str) -> bool:
    lines = (text or "").splitlines()
    return any(_is_table_start(lines, index) for index in range(len(lines)))


def report_rule_violation(
    answer: str,
    rules: list[dict[str, Any]] | None,
    node: str = NODE_GEN_REPORT,
) -> str:
    """检查回答是否违反明确可判定的输出格式规则（目前覆盖“不要用表格”）。"""
    if not answer or not has_markdown_table(answer):
        return ""
    for rule in active_rules(rules, node):
        text = " ".join(
            str(rule.get(key) or "")
            for key in ("trigger", "wrong_behavior", "correct_behavior", "examples")
        )
        if _NO_TABLE_OUTPUT_RE.search(text):
            correct = _clip(rule.get("correct_behavior"), 80)
            return f"纠错规则要求“{correct}”，但回答中仍出现 Markdown 表格"
    return ""


def _strip_markdown_tables(text: str) -> str:
    lines = (text or "").splitlines()
    out: list[str] = []
    index = 0
    while index < len(lines):
        if not _is_table_start(lines, index):
            out.append(lines[index])
            index += 1
            continue
        headers = _table_cells(lines[index])
        index += 2
        emitted = False
        while index < len(lines) and lines[index].strip() and "|" in lines[index]:
            if _is_table_separator(lines[index]):
                index += 1
                continue
            cells = _table_cells(lines[index])
            parts: list[str] = []
            for column, cell in enumerate(cells):
                if not cell:
                    continue
                header = headers[column] if column < len(headers) else ""
                parts.append(f"{header}：{cell}" if header else cell)
            if parts:
                out.append("- " + "；".join(parts))
                emitted = True
            index += 1
        if not emitted:
            header_text = "；".join(cell for cell in headers if cell)
            if header_text:
                out.append(f"- {header_text}")
    return "\n".join(out)


def apply_report_rules(
    answer: str,
    rules: list[dict[str, Any]] | None,
    node: str = NODE_GEN_REPORT,
) -> str:
    """对明确违反输出格式规则的最终回答做确定性修正。"""
    if not answer or not report_rule_violation(answer, rules, node):
        return answer
    return _strip_markdown_tables(answer)


def _clean_behavior(value: str) -> str:
    text = str(value or "").strip(" ，,。；;：:")
    if len(text) > 2 and text.endswith("了"):
        text = text[:-1].strip(" ，,。；;：:")
    return text


def extract_rule(message: str) -> dict[str, str] | None:
    """从用户纠错表达中规则化抽取结构化规则；抽取不到明确正确做法时返回 None。"""
    raw = re.sub(r"\s+", " ", (message or "").strip())
    if len(raw) < 6 or len(raw) > 800 or memory_store.is_sensitive(raw):
        return None
    if not _STRONG_CORRECTION_RE.search(raw):
        return None
    # 普通问句/咨询/选择句（“这个指标应该怎么算”“应该看哪张表”“用 A 还是 B”）不是纠错表达，
    # 除非同时包含明确的“此前做错了”信号，否则不自动沉淀。
    if _QUESTION_OR_CHOICE_RE.search(raw) and not _ERROR_SIGNAL_RE.search(raw):
        return None

    wrong = ""
    correct = ""
    m_prefer = _PREFER_NOT_RE.search(raw)
    if m_prefer:
        correct = m_prefer.group(1).strip(" ，,。；;：:")
        wrong = _clean_behavior(m_prefer.group(2))
    if not correct:
        m_dont = _DONT_X_DO_Y_RE.search(raw)
        if m_dont:
            wrong = _clean_behavior(m_dont.group(1))
            correct = (m_dont.group(2) or "").strip(" ，,。；;：:")
    m_not = _NOT_PATTERN_RE.search(raw)
    if not correct and m_not:
        wrong = m_not.group(1).strip(" ，,。；;：:")
        correct = m_not.group(2).strip(" ，,。；;：:")
    if not correct:
        m_should = _SHOULD_PATTERN_RE.search(raw)
        if m_should:
            correct = (m_should.group(0) or "").strip(" ，,。；;：:")
            before = raw[: m_should.start()].strip(" ，,。；;：:")
            if before and re.search(r"(错|不对|不是|别|不要|反了|搞反|刚才|之前)", before):
                wrong = before[-140:]
    if not correct:
        m_after = _AFTER_PATTERN_RE.search(raw)
        if m_after:
            correct = (m_after.group(0) or "").strip(" ，,。；;：:")
            before = raw[: m_after.start()].strip(" ，,。；;：:")
            if before and re.search(r"(错|不对|不是|别|不要|反了|搞反|刚才|之前)", before):
                wrong = before[-140:]
    if not correct:
        m_no_more = _NO_MORE_PATTERN_RE.search(raw)
        if m_no_more:
            correct = (m_no_more.group(0) or "").strip(" ，,。；;：:")
            before = raw[: m_no_more.start()].strip(" ，,。；;：:")
            if before and re.search(r"(错|不对|不是|别|不要|反了|搞反|刚才|之前)", before):
                wrong = before[-140:]
    if not correct:
        m_but = _BUT_PATTERN_RE.search(raw)
        if m_but:
            correct = (m_but.group(0) or "").strip(" ，,。；;：:")
            before = raw[: m_but.start()].strip(" ，,。；;：:")
            if before and re.search(r"(错|不对|不是|别|不要|反了|搞反|刚才|之前)", before):
                wrong = before[-140:]
    if not correct:
        m_change = _CHANGE_PATTERN_RE.search(raw)
        if m_change:
            correct = (m_change.group(0) or "").strip(" ，,。；;：:")
            before = raw[: m_change.start()].strip(" ，,。；;：:")
            if before and re.search(r"(错|不对|不是|别|不要|反了|搞反|刚才|之前)", before):
                wrong = before[-140:]
    if not correct:
        m_memorize = _MEMORIZE_PATTERN_RE.search(raw)
        if m_memorize:
            correct = (m_memorize.group(1) or "").strip(" ，,。；;：:")
    if not correct:
        m_misreport = _MISREPORT_PATTERN_RE.search(raw)
        if m_misreport:
            expected = m_misreport.group(1).strip(" ，,。；;：:")
            misreported = m_misreport.group(2).strip(" ，,。；;：:")
            if expected and misreported:
                wrong = f"把「{expected}」说成/写成「{misreported}」"
                correct = f"应按「{expected}」处理，不要写成「{misreported}」"
    if not correct:
        return None
    if not wrong:
        m_wrong = _NOT_WRONG_RE.search(raw)
        if m_wrong:
            wrong = m_wrong.group(1).strip(" ，,。；;：:")
    if not wrong or _text_key(wrong) in {_text_key(item) for item in _GENERIC_WRONG}:
        wrong = "此前回答/执行未遵守正确做法"
    if len(correct) < 2:
        return None

    # 场景触发词：优先用带“错了/不对”的背景句，其次取纠错指令前的上下文，最后退回原句摘要。
    trigger = ""
    sentences = [part.strip(" ，,。；;：:") for part in _SENTENCE_SPLIT_RE.split(raw) if part.strip()]
    first_sentence = sentences[0] if sentences else raw
    if re.search(r"(错了|不对|写错|说错|弄错|搞错|算错|理解错|记错)", first_sentence):
        trigger = first_sentence[:120]
    if not trigger:
        cue = re.search(
            r"(以后|今后|下次|往后|不是|应该|不要再|别再|记住|记一下|纠正|更正)",
            raw,
        )
        prefix = raw[: cue.start()].strip(" ，,。；;：:") if cue else ""
        trigger = prefix[:120] if len(prefix) >= 4 else raw[:120]
    if not trigger:
        trigger = correct[:120]
    node = _infer_node(raw)
    return {
        "trigger": _clip(trigger, _MAX_TRIGGER),
        "wrong_behavior": _clip(wrong, _MAX_WRONG),
        "correct_behavior": _clip(correct, _MAX_CORRECT),
        "examples": _clip(raw, _MAX_EXAMPLES),
        "target_node": node,
    }


def _infer_node(text: str) -> str:
    if _CONFIG_HINT_RE.search(text):
        return NODE_CONFIG_ANSWER
    if _UNDERSTAND_HINT_RE.search(text):
        return NODE_UNDERSTAND
    if _SQL_HINT_RE.search(text):
        return NODE_GEN_SQL
    if _REPORT_HINT_RE.search(text):
        return NODE_GEN_REPORT
    return NODE_ALL


def remember_turn(
    user_id: str,
    question: str,
    answer: str = "",
    *,
    session_id: str = "",
    request_id: str = "",
) -> dict[str, Any] | None:
    """回答完成后从用户本轮输入中自动抽取纠错规则。"""
    if not bool(_setting("corrections_enabled", True)):
        return None
    uid = normalize_user_id(user_id)
    if not uid:
        return None
    extracted = extract_rule(question)
    if not extracted:
        return None
    return create_rule(
        uid,
        **extracted,
        source="auto",
        source_session_id=session_id,
        source_request_id=request_id,
    )


def preview_turn_rule(user_id: str, question: str) -> dict[str, Any] | None:
    """同步预览本轮会自动沉淀的纠错规则（仅做轻量抽取，供响应提示用户）。"""
    if not bool(_setting("corrections_enabled", True)) or not normalize_user_id(user_id):
        return None
    extracted = extract_rule(question)
    if not extracted:
        return None
    node = normalize_target_node(extracted.get("target_node"))
    return {
        "trigger": extracted.get("trigger", ""),
        "correct_behavior": extracted.get("correct_behavior", ""),
        "target_node": node,
        "target_node_label": NODE_LABELS.get(node, NODE_LABELS[NODE_ALL]),
    }


def remember_turn_async(
    user_id: str,
    question: str,
    answer: str = "",
    *,
    session_id: str = "",
    request_id: str = "",
) -> None:
    """后台沉淀纠错规则，不阻塞当前回答。"""
    if not bool(_setting("corrections_enabled", True)) or not normalize_user_id(user_id):
        return

    def worker() -> None:
        try:
            remember_turn(
                user_id,
                question,
                answer,
                session_id=session_id,
                request_id=request_id,
            )
        except Exception as exc:  # noqa: BLE001 - 纠错沉淀失败不影响主链路
            logger.warning("纠错规则后台写入失败：%s", exc)

    threading.Thread(target=worker, daemon=True, name="correction-write").start()


def clear() -> None:
    """测试隔离：清空进程内降级存储与命中缓冲，不触碰 MySQL。"""
    with _fallback_lock:
        _fallback.clear()
    with _hit_lock:
        _hit_buffer.clear()
        _applied_buffer.clear()
