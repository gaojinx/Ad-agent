"""用户积分（AI token 额度）：余额、流水、分配、预扣与结算。

计费口径（对用户展示的统一换算）：
- 1 积分 = 10,000 tokens，即 100 万 token = 100 积分；
- 余额以 tokens 为最小单位整数存储，前端按「积分」展示；
- 新用户注册赠送注册积分（默认 10 积分 = 100,000 tokens，可用 AUTH_REGISTER_BONUS_CREDITS 调整）；
- 只有超级管理员可以给用户分配 / 扣回积分；
- 每轮 AI 开工前按「单轮预算 = 基数 × 思考倍率 × 当前模型权重」原子预扣（冻结），结束时按实际 usage
  结算（``settle_turn``），多退少补；流程异常中断则 ``release_turn`` 全额退回。
  预扣预算同时作为本轮 LLM 预算闸门（llm_budget），按剩余额度截断每次调用的 max_tokens；
  低余额时按余额截断仍可继续对话（低于最小可用额度时直接拒绝），杜绝超额白用；
- 流水只记「实际扣减」的金额，普通账号余额封底到 0，不会出现负数，也不会出现流水与余额对不上的情况；
- 模型配置支持 ``credit_weight`` 计费权重（默认 1.0）：高成本模型按倍数折算消耗额度；
- 流水记录 model / prompt_tokens / completion_tokens / weight，支持按模型维度做月度汇总；
- 结算失败会重试并写入待结算队列（MySQL ``app_credit_pending``，request_id 幂等；
  DB 不可用时退回本地 ``logs/credit_pending.jsonl`` 应急，恢复后自动迁回），后续自动补扣，不再静默丢失；
- 超级管理员不限额度、不拦截，但仍照常写入流水与累计用量；未启用账号体系的单机模式不记账。

存储优先 MySQL（``app_user_credit`` 余额表 + ``app_credit_log`` 流水表 +
``app_credit_hold`` 预扣表 + ``app_credit_pending`` 待结算表）；数据库不可用时默认抛
``CreditStorageError``（接口 503），只有显式开启 ``CREDIT_MEMORY_FALLBACK=true``（仅测试/单机模式）
才降级为进程内存储，避免多 worker/容器账实分裂。已结算/已释放的 hold 记录按保留天数定期清理。
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.config import BASE_DIR, get_settings
from app.core import db

logger = logging.getLogger("ad_agent.credits")

TOKENS_PER_CREDIT = 10_000
REGISTER_BONUS_CREDITS = 10.0
# 单次分配上限（积分），防止手滑多打几个 0
MAX_GRANT_CREDITS = 1_000_000.0
DEFAULT_TURN_RESERVE_TOKENS = 20_000
MIN_TURN_BUDGET_TOKENS = 200
MIN_CREDIT_WEIGHT = 0.1
MAX_CREDIT_WEIGHT = 20.0
PENDING_FILE_NAME = "credit_pending.jsonl"
HOLD_CLEANUP_INTERVAL_SEC = 3600.0

_BALANCE_TABLE = "app_user_credit"
_LOG_TABLE = "app_credit_log"
_HOLD_TABLE = "app_credit_hold"
_PENDING_TABLE = "app_credit_pending"

_KINDS = {"register", "grant", "deduct"}

_ensured = False
_ensure_lock = threading.Lock()

_mem_lock = threading.RLock()
# user_id -> {"balance_tokens": int, "total_granted_tokens": int, "total_used_tokens": int}
_mem_balances: dict[str, dict[str, int]] = {}
# 最新流水追加在末尾；读取时倒序
_mem_logs: list[dict[str, Any]] = []
# hold_id -> {"id", "user_id", "request_id", "reserved_tokens", "status", "created_at"}
_mem_holds: dict[str, dict[str, Any]] = {}
_pending_lock = threading.Lock()
_last_hold_cleanup = 0.0


class InsufficientCreditsError(RuntimeError):
    """积分余额不足，不能再调用 AI。"""

    def __init__(self, message: str = "积分不足，请联系超级管理员分配积分", user_id: str = "") -> None:
        super().__init__(message)
        self.user_id = user_id


class CreditStorageError(RuntimeError):
    """积分存储（数据库）异常：不再静默降级进程内存，交由上层重试或提示。"""

    def __init__(self, message: str = "积分服务暂不可用，请稍后重试") -> None:
        super().__init__(message)


# ---------------------------------------------------------------- 换算与配置
def credits_from_tokens(tokens: int | float | None) -> float:
    """tokens → 积分（保留 4 位小数，避免 0.0001 级误差）。"""
    value = int(tokens or 0)
    return round(value / TOKENS_PER_CREDIT, 4)


def tokens_from_credits(credits: int | float | None) -> int:
    """积分 → tokens（取整到 1 token）。"""
    try:
        return int(round(float(credits or 0) * TOKENS_PER_CREDIT))
    except (TypeError, ValueError):
        return 0


def register_bonus_credits() -> float:
    """注册赠送积分（可配置，0 表示不赠送）。"""
    try:
        raw = getattr(get_settings(), "auth_register_bonus_credits", REGISTER_BONUS_CREDITS)
        value = round(float(raw), 4)
    except (TypeError, ValueError):
        value = REGISTER_BONUS_CREDITS
    return max(0.0, min(value, MAX_GRANT_CREDITS))


def turn_reserve_tokens() -> int:
    """单轮对话开工前预扣的 token 预算基数（配置值）。"""
    try:
        value = int(getattr(get_settings(), "credit_turn_reserve_tokens", DEFAULT_TURN_RESERVE_TOKENS))
    except (TypeError, ValueError):
        value = DEFAULT_TURN_RESERVE_TOKENS
    return max(1, value)


def storage_fallback_allowed() -> bool:
    """是否允许 DB 不可用时降级进程内存：仅测试 / 显式单机模式（默认 false）。"""
    try:
        return bool(getattr(get_settings(), "credit_memory_fallback", False))
    except Exception:  # noqa: BLE001
        return False


def active_model_credit_weight() -> float:
    """当前激活模型的计费权重；未配置多模型时按 1.0。"""
    try:
        from app.config import active_model_profile

        profile = active_model_profile(get_settings())
        if not profile:
            return 1.0
        return clamp_credit_weight(profile.get("credit_weight"))
    except Exception:  # noqa: BLE001
        return 1.0


def turn_budget_tokens(tokens: int | None = None, thinking_mode: str = "") -> int:
    """估算单轮可用预算（计费 tokens）：基数 × 思考模式倍率 × 当前模型权重。

    - fast：1.0 倍；auto：1.5 倍（可能触发深度思考）；deep：2.0 倍；
    - 显式传入 tokens 时直接按传入值（测试/调用方自定义预算）。
    """
    if tokens is not None:
        return max(1, int(tokens))
    base = turn_reserve_tokens()
    mode = str(thinking_mode or "").strip().lower()
    factor = 2.0 if mode == "deep" else (1.5 if mode == "auto" else 1.0)
    weight = active_model_credit_weight()
    return max(1, int(round(base * factor * weight)))


def clamp_credit_weight(value: Any) -> float:
    """模型计费权重：1.0 表示按原始 tokens 计费，2.0 表示同样 tokens 扣 2 倍额度。"""
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return 1.0
    if weight != weight:  # NaN
        return 1.0
    return round(max(MIN_CREDIT_WEIGHT, min(weight, MAX_CREDIT_WEIGHT)), 2)


def model_credit_weight(profile_name: str = "", model_id: str = "") -> float:
    """按模型配置名（优先）或模型 ID 查计费权重；查不到按 1.0 计。"""
    name = str(profile_name or "").strip()
    mid = str(model_id or "").strip()
    if not name and not mid:
        return 1.0
    try:
        from app.config import model_profiles

        settings = get_settings()
        profiles = model_profiles(settings)
    except Exception:  # noqa: BLE001
        return 1.0
    if name:
        for item in profiles:
            if str(item.get("name") or "") == name:
                return clamp_credit_weight(item.get("credit_weight"))
    if mid:
        for item in profiles:
            if str(item.get("model") or "") == mid:
                return clamp_credit_weight(item.get("credit_weight"))
    return 1.0


def _clean_note(note: str | None) -> str:
    return str(note or "").strip()[:255]


def _deduct_note(used: int, charged: int, note: str = "") -> str:
    base = _clean_note(note) or f"AI 对话消耗 {used:,} tokens"
    if charged < used:
        base = _clean_note(
            f"{base}（余额不足，实扣 {charged:,} tokens，未计 {used - charged:,} tokens）"
        )
    return base


# ---------------------------------------------------------------- 存储
def _ro_engine():
    return db.get_read_engine()


def _rw_engine():
    return db.get_rw_engine()


def _column_exists(conn: Any, table: str, column: str) -> bool:
    try:
        count = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = :t AND column_name = :c"
            ),
            {"t": table, "c": column},
        ).scalar()
        return bool(count)
    except Exception:  # noqa: BLE001
        return False


def _ensure_log_columns(conn: Any) -> None:
    """兼容旧库：给 app_credit_log 补齐模型、prompt/completion、权重列。"""
    additions = (
        ("model", "VARCHAR(128) NOT NULL DEFAULT ''"),
        ("prompt_tokens", "BIGINT NOT NULL DEFAULT 0"),
        ("completion_tokens", "BIGINT NOT NULL DEFAULT 0"),
        ("weight", "DOUBLE NOT NULL DEFAULT 0"),
    )
    for column, ddl in additions:
        if not _column_exists(conn, _LOG_TABLE, column):
            try:
                conn.execute(text(f"ALTER TABLE {_LOG_TABLE} ADD COLUMN {column} {ddl}"))
            except Exception as exc:  # noqa: BLE001
                # 并发启动可能别的 worker 已加过：再确认一次，不存在才抛
                if not _column_exists(conn, _LOG_TABLE, column):
                    raise RuntimeError(f"补列失败 {_LOG_TABLE}.{column}: {exc}") from exc


def ensure_schema() -> bool:
    """懒建表；DB 不可用时默认抛 CreditStorageError（503），仅显式允许降级时走内存。"""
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
                        f"CREATE TABLE IF NOT EXISTS {_BALANCE_TABLE} ("
                        "user_id VARCHAR(40) PRIMARY KEY, "
                        "balance_tokens BIGINT NOT NULL DEFAULT 0, "
                        "total_granted_tokens BIGINT NOT NULL DEFAULT 0, "
                        "total_used_tokens BIGINT NOT NULL DEFAULT 0, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP)"
                    )
                )
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_LOG_TABLE} ("
                        "id VARCHAR(40) PRIMARY KEY, "
                        "user_id VARCHAR(40) NOT NULL, "
                        "kind VARCHAR(16) NOT NULL, "
                        "delta_tokens BIGINT NOT NULL, "
                        "balance_after BIGINT NOT NULL, "
                        "operator_id VARCHAR(40) NOT NULL DEFAULT '', "
                        "operator_name VARCHAR(64) NOT NULL DEFAULT '', "
                        "note VARCHAR(255) NOT NULL DEFAULT '', "
                        "request_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "model VARCHAR(128) NOT NULL DEFAULT '', "
                        "prompt_tokens BIGINT NOT NULL DEFAULT 0, "
                        "completion_tokens BIGINT NOT NULL DEFAULT 0, "
                        "weight DOUBLE NOT NULL DEFAULT 0, "
                        "KEY idx_credit_log_user (user_id, created_at))"
                    )
                )
                _ensure_log_columns(conn)
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_HOLD_TABLE} ("
                        "id VARCHAR(40) PRIMARY KEY, "
                        "user_id VARCHAR(40) NOT NULL, "
                        "request_id VARCHAR(64) NOT NULL DEFAULT '', "
                        "reserved_tokens BIGINT NOT NULL DEFAULT 0, "
                        "status VARCHAR(16) NOT NULL DEFAULT 'held', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP, "
                        "KEY idx_credit_hold_user (user_id, status), "
                        "KEY idx_credit_hold_req (user_id, request_id, status))"
                    )
                )
                conn.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {_PENDING_TABLE} ("
                        "request_id VARCHAR(64) PRIMARY KEY, "
                        "user_id VARCHAR(40) NOT NULL, "
                        "tokens BIGINT NOT NULL DEFAULT 0, "
                        "note VARCHAR(255) NOT NULL DEFAULT '', "
                        "model VARCHAR(128) NOT NULL DEFAULT '', "
                        "prompt_tokens BIGINT NOT NULL DEFAULT 0, "
                        "completion_tokens BIGINT NOT NULL DEFAULT 0, "
                        "weight DOUBLE NOT NULL DEFAULT 0, "
                        "status VARCHAR(16) NOT NULL DEFAULT 'pending', "
                        "attempts INT NOT NULL DEFAULT 0, "
                        "last_error VARCHAR(255) NOT NULL DEFAULT '', "
                        "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                        "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                        "ON UPDATE CURRENT_TIMESTAMP, "
                        "KEY idx_credit_pending_status (status, created_at))"
                    )
                )
            _ensured = True
        except Exception as exc:  # noqa: BLE001
            if storage_fallback_allowed():
                # 仅测试或显式单机模式允许：本进程内存记账
                logger.warning("积分表初始化失败，已按配置降级为进程内存：%s", exc)
                return _ensured
            logger.error("积分表初始化失败（生产模式禁止内存降级）：%s", exc)
            raise CreditStorageError() from exc
        return _ensured


def _mem_account(user_id: str) -> dict[str, int]:
    with _mem_lock:
        item = _mem_balances.get(user_id)
        if item is None:
            item = {"balance_tokens": 0, "total_granted_tokens": 0, "total_used_tokens": 0}
            _mem_balances[user_id] = item
        return item


def _sort_time() -> datetime:
    return datetime.now()


def _log_public(row: dict[str, Any]) -> dict[str, Any]:
    delta_tokens = int(row.get("delta_tokens") or 0)
    balance_after = int(row.get("balance_after") or 0)
    created = row.get("created_at")
    if isinstance(created, datetime):
        created_text = created.isoformat(sep=" ", timespec="seconds")
    else:
        created_text = str(created or "")
    return {
        "id": str(row.get("id") or ""),
        "user_id": str(row.get("user_id") or ""),
        "kind": str(row.get("kind") or ""),
        "delta_tokens": delta_tokens,
        "delta_credits": credits_from_tokens(delta_tokens),
        "balance_after": balance_after,
        "balance_after_credits": credits_from_tokens(balance_after),
        "operator_id": str(row.get("operator_id") or ""),
        "operator_name": str(row.get("operator_name") or ""),
        "note": str(row.get("note") or ""),
        "request_id": str(row.get("request_id") or ""),
        "created_at": created_text,
        "model": str(row.get("model") or ""),
        "prompt_tokens": int(row.get("prompt_tokens") or 0),
        "completion_tokens": int(row.get("completion_tokens") or 0),
        "weight": float(row.get("weight") or 0),
    }


def get_account(user_id: str) -> dict[str, int]:
    """账户余额（tokens 口径）；无记录视为 0。"""
    uid = (user_id or "").strip()
    if not uid:
        return {"balance_tokens": 0, "total_granted_tokens": 0, "total_used_tokens": 0}
    if ensure_schema():
        try:
            with _ro_engine().connect() as conn:
                row = (
                    conn.execute(
                        text(
                            f"SELECT balance_tokens, total_granted_tokens, total_used_tokens "
                            f"FROM {_BALANCE_TABLE} WHERE user_id = :uid"
                        ),
                        {"uid": uid},
                    )
                    .mappings()
                    .first()
                )
        except Exception as exc:
            logger.error("积分余额查询失败 user=%s：%s", uid, exc)
            raise CreditStorageError() from exc
        if row is None:
            return {"balance_tokens": 0, "total_granted_tokens": 0, "total_used_tokens": 0}
        return {
            "balance_tokens": int(row.get("balance_tokens") or 0),
            "total_granted_tokens": int(row.get("total_granted_tokens") or 0),
            "total_used_tokens": int(row.get("total_used_tokens") or 0),
        }
    with _mem_lock:
        item = _mem_balances.get(uid)
        return dict(item) if item else {"balance_tokens": 0, "total_granted_tokens": 0, "total_used_tokens": 0}


def billing_mode(user_id: str) -> str:
    """计费模式：
    - free：单机模式 / local 等不纳入记账的主体，直接跳过；
    - unlimited：超级管理员，不限额度、不拦截，但仍照常写流水与累计用量；
    - metered：普通用户与管理员，预扣 + 结算，余额为 0 拦截。
    """
    if not user_id or user_id == "local":
        return "free"
    try:
        from app.config import get_settings

        if not get_settings().auth_enabled:
            return "free"
    except Exception:
        return "free"
    try:
        from app.core import auth

        user = auth.get_user(user_id)
    except Exception:
        return "metered"
    if user is None:
        # local 模式或历史匿名数据：不纳入扣费
        return "free" if user_id == "local" else "metered"
    if user.role == "super_admin":
        return "unlimited"
    return "metered"


def is_exempt(user_id: str) -> bool:
    """不需要积分额度约束的主体：单机模式、超级管理员、非账号体系主体。"""
    return billing_mode(user_id) in {"free", "unlimited"}


def is_unlimited(user_id: str) -> bool:
    """超级管理员：不受额度拦截，但用量照常记账。"""
    return billing_mode(user_id) == "unlimited"


def balance_info(user_id: str) -> dict[str, Any]:
    account = get_account(user_id)
    tokens = account["balance_tokens"]
    mode = billing_mode(user_id)
    try:
        threshold_credits = float(
            getattr(get_settings(), "credit_low_balance_threshold_credits", 2.0) or 0
        )
    except (TypeError, ValueError):
        threshold_credits = 2.0
    threshold_tokens = int(round(max(0.0, threshold_credits) * TOKENS_PER_CREDIT))
    return {
        "user_id": user_id,
        "tokens_per_credit": TOKENS_PER_CREDIT,
        "balance_tokens": tokens,
        "credits": credits_from_tokens(tokens),
        "total_granted_credits": credits_from_tokens(account["total_granted_tokens"]),
        "total_used_credits": credits_from_tokens(account["total_used_tokens"]),
        "exempt": mode in {"free", "unlimited"},
        "unlimited": mode == "unlimited",
        "low_balance": mode == "metered" and tokens <= threshold_tokens,
        "low_balance_threshold_credits": round(max(0.0, threshold_credits), 4),
    }


# ---------------------------------------------------------------- 分配（仅超管调用）
def grant(
    user_id: str,
    credits: float,
    *,
    operator_id: str = "",
    operator_name: str = "",
    note: str = "",
    kind: str = "grant",
) -> dict[str, Any]:
    """给用户分配（正数）或扣回（负数）积分；返回最新余额与流水。"""
    uid = (user_id or "").strip()
    if not uid:
        raise ValueError("用户不存在")
    try:
        amount = round(float(credits), 4)
    except (TypeError, ValueError) as exc:
        raise ValueError("积分数量不合法") from exc
    if amount == 0:
        raise ValueError("积分数量不能为 0")
    if abs(amount) > MAX_GRANT_CREDITS:
        raise ValueError(f"单次分配不能超过 {int(MAX_GRANT_CREDITS)} 积分")
    delta = tokens_from_credits(amount)
    if delta == 0:
        raise ValueError("积分数量过小（最小 0.0001 积分）")
    log_kind = kind if kind in _KINDS else "grant"
    clean_note = _clean_note(note) or ("超级管理员分配积分" if amount > 0 else "超级管理员扣回积分")
    log_id = f"cl_{secrets.token_hex(10)}"

    if ensure_schema():
        try:
            with _rw_engine().begin() as conn:
                if delta > 0:
                    conn.execute(
                        text(
                            f"INSERT INTO {_BALANCE_TABLE} "
                            "(user_id, balance_tokens, total_granted_tokens, total_used_tokens) "
                            "VALUES (:uid, :delta, :delta, 0) "
                            "ON DUPLICATE KEY UPDATE balance_tokens = balance_tokens + :delta, "
                            "total_granted_tokens = total_granted_tokens + :delta"
                        ),
                        {"uid": uid, "delta": delta},
                    )
                    real_delta = delta
                else:
                    row = (
                        conn.execute(
                            text(
                                f"SELECT balance_tokens FROM {_BALANCE_TABLE} "
                                "WHERE user_id = :uid FOR UPDATE"
                            ),
                            {"uid": uid},
                        )
                        .mappings()
                        .first()
                    )
                    current = int(row.get("balance_tokens") or 0) if row else 0
                    if current <= 0:
                        raise ValueError("该用户当前积分为 0，无法扣减")
                    # 扣回不超过现有余额，余额不会被扣成负数
                    real_delta = -min(current, -delta)
                    conn.execute(
                        text(
                            f"UPDATE {_BALANCE_TABLE} SET balance_tokens = balance_tokens + :delta, "
                            "total_granted_tokens = GREATEST(total_granted_tokens + :delta, 0) "
                            "WHERE user_id = :uid"
                        ),
                        {"uid": uid, "delta": real_delta},
                    )
                balance_after = int(
                    conn.execute(
                        text(f"SELECT balance_tokens FROM {_BALANCE_TABLE} WHERE user_id = :uid"),
                        {"uid": uid},
                    ).scalar()
                    or 0
                )
                conn.execute(
                    text(
                        f"INSERT INTO {_LOG_TABLE} "
                        "(id, user_id, kind, delta_tokens, balance_after, operator_id, operator_name, note, request_id) "
                        "VALUES (:id, :uid, :kind, :delta, :balance_after, :operator_id, :operator_name, :note, '')"
                    ),
                    {
                        "id": log_id,
                        "uid": uid,
                        "kind": log_kind,
                        "delta": real_delta,
                        "balance_after": balance_after,
                        "operator_id": str(operator_id or "")[:40],
                        "operator_name": str(operator_name or "")[:64],
                        "note": clean_note,
                    },
                )
            return {
                "user_id": uid,
                "balance_tokens": balance_after,
                "credits": credits_from_tokens(balance_after),
                "delta_credits": credits_from_tokens(real_delta),
                "log": _log_public(
                    {
                        "id": log_id,
                        "user_id": uid,
                        "kind": log_kind,
                        "delta_tokens": real_delta,
                        "balance_after": balance_after,
                        "operator_id": operator_id,
                        "operator_name": operator_name,
                        "note": clean_note,
                        "request_id": "",
                        "created_at": _sort_time(),
                    }
                ),
            }
        except ValueError:
            raise
        except Exception as exc:
            logger.error("积分分配写库失败 user=%s：%s", uid, exc)
            raise CreditStorageError("积分服务暂不可用，积分未变动，请稍后重试") from exc

    with _mem_lock:
        account = _mem_account(uid)
        if delta > 0:
            real_delta = delta
            account["balance_tokens"] += delta
            account["total_granted_tokens"] += delta
        else:
            current = account["balance_tokens"]
            if current <= 0:
                raise ValueError("该用户当前积分为 0，无法扣减")
            real_delta = -min(current, -delta)
            account["balance_tokens"] += real_delta
            account["total_granted_tokens"] = max(0, account["total_granted_tokens"] + real_delta)
        balance_after = account["balance_tokens"]
        record = {
            "id": log_id,
            "user_id": uid,
            "kind": log_kind,
            "delta_tokens": real_delta,
            "balance_after": balance_after,
            "operator_id": str(operator_id or "")[:40],
            "operator_name": str(operator_name or "")[:64],
            "note": clean_note,
            "request_id": "",
            "created_at": _sort_time(),
        }
        _mem_logs.append(record)
        del _mem_logs[:-5000]
    return {
        "user_id": uid,
        "balance_tokens": balance_after,
        "credits": credits_from_tokens(balance_after),
        "delta_credits": credits_from_tokens(real_delta),
        "log": _log_public(record),
    }


# ---------------------------------------------------------------- 使用前校验、预扣、结算
def ensure_can_use(user_id: str) -> None:
    """可用余额 > 0 才允许调用 AI，否则抛 InsufficientCreditsError。"""
    if is_exempt(user_id):
        return
    if get_account(user_id)["balance_tokens"] <= 0:
        raise InsufficientCreditsError(user_id=user_id)


def _charge_row(
    conn: Any,
    uid: str,
    used: int,
    request_id: str,
    note: str,
    *,
    reserved: int = 0,
    hold_id: str = "",
    unlimited: bool = False,
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    weight: float = 0.0,
) -> dict[str, Any]:
    """在已开启的事务里完成结算。

    普通账号：可用余额 = 当前余额 + 本单预扣额度，扣减封底到 0；
    unlimited（超级管理员）：不限额度，允许余额为负，按实际用量全额记账。
    """
    row = (
        conn.execute(
            text(f"SELECT balance_tokens FROM {_BALANCE_TABLE} WHERE user_id = :uid FOR UPDATE"),
            {"uid": uid},
        )
        .mappings()
        .first()
    )
    current = int(row.get("balance_tokens") or 0) if row else 0
    total_available = current + reserved
    if unlimited:
        charged = used if used > 0 else 0
    else:
        charged = min(used, total_available) if used > 0 else 0
    balance_after = total_available - charged
    if row is None:
        conn.execute(
            text(
                f"INSERT INTO {_BALANCE_TABLE} "
                "(user_id, balance_tokens, total_granted_tokens, total_used_tokens) "
                "VALUES (:uid, :bal, 0, :used)"
            ),
            {"uid": uid, "bal": balance_after, "used": charged},
        )
    else:
        conn.execute(
            text(
                f"UPDATE {_BALANCE_TABLE} SET balance_tokens = :bal, "
                "total_used_tokens = total_used_tokens + :used WHERE user_id = :uid"
            ),
            {"bal": balance_after, "used": charged, "uid": uid},
        )
    if hold_id:
        conn.execute(
            text(f"UPDATE {_HOLD_TABLE} SET status = 'settled' WHERE id = :id"),
            {"id": hold_id},
        )
    if charged > 0:
        conn.execute(
            text(
                f"INSERT INTO {_LOG_TABLE} "
                "(id, user_id, kind, delta_tokens, balance_after, operator_id, operator_name, note, "
                "request_id, model, prompt_tokens, completion_tokens, weight) "
                "VALUES (:id, :uid, 'deduct', :delta, :balance_after, '', '', :note, :request_id, "
                ":model, :prompt_tokens, :completion_tokens, :weight)"
            ),
            {
                "id": f"cl_{secrets.token_hex(10)}",
                "uid": uid,
                "delta": -charged,
                "balance_after": balance_after,
                "note": _deduct_note(used, charged, note),
                "request_id": str(request_id or "")[:64],
                "model": str(model or "")[:128],
                "prompt_tokens": max(0, int(prompt_tokens or 0)),
                "completion_tokens": max(0, int(completion_tokens or 0)),
                "weight": round(max(0.0, float(weight or 0)), 4),
            },
        )
    return {
        "charged_tokens": charged,
        "charged_credits": credits_from_tokens(charged),
        "used_tokens": used,
        "unbilled_tokens": 0 if unlimited else max(0, used - charged),
        "balance_tokens": balance_after,
        "credits": credits_from_tokens(balance_after),
        "exempt": unlimited,
        "unlimited": unlimited,
    }


def _mem_charge_locked(
    uid: str,
    used: int,
    request_id: str,
    note: str,
    *,
    reserved: int = 0,
    hold_id: str = "",
    unlimited: bool = False,
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    weight: float = 0.0,
) -> dict[str, Any]:
    account = _mem_account(uid)
    current = account["balance_tokens"]
    total_available = current + reserved
    if unlimited:
        charged = used if used > 0 else 0
    else:
        charged = min(used, total_available) if used > 0 else 0
    balance_after = total_available - charged
    account["balance_tokens"] = balance_after
    account["total_used_tokens"] += charged
    if hold_id:
        hold = _mem_holds.get(hold_id)
        if hold is not None:
            hold["status"] = "settled"
            hold["updated_at"] = _sort_time()
    if charged > 0:
        _mem_logs.append(
            {
                "id": f"cl_{secrets.token_hex(10)}",
                "user_id": uid,
                "kind": "deduct",
                "delta_tokens": -charged,
                "balance_after": balance_after,
                "operator_id": "",
                "operator_name": "",
                "note": _deduct_note(used, charged, note),
                "request_id": str(request_id or "")[:64],
                "created_at": _sort_time(),
                "model": str(model or "")[:128],
                "prompt_tokens": max(0, int(prompt_tokens or 0)),
                "completion_tokens": max(0, int(completion_tokens or 0)),
                "weight": round(max(0.0, float(weight or 0)), 4),
            }
        )
        del _mem_logs[:-5000]
    return {
        "charged_tokens": charged,
        "charged_credits": credits_from_tokens(charged),
        "used_tokens": used,
        "unbilled_tokens": 0 if unlimited else max(0, used - charged),
        "balance_tokens": balance_after,
        "credits": credits_from_tokens(balance_after),
        "exempt": unlimited,
        "unlimited": unlimited,
    }


def reserve_turn(
    user_id: str,
    request_id: str = "",
    tokens: int | None = None,
    *,
    thinking_mode: str = "",
) -> dict[str, Any]:
    """开工前按单轮预算预扣（冻结）额度：余额为 0/不足以发起一次调用直接拒绝。

    - ``budget_tokens`` 返回本轮最多可计费的 tokens（= 实际冻结额），
      调用方据此通过 llm_budget 截断每次 LLM 的 max_tokens，避免超额白用；
    - 余额高于单轮预算时只冻结预算上限；余额不足时按余额截断并可继续使用。
    """
    uid = (user_id or "").strip()
    rid = str(request_id or "")[:64]
    mode = billing_mode(uid)
    if not uid or mode in {"free", "unlimited"}:
        # 超级管理员不冻结余额，结算时直接按实际用量记账（允许余额为负）
        return {
            "hold_id": "",
            "user_id": uid,
            "request_id": rid,
            "reserved_tokens": 0,
            "reserved_credits": 0.0,
            "budget_tokens": 0,
            "budget_credits": 0.0,
            "exempt": True,
            "unlimited": mode == "unlimited",
        }
    _flush_pending_safely()
    _maybe_cleanup_holds()
    requested = turn_budget_tokens(tokens, thinking_mode)
    requested = max(1, requested)
    hold_id = f"ch_{secrets.token_hex(10)}"
    if ensure_schema():
        try:
            with _rw_engine().begin() as conn:
                row = (
                    conn.execute(
                        text(f"SELECT balance_tokens FROM {_BALANCE_TABLE} WHERE user_id = :uid FOR UPDATE"),
                        {"uid": uid},
                    )
                    .mappings()
                    .first()
                )
                balance = int(row.get("balance_tokens") or 0) if row else 0
                if balance <= 0:
                    raise InsufficientCreditsError(user_id=uid)
                reserved = min(balance, requested)
                if reserved < MIN_TURN_BUDGET_TOKENS:
                    raise InsufficientCreditsError(
                        "积分余额不足，无法完成一次 AI 调用，请联系超级管理员分配积分",
                        user_id=uid,
                    )
                conn.execute(
                    text(
                        f"UPDATE {_BALANCE_TABLE} SET balance_tokens = balance_tokens - :n "
                        "WHERE user_id = :uid"
                    ),
                    {"uid": uid, "n": reserved},
                )
                conn.execute(
                    text(
                        f"INSERT INTO {_HOLD_TABLE} "
                        "(id, user_id, request_id, reserved_tokens, status) "
                        "VALUES (:id, :uid, :rid, :n, 'held')"
                    ),
                    {"id": hold_id, "uid": uid, "rid": rid, "n": reserved},
                )
        except InsufficientCreditsError:
            raise
        except Exception as exc:
            logger.error("积分预扣失败 user=%s req=%s：%s", uid, rid, exc)
            raise CreditStorageError() from exc
    else:
        with _mem_lock:
            account = _mem_account(uid)
            balance = account["balance_tokens"]
            if balance <= 0:
                raise InsufficientCreditsError(user_id=uid)
            reserved = min(balance, requested)
            if reserved < MIN_TURN_BUDGET_TOKENS:
                raise InsufficientCreditsError(
                    "积分余额不足，无法完成一次 AI 调用，请联系超级管理员分配积分",
                    user_id=uid,
                )
            account["balance_tokens"] -= reserved
            now = _sort_time()
            _mem_holds[hold_id] = {
                "id": hold_id,
                "user_id": uid,
                "request_id": rid,
                "reserved_tokens": reserved,
                "status": "held",
                "created_at": now,
                "updated_at": now,
            }
    return {
        "hold_id": hold_id,
        "user_id": uid,
        "request_id": rid,
        "reserved_tokens": reserved,
        "reserved_credits": credits_from_tokens(reserved),
        "budget_tokens": reserved,
        "budget_credits": credits_from_tokens(reserved),
        "exempt": False,
        "unlimited": False,
    }


def release_turn(user_id: str = "", request_id: str = "", hold_id: str = "") -> bool:
    """释放未结算的预扣（流程异常中断/取消），全额退回余额；已结算的幂等返回 False。"""
    uid = (user_id or "").strip()
    rid = str(request_id or "")[:64]
    hid = str(hold_id or "").strip()
    if not hid and not rid:
        return False
    if ensure_schema():
        try:
            with _rw_engine().begin() as conn:
                if hid:
                    hold = (
                        conn.execute(
                            text(
                                f"SELECT id, user_id, reserved_tokens, status FROM {_HOLD_TABLE} "
                                "WHERE id = :id FOR UPDATE"
                            ),
                            {"id": hid},
                        )
                        .mappings()
                        .first()
                    )
                else:
                    hold = (
                        conn.execute(
                            text(
                                f"SELECT id, user_id, reserved_tokens, status FROM {_HOLD_TABLE} "
                                "WHERE user_id = :uid AND request_id = :rid AND status = 'held' "
                                "ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE"
                            ),
                            {"uid": uid, "rid": rid},
                        )
                        .mappings()
                        .first()
                    )
                if not hold or hold.get("status") != "held":
                    return False
                conn.execute(
                    text(f"UPDATE {_HOLD_TABLE} SET status = 'released' WHERE id = :id"),
                    {"id": hold["id"]},
                )
                conn.execute(
                    text(
                        f"UPDATE {_BALANCE_TABLE} SET balance_tokens = balance_tokens + :n "
                        "WHERE user_id = :uid"
                    ),
                    {"n": int(hold.get("reserved_tokens") or 0), "uid": str(hold.get("user_id") or "")},
                )
            return True
        except Exception as exc:
            logger.error("释放积分预扣失败 user=%s req=%s：%s", uid, rid, exc)
            return False
    with _mem_lock:
        target: dict[str, Any] | None = None
        if hid:
            item = _mem_holds.get(hid)
            if item and item.get("status") == "held":
                target = item
        else:
            candidates = [
                item
                for item in _mem_holds.values()
                if item.get("status") == "held"
                and item.get("user_id") == uid
                and item.get("request_id") == rid
            ]
            if candidates:
                target = max(candidates, key=lambda item: int((item.get("created_at") or _sort_time()).timestamp() * 1_000_000))
        if target is None:
            return False
        target["status"] = "released"
        target["updated_at"] = _sort_time()
        account = _mem_account(str(target.get("user_id") or ""))
        account["balance_tokens"] += int(target.get("reserved_tokens") or 0)
        return True


def _zero_charge(used: int, *, exempt: bool = True) -> dict[str, Any]:
    return {
        "charged_tokens": 0,
        "charged_credits": 0.0,
        "used_tokens": used,
        "unbilled_tokens": 0,
        "balance_tokens": None,
        "credits": None,
        "exempt": exempt,
        "unlimited": False,
    }


def settle_turn(
    user_id: str,
    used_tokens: int,
    *,
    request_id: str = "",
    note: str = "",
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    weight: float = 0.0,
) -> dict[str, Any] | None:
    """按本轮实际 usage 结算预扣：多退少补；同一 request_id 幂等。

    - 普通用户/管理员：余额封底到 0；
    - 超级管理员：不预扣、不拦截，但照常写扣费流水与累计用量（余额可为负）；
    - 单机模式等 free 主体：直接跳过，不记账；
    - model / prompt_tokens / completion_tokens / weight 写入流水，便于按模型维度统计。
    """
    uid = (user_id or "").strip()
    rid = str(request_id or "")[:64]
    used = max(0, int(used_tokens or 0))
    meta = {
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "weight": weight,
    }
    if not uid:
        return None
    mode = billing_mode(uid)
    if mode == "free":
        return _zero_charge(used)
    if mode == "unlimited":
        if used <= 0:
            return _zero_charge(used)
        if ensure_schema():
            try:
                with _rw_engine().begin() as conn:
                    if rid:
                        existing = conn.execute(
                            text(
                                f"SELECT id FROM {_LOG_TABLE} "
                                "WHERE user_id = :uid AND kind = 'deduct' AND request_id = :rid "
                                "LIMIT 1"
                            ),
                            {"uid": uid, "rid": rid},
                        ).first()
                        if existing is not None:
                            return None
                    return _charge_row(conn, uid, used, rid, note, unlimited=True, **meta)
            except Exception as exc:
                logger.error("超级管理员积分记账失败 user=%s req=%s：%s", uid, rid, exc)
                raise CreditStorageError() from exc
        with _mem_lock:
            if rid and any(
                item.get("user_id") == uid
                and item.get("kind") == "deduct"
                and item.get("request_id") == rid
                for item in _mem_logs
            ):
                return None
            return _mem_charge_locked(uid, used, rid, note, unlimited=True, **meta)
    if ensure_schema():
        try:
            with _rw_engine().begin() as conn:
                hold = None
                if rid:
                    # 不限状态取最新一条：若已结算/已释放说明本轮已经结过，直接返回 None 防重复扣费
                    hold = (
                        conn.execute(
                            text(
                                f"SELECT id, reserved_tokens, status FROM {_HOLD_TABLE} "
                                "WHERE user_id = :uid AND request_id = :rid "
                                "ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE"
                            ),
                            {"uid": uid, "rid": rid},
                        )
                        .mappings()
                        .first()
                    )
                if hold is not None and hold.get("status") != "held":
                    return None
                reserved = int(hold.get("reserved_tokens") or 0) if hold else 0
                hold_id = str(hold.get("id")) if hold else ""
                return _charge_row(
                    conn, uid, used, rid, note, reserved=reserved, hold_id=hold_id, **meta
                )
        except Exception as exc:
            logger.error("积分结算写库失败 user=%s req=%s：%s", uid, rid, exc)
            raise CreditStorageError() from exc
    with _mem_lock:
        hold = None
        if rid:
            candidates = [
                item
                for item in _mem_holds.values()
                if item.get("user_id") == uid and item.get("request_id") == rid
            ]
            if candidates:
                hold = max(
                    candidates,
                    key=lambda item: (
                        int((item.get("created_at") or _sort_time()).timestamp() * 1_000_000),
                        str(item.get("id") or ""),
                    ),
                )
        if hold is not None and hold.get("status") != "held":
            return None
        reserved = int(hold.get("reserved_tokens") or 0) if hold else 0
        hold_id = str(hold.get("id")) if hold else ""
        return _mem_charge_locked(
            uid, used, rid, note, reserved=reserved, hold_id=hold_id, **meta
        )


def _deduct_request_exists(user_id: str, request_id: str) -> bool:
    """独立用量结算（无 hold）按 request_id 幂等：已存在同号扣费流水则跳过。"""
    if not request_id:
        return False
    if ensure_schema():
        try:
            with _ro_engine().connect() as conn:
                row = conn.execute(
                    text(
                        f"SELECT 1 FROM {_LOG_TABLE} WHERE user_id = :uid "
                        "AND kind = 'deduct' AND request_id = :rid LIMIT 1"
                    ),
                    {"uid": user_id, "rid": request_id},
                ).first()
                return row is not None
        except Exception as exc:  # noqa: BLE001 - 查询失败时交给后续正常结算流程
            logger.warning("积分 request_id 幂等检查失败 user=%s req=%s：%s", user_id, request_id, exc)
            return False
    with _mem_lock:
        return any(
            item.get("user_id") == user_id
            and item.get("kind") == "deduct"
            and item.get("request_id") == request_id
            for item in _mem_logs
        )


def settle_usage(
    user_id: str,
    tokens: int,
    *,
    request_id: str = "",
    note: str = "",
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    weight: float = 0.0,
) -> dict[str, Any] | None:
    """结算一次独立 AI 用量（如视觉图片解析）：重试 3 次，仍失败写入待结算队列。

    记账失败不向外抛异常（不打断已完成的解析结果），由待结算队列后续补扣；
    返回与 ``settle_turn`` 相同的扣费明细（未扣费/超管返回 None）。
    request_id 非空时幂等：已存在同号扣费流水直接返回 None，不重复扣费。
    """
    amount = max(0, int(tokens or 0))
    if amount <= 0:
        return None
    if request_id and _deduct_request_exists(user_id, request_id):
        return None
    meta = {
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "weight": weight,
    }
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            result = settle_turn(user_id, amount, request_id=request_id, note=note, **meta)
            if not result or result.get("exempt"):
                return None
            return result
        except Exception as exc:  # noqa: BLE001 - 记账失败不打断解析结果
            last_exc = exc
            if attempt < 2:
                time.sleep(0.2 * (attempt + 1))
    logger.error(
        "积分结算失败，写入待结算队列 user=%s tokens=%s req=%s：%s",
        user_id,
        amount,
        request_id,
        last_exc,
    )
    try:
        record_pending(user_id, amount, request_id=request_id, note=note, **meta)
    except Exception as exc:  # noqa: BLE001
        logger.error("积分待结算记录写入失败 user=%s req=%s：%s", user_id, request_id, exc)
    return None


def bill_ai_usage(
    user_id: str,
    usage: dict[str, Any] | None,
    *,
    model_info: dict[str, Any] | None = None,
    note: str = "系统 AI 调用消耗",
    request_id: str = "",
    weight: float | None = None,
) -> dict[str, Any] | None:
    """后台/系统级 AI 调用的统一计费入口（无预扣，按实际 usage 直接结算）。

    适用场景：自动技能沉淀、行业知识学习、后台会话摘要压缩、模型连通性测试、
    定时任务脚本生成等不属于用户单轮对话主链路的模型调用。
    - usage 缺失时按 0 跳过；权重优先取显式传入值，其次按模型配置名/模型 ID 查表；
    - 普通用户/管理员从当前余额扣减（封底 0），超级管理员照常写入流水与累计用量；
    - 单机/未登录的 free 主体不记账；记账失败由 settle_usage 重试并写入待结算队列。
    """
    uid = (user_id or "").strip()
    if not uid:
        return None
    raw_usage = usage if isinstance(usage, dict) else {}
    prompt_tokens = max(0, int(raw_usage.get("prompt_tokens") or 0))
    completion_tokens = max(0, int(raw_usage.get("completion_tokens") or 0))
    raw_total = max(0, int(raw_usage.get("total_tokens") or 0))
    if raw_total <= 0:
        raw_total = prompt_tokens + completion_tokens
    if raw_total <= 0:
        return None
    info = model_info if isinstance(model_info, dict) else {}
    profile_name = str(info.get("name") or "").strip()
    model_id = str(info.get("model") or "").strip()
    model_label = profile_name or model_id or str(getattr(get_settings(), "llm_model", "") or "")
    safe_weight = clamp_credit_weight(
        weight if weight is not None else model_credit_weight(profile_name, model_id)
    )
    billed_tokens = max(1, int(round(raw_total * safe_weight)))
    clean_note = _clean_note(note) or "系统 AI 调用消耗"
    full_note = f"{clean_note} {billed_tokens:,} tokens"
    if billed_tokens != raw_total:
        full_note += f"（原始 {raw_total:,} tokens，按模型计费权重折算）"
    return settle_usage(
        uid,
        billed_tokens,
        request_id=(request_id or f"sys_{secrets.token_hex(8)}")[:64],
        note=full_note,
        model=model_label,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        weight=safe_weight,
    )


def consume(
    user_id: str,
    tokens: int,
    *,
    request_id: str = "",
    note: str = "",
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    weight: float = 0.0,
) -> dict[str, Any]:
    """直接按额度扣减（无预扣场景/待结算补扣）；普通账号余额封底到 0，超管照常记账。"""
    uid = (user_id or "").strip()
    amount = max(0, int(tokens or 0))
    mode = billing_mode(uid)
    if amount <= 0 or not uid or mode == "free":
        return _zero_charge(amount)
    unlimited = mode == "unlimited"
    meta = {
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "weight": weight,
    }
    if ensure_schema():
        try:
            with _rw_engine().begin() as conn:
                return _charge_row(conn, uid, amount, request_id, note, unlimited=unlimited, **meta)
        except Exception as exc:
            logger.error("积分扣减写库失败 user=%s：%s", uid, exc)
            raise CreditStorageError() from exc
    with _mem_lock:
        return _mem_charge_locked(uid, amount, request_id, note, unlimited=unlimited, **meta)


# ---------------------------------------------------------------- 待结算队列
def _pending_path() -> Path:
    log_dir = str(getattr(get_settings(), "log_dir", "logs") or "logs")
    return BASE_DIR / log_dir / PENDING_FILE_NAME


def _pending_file_entries() -> list[dict[str, Any]]:
    path = _pending_path()
    try:
        raw = path.read_text(encoding="utf-8") if path.exists() else ""
    except OSError:
        return []
    items: list[dict[str, Any]] = []
    for line in raw.splitlines():
        text_line = line.strip()
        if not text_line:
            continue
        try:
            item = json.loads(text_line)
        except ValueError:
            continue
        if isinstance(item, dict) and str(item.get("user_id") or "").strip():
            try:
                tokens = int(item.get("tokens") or 0)
            except (TypeError, ValueError):
                continue
            if tokens > 0:
                items.append(item)
    return items


def _pending_entry_from_row(row: dict[str, Any]) -> dict[str, Any]:
    created = row.get("created_at")
    if isinstance(created, datetime):
        created_text = created.isoformat(sep=" ", timespec="seconds")
    else:
        created_text = str(created or "")
    return {
        "request_id": str(row.get("request_id") or ""),
        "user_id": str(row.get("user_id") or ""),
        "tokens": int(row.get("tokens") or 0),
        "note": str(row.get("note") or ""),
        "model": str(row.get("model") or ""),
        "prompt_tokens": int(row.get("prompt_tokens") or 0),
        "completion_tokens": int(row.get("completion_tokens") or 0),
        "weight": float(row.get("weight") or 0),
        "created_at": created_text,
    }


def _upsert_pending_row(conn: Any, entry: dict[str, Any]) -> None:
    conn.execute(
        text(
            f"INSERT INTO {_PENDING_TABLE} "
            "(request_id, user_id, tokens, note, model, prompt_tokens, completion_tokens, weight, status) "
            "VALUES (:rid, :uid, :tokens, :note, :model, :prompt_tokens, :completion_tokens, :weight, 'pending') "
            "ON DUPLICATE KEY UPDATE tokens = VALUES(tokens), note = VALUES(note), "
            "model = VALUES(model), prompt_tokens = VALUES(prompt_tokens), "
            "completion_tokens = VALUES(completion_tokens), weight = VALUES(weight), "
            "status = 'pending', updated_at = CURRENT_TIMESTAMP"
        ),
        {
            "rid": entry["request_id"],
            "uid": entry["user_id"],
            "tokens": int(entry["tokens"]),
            "note": str(entry.get("note") or "")[:255],
            "model": str(entry.get("model") or "")[:128],
            "prompt_tokens": int(entry.get("prompt_tokens") or 0),
            "completion_tokens": int(entry.get("completion_tokens") or 0),
            "weight": float(entry.get("weight") or 0),
        },
    )


def _append_pending_file(entry: dict[str, Any]) -> None:
    path = _pending_path()
    with _pending_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def record_pending(
    user_id: str,
    tokens: int,
    request_id: str = "",
    note: str = "",
    *,
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    weight: float = 0.0,
) -> None:
    """把一次结算失败的扣费写入待结算队列，后续自动补扣（不再静默丢失）。

    正常写入 MySQL ``app_credit_pending``（request_id 主键幂等，跨进程/容器共享）；
    仅当数据库不可用时退回本地 ``logs/credit_pending.jsonl`` 应急，DB 恢复后自动迁回。
    """
    uid = (user_id or "").strip()
    amount = int(tokens or 0)
    if not uid or amount <= 0:
        return
    rid = str(request_id or "").strip()[:64] or f"pend_{secrets.token_hex(10)}"
    entry = {
        "request_id": rid,
        "user_id": uid,
        "tokens": amount,
        "note": _clean_note(note),
        "model": str(model or "")[:128],
        "prompt_tokens": max(0, int(prompt_tokens or 0)),
        "completion_tokens": max(0, int(completion_tokens or 0)),
        "weight": round(max(0.0, float(weight or 0)), 4),
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        if ensure_schema():
            try:
                with _rw_engine().begin() as conn:
                    _upsert_pending_row(conn, entry)
                return
            except Exception as exc:  # noqa: BLE001
                logger.error("待结算积分写库失败，改存本地应急队列：%s", exc)
    except CreditStorageError as exc:
        logger.error("待结算积分数据库不可用，改存本地应急队列：%s", exc)
    _append_pending_file(entry)


def pending_entries() -> list[dict[str, Any]]:
    """当前待结算队列（数据库优先；未启用 DB 的开发/测试环境读本地应急文件）。"""
    if ensure_schema():
        try:
            with _ro_engine().connect() as conn:
                rows = (
                    conn.execute(
                        text(
                            f"SELECT request_id, user_id, tokens, note, model, prompt_tokens, "
                            f"completion_tokens, weight, created_at FROM {_PENDING_TABLE} "
                            "WHERE status = 'pending' ORDER BY created_at ASC, request_id ASC"
                        )
                    )
                    .mappings()
                    .all()
                )
            return [_pending_entry_from_row(dict(row)) for row in rows]
        except Exception as exc:  # noqa: BLE001
            logger.error("待结算积分队列查询失败：%s", exc)
            raise CreditStorageError() from exc
    return _pending_file_entries()


def _deduct_log_exists(uid: str, rid: str) -> bool:
    """同一 request_id 是否已记过扣费流水（补扣幂等保护，防重复扣费）。"""
    if not uid or not rid:
        return False
    if ensure_schema():
        try:
            with _ro_engine().connect() as conn:
                row = conn.execute(
                    text(
                        f"SELECT id FROM {_LOG_TABLE} "
                        "WHERE user_id = :uid AND kind = 'deduct' AND request_id = :rid LIMIT 1"
                    ),
                    {"uid": uid, "rid": rid},
                ).first()
            return row is not None
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询扣费幂等标记失败：%s", exc)
            raise CreditStorageError() from exc
    with _mem_lock:
        return any(
            item.get("user_id") == uid
            and item.get("kind") == "deduct"
            and item.get("request_id") == rid
            for item in _mem_logs
        )


def _delete_pending_row(rid: str) -> None:
    if not rid:
        return
    with _rw_engine().begin() as conn:
        conn.execute(
            text(f"DELETE FROM {_PENDING_TABLE} WHERE request_id = :rid"),
            {"rid": rid},
        )


def _mark_pending_failure(rid: str, error: str) -> None:
    if not rid:
        return
    with _rw_engine().begin() as conn:
        conn.execute(
            text(
                f"UPDATE {_PENDING_TABLE} SET attempts = attempts + 1, "
                "last_error = :err WHERE request_id = :rid"
            ),
            {"rid": rid, "err": str(error or "")[:255]},
        )


def _db_pending_exists() -> bool:
    with _ro_engine().connect() as conn:
        row = conn.execute(
            text(f"SELECT 1 FROM {_PENDING_TABLE} WHERE status = 'pending' LIMIT 1")
        ).first()
    return row is not None


def _migrate_legacy_pending_file() -> None:
    """把旧版 logs/credit_pending.jsonl 中的待补扣记录迁入数据库（成功后删文件）。"""
    path = _pending_path()
    if not path.exists():
        return
    entries = _pending_file_entries()
    if not entries:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    try:
        with _rw_engine().begin() as conn:
            for item in entries:
                rid = str(item.get("request_id") or "").strip()[:64] or f"pend_{secrets.token_hex(10)}"
                _upsert_pending_row(
                    conn,
                    {
                        "request_id": rid,
                        "user_id": str(item.get("user_id") or "").strip(),
                        "tokens": int(item.get("tokens") or 0),
                        "note": item.get("note") or "",
                        "model": item.get("model") or "",
                        "prompt_tokens": item.get("prompt_tokens") or 0,
                        "completion_tokens": item.get("completion_tokens") or 0,
                        "weight": item.get("weight") or 0,
                    },
                )
        path.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("旧版待结算文件迁入数据库失败，保留原文件：%s", exc)


def _open_hold_exists(uid: str, rid: str) -> bool:
    """该 request_id 是否还有未结算的预扣（决定补扣走 settle_turn 还是 consume）。"""
    if not uid or not rid:
        return False
    if ensure_schema():
        try:
            with _ro_engine().connect() as conn:
                row = conn.execute(
                    text(
                        f"SELECT id FROM {_HOLD_TABLE} "
                        "WHERE user_id = :uid AND request_id = :rid AND status = 'held' LIMIT 1"
                    ),
                    {"uid": uid, "rid": rid},
                ).first()
            return row is not None
        except Exception:  # noqa: BLE001 - 查询失败按无预扣处理
            return False
    with _mem_lock:
        return any(
            item.get("status") == "held"
            and item.get("user_id") == uid
            and item.get("request_id") == rid
            for item in _mem_holds.values()
        )


def _settle_pending_entry(item: dict[str, Any]) -> None:
    """把一条待结算记录按预扣口径结清。

    仍有未结算的预扣时走 settle_turn：把预扣额度计入可用余额，
    避免「预扣已扣走、余额为 0 时补扣只扣到 0，随后又整笔退还预扣」导致漏计费；
    预扣已被释放/清理（或此前已结算）时退回 consume 直接补扣，保证既不漏账也不重复扣费。
    """
    uid = str(item.get("user_id") or "").strip()
    tokens = int(item.get("tokens") or 0)
    rid = str(item.get("request_id") or "").strip()
    meta = {
        "request_id": rid,
        "note": str(item.get("note") or ""),
        "model": str(item.get("model") or ""),
        "prompt_tokens": int(item.get("prompt_tokens") or 0),
        "completion_tokens": int(item.get("completion_tokens") or 0),
        "weight": float(item.get("weight") or 0),
    }
    if _open_hold_exists(uid, rid):
        settle_turn(uid, tokens, **meta)
    else:
        consume(uid, tokens, **meta)
    try:
        release_turn(uid, request_id=rid)
    except Exception as exc:  # noqa: BLE001
        logger.warning("补扣后释放预扣失败 user=%s req=%s：%s", uid, rid, exc)


def _flush_pending_db() -> int:
    with _pending_lock:
        entries = pending_entries()
        if not entries:
            return 0
        flushed = 0
        for item in entries:
            uid = str(item.get("user_id") or "").strip()
            tokens = int(item.get("tokens") or 0)
            rid = str(item.get("request_id") or "").strip()
            if not uid or tokens <= 0:
                if rid:
                    try:
                        _delete_pending_row(rid)
                    except Exception:  # noqa: BLE001
                        pass
                continue
            try:
                if rid and _deduct_log_exists(uid, rid):
                    if rid:
                        _delete_pending_row(rid)
                    try:
                        release_turn(uid, request_id=rid)
                    except Exception:  # noqa: BLE001
                        pass
                    flushed += 1
                    continue
                _settle_pending_entry(item)
                if rid:
                    _delete_pending_row(rid)
                flushed += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("补扣积分失败，保留待下次重试：%s", exc)
                try:
                    _mark_pending_failure(rid, str(exc))
                except Exception:  # noqa: BLE001
                    pass
                break
        return flushed


def flush_pending() -> int:
    """补扣之前结算失败的记录；每成功一条同时释放其可能残留的预扣。返回成功条数。"""
    if ensure_schema():
        _migrate_legacy_pending_file()
        return _flush_pending_db()
    path = _pending_path()
    if not path.exists():
        return 0
    with _pending_lock:
        entries = _pending_file_entries()
        if not entries:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return 0
        remaining: list[dict[str, Any]] = []
        flushed = 0
        failed = False
        for item in entries:
            if failed:
                remaining.append(item)
                continue
            uid = str(item.get("user_id") or "").strip()
            rid = str(item.get("request_id") or "").strip()
            try:
                if rid and _deduct_log_exists(uid, rid):
                    try:
                        release_turn(uid, request_id=rid)
                    except Exception:  # noqa: BLE001
                        pass
                    flushed += 1
                    continue
                _settle_pending_entry(item)
                flushed += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("补扣积分失败，保留待下次重试：%s", exc)
                failed = True
                remaining.append(item)
        try:
            if remaining:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(
                    "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in remaining),
                    encoding="utf-8",
                )
                tmp.replace(path)
            else:
                path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("更新积分待结算文件失败：%s", exc)
        return flushed


def _flush_pending_safely() -> None:
    path = _pending_path()
    try:
        if ensure_schema():
            has_pending = _db_pending_exists() or path.exists()
        else:
            has_pending = path.exists()
    except Exception:  # noqa: BLE001
        has_pending = path.exists()
    if not has_pending:
        return
    try:
        flushed = flush_pending()
        if flushed:
            logger.info("已补扣 %s 条历史待结算积分", flushed)
    except Exception as exc:  # noqa: BLE001 - 补扣失败不能阻断新请求
        logger.warning("补扣历史待结算积分失败：%s", exc)


# ---------------------------------------------------------------- 清理与月度汇总
def cleanup_holds(retention_days: int | None = None) -> int:
    """清理超过保留期的已结算/已释放预扣记录；并回收超时未结算的残留预扣（退款）。"""
    if retention_days is None:
        try:
            retention_days = int(
                getattr(get_settings(), "credit_hold_retention_days", 7) or 7
            )
        except (TypeError, ValueError):
            retention_days = 7
    days = max(1, int(retention_days))
    cutoff = datetime.now() - timedelta(days=days)
    # 未结算的 held 超过单轮超时仍未收尾：进程崩溃/强制重启留下的孤儿预扣，退回余额。
    # 下限 30 分钟：reply_timeout_sec 配得很小/为 0 时，不能把仍在执行的轮次当孤儿回收
    stale_hold_minutes = max(
        30,
        int(getattr(get_settings(), "reply_timeout_sec", 1800) or 1800) // 60 + 5,
    )
    held_cutoff = datetime.now() - timedelta(minutes=stale_hold_minutes)
    if ensure_schema():
        try:
            with _rw_engine().begin() as conn:
                # 用数据库时钟比较 created_at：应用时区与 MySQL 时区不一致（容器默认 UTC）时，
                # 本地时间比较会把刚创建的预扣误判成几小时前的孤儿并错误退款
                stale_holds = (
                    conn.execute(
                        text(
                            f"SELECT id, user_id, reserved_tokens FROM {_HOLD_TABLE} "
                            "WHERE status = 'held' AND created_at < "
                            "DATE_SUB(NOW(), INTERVAL :mins MINUTE) FOR UPDATE"
                        ),
                        {"mins": stale_hold_minutes},
                    )
                    .mappings()
                    .all()
                )
                for hold in stale_holds:
                    conn.execute(
                        text(f"UPDATE {_HOLD_TABLE} SET status = 'released' WHERE id = :id"),
                        {"id": hold["id"]},
                    )
                    conn.execute(
                        text(
                            f"UPDATE {_BALANCE_TABLE} SET balance_tokens = balance_tokens + :n "
                            "WHERE user_id = :uid"
                        ),
                        {"n": int(hold.get("reserved_tokens") or 0), "uid": str(hold.get("user_id") or "")},
                    )
                if stale_holds:
                    logger.warning("回收超时未结算预扣 %s 条", len(stale_holds))
                result = conn.execute(
                    text(
                        f"DELETE FROM {_HOLD_TABLE} "
                        "WHERE status IN ('settled', 'released') AND updated_at < :cutoff"
                    ),
                    {"cutoff": cutoff},
                )
                return int(result.rowcount or 0) + len(stale_holds)
        except Exception as exc:  # noqa: BLE001
            logger.warning("清理历史预扣记录失败：%s", exc)
            return 0
    with _mem_lock:
        held_stale = [
            item
            for item in _mem_holds.values()
            if item.get("status") == "held"
            and (item.get("created_at") or _sort_time()) < held_cutoff
        ]
        for item in held_stale:
            item["status"] = "released"
            item["updated_at"] = _sort_time()
            account = _mem_account(str(item.get("user_id") or ""))
            account["balance_tokens"] += int(item.get("reserved_tokens") or 0)
        stale = [
            hid
            for hid, item in _mem_holds.items()
            if item.get("status") in {"settled", "released"}
            and (item.get("updated_at") or item.get("created_at") or _sort_time()) < cutoff
        ]
        for hid in stale:
            _mem_holds.pop(hid, None)
        return len(stale) + len(held_stale)


def _maybe_cleanup_holds() -> None:
    global _last_hold_cleanup
    now = time.time()
    if now - _last_hold_cleanup < HOLD_CLEANUP_INTERVAL_SEC:
        return
    _last_hold_cleanup = now
    try:
        cleanup_holds()
    except Exception as exc:  # noqa: BLE001
        logger.debug("机会式清理历史预扣失败：%s", exc)


def monthly_summary(
    user_id: str | None = None, month: str | None = None
) -> dict[str, Any]:
    """按月汇总扣费流水（按模型维度拆分），默认当前自然月。

    user_id 为空表示全站汇总（超管视角）；普通账号只允许查自己。
    """
    uid = (user_id or "").strip()
    month_text = str(month or datetime.now().strftime("%Y-%m")).strip()
    try:
        start = datetime.strptime(month_text, "%Y-%m")
    except ValueError as exc:
        raise ValueError("月份格式应为 YYYY-MM") from exc
    end = datetime(
        start.year + (1 if start.month == 12 else 0),
        1 if start.month == 12 else start.month + 1,
        1,
    )
    grouped: dict[str, dict[str, Any]] = {}
    user_grouped: dict[str, dict[str, Any]] = {}

    def _add(
        model_name: str,
        spent_tokens: int,
        prompt_tokens: int,
        completion_tokens: int,
        count: int = 1,
        weight: float = 0.0,
    ) -> None:
        key = (model_name or "").strip() or "未记录模型"
        bucket = grouped.setdefault(
            key,
            {
                "model": key,
                "count": 0,
                "spent_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "_weight_sum": 0.0,
                "_weight_count": 0,
            },
        )
        bucket["count"] += max(0, int(count))
        bucket["spent_tokens"] += max(0, int(spent_tokens))
        bucket["prompt_tokens"] += max(0, int(prompt_tokens))
        bucket["completion_tokens"] += max(0, int(completion_tokens))
        if weight and weight > 0:
            bucket["_weight_sum"] += float(weight)
            bucket["_weight_count"] += 1

    def _add_user(
        user_key: str,
        spent_tokens: int,
        prompt_tokens: int,
        completion_tokens: int,
        count: int = 1,
    ) -> None:
        user_id = (user_key or "").strip() or "未知用户"
        bucket = user_grouped.setdefault(
            user_id,
            {
                "user_id": user_id,
                "username": "",
                "count": 0,
                "spent_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            },
        )
        bucket["count"] += max(0, int(count))
        bucket["spent_tokens"] += max(0, int(spent_tokens))
        bucket["prompt_tokens"] += max(0, int(prompt_tokens))
        bucket["completion_tokens"] += max(0, int(completion_tokens))

    if ensure_schema():
        try:
            params: dict[str, Any] = {"start": start, "end": end}
            sql = (
                f"SELECT model, COUNT(*) AS cnt, SUM(delta_tokens) AS spent_delta, "
                f"SUM(prompt_tokens) AS prompt_tokens, SUM(completion_tokens) AS completion_tokens, "
                f"AVG(CASE WHEN weight > 0 THEN weight END) AS avg_weight "
                f"FROM {_LOG_TABLE} WHERE kind = 'deduct' "
                "AND created_at >= :start AND created_at < :end"
            )
            if uid:
                sql += " AND user_id = :uid"
                params["uid"] = uid
            sql += " GROUP BY model"
            with _ro_engine().connect() as conn:
                rows = conn.execute(text(sql), params).mappings().all()
                for row in rows:
                    _add(
                        str(row.get("model") or ""),
                        -int(row.get("spent_delta") or 0),
                        int(row.get("prompt_tokens") or 0),
                        int(row.get("completion_tokens") or 0),
                        int(row.get("cnt") or 0),
                        float(row.get("avg_weight") or 0),
                    )
                if not uid:
                    user_sql = (
                        "SELECT user_id, COUNT(*) AS cnt, SUM(delta_tokens) AS spent_delta, "
                        "SUM(prompt_tokens) AS prompt_tokens, "
                        "SUM(completion_tokens) AS completion_tokens "
                        f"FROM {_LOG_TABLE} WHERE kind = 'deduct' "
                        "AND created_at >= :start AND created_at < :end "
                        "GROUP BY user_id ORDER BY spent_delta ASC LIMIT 20"
                    )
                    for row in conn.execute(text(user_sql), params).mappings().all():
                        _add_user(
                            str(row.get("user_id") or ""),
                            -int(row.get("spent_delta") or 0),
                            int(row.get("prompt_tokens") or 0),
                            int(row.get("completion_tokens") or 0),
                            int(row.get("cnt") or 0),
                        )
        except Exception as exc:  # noqa: BLE001
            logger.error("月度积分汇总查询失败：%s", exc)
            raise CreditStorageError() from exc
    else:
        with _mem_lock:
            items = list(_mem_logs)
        for item in items:
            if item.get("kind") != "deduct":
                continue
            if uid and item.get("user_id") != uid:
                continue
            created = item.get("created_at")
            if isinstance(created, str):
                try:
                    created = datetime.fromisoformat(created.replace(" ", "T"))
                except ValueError:
                    continue
            if not isinstance(created, datetime) or not (start <= created < end):
                continue
            _add(
                str(item.get("model") or ""),
                -int(item.get("delta_tokens") or 0),
                int(item.get("prompt_tokens") or 0),
                int(item.get("completion_tokens") or 0),
                1,
                float(item.get("weight") or 0),
            )
            if not uid:
                _add_user(
                    str(item.get("user_id") or ""),
                    -int(item.get("delta_tokens") or 0),
                    int(item.get("prompt_tokens") or 0),
                    int(item.get("completion_tokens") or 0),
                    1,
                )

    by_model = sorted(
        grouped.values(), key=lambda item: item["spent_tokens"], reverse=True
    )
    for item in by_model:
        item["spent_credits"] = credits_from_tokens(item["spent_tokens"])
        weight_count = item.pop("_weight_count", 0)
        weight_sum = item.pop("_weight_sum", 0.0)
        item["avg_weight"] = round(weight_sum / weight_count, 2) if weight_count else 0.0
    by_user = sorted(
        user_grouped.values(), key=lambda item: item["spent_tokens"], reverse=True
    )
    for item in by_user:
        item["spent_credits"] = credits_from_tokens(item["spent_tokens"])
        name = item["user_id"]
        try:
            from app.core import auth

            user = auth.get_user(item["user_id"])
            if user is not None:
                name = str(getattr(user, "username", "") or item["user_id"])
        except Exception:  # noqa: BLE001 - 用户名查询失败不影响报表
            pass
        item["username"] = name
    total_tokens = sum(item["spent_tokens"] for item in by_model)
    return {
        "month": month_text,
        "user_id": uid,
        "spent_tokens": total_tokens,
        "spent_credits": credits_from_tokens(total_tokens),
        "prompt_tokens": sum(item["prompt_tokens"] for item in by_model),
        "completion_tokens": sum(item["completion_tokens"] for item in by_model),
        "calls": sum(item["count"] for item in by_model),
        "by_model": by_model,
        "by_user": by_user,
    }


# ---------------------------------------------------------------- 流水
def list_logs(user_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """积分流水（时间倒序）；user_id 为空表示查全部（超管视角）。"""
    size = max(1, min(int(limit or 50), 200))
    uid = (user_id or "").strip()
    if ensure_schema():
        try:
            with _ro_engine().connect() as conn:
                if uid:
                    rows = (
                        conn.execute(
                            text(
                                f"SELECT id, user_id, kind, delta_tokens, balance_after, operator_id, "
                                f"operator_name, note, request_id, created_at, model, "
                                f"prompt_tokens, completion_tokens, weight FROM {_LOG_TABLE} "
                                "WHERE user_id = :uid ORDER BY created_at DESC, id DESC LIMIT :limit"
                            ),
                            {"uid": uid, "limit": size},
                        )
                        .mappings()
                        .all()
                    )
                else:
                    rows = (
                        conn.execute(
                            text(
                                f"SELECT id, user_id, kind, delta_tokens, balance_after, operator_id, "
                                f"operator_name, note, request_id, created_at, model, "
                                f"prompt_tokens, completion_tokens, weight FROM {_LOG_TABLE} "
                                "ORDER BY created_at DESC, id DESC LIMIT :limit"
                            ),
                            {"limit": size},
                        )
                        .mappings()
                        .all()
                    )
            return [_log_public(dict(row)) for row in rows]
        except Exception as exc:
            logger.error("积分流水查询失败：%s", exc)
            raise CreditStorageError() from exc
    with _mem_lock:
        items = [item for item in _mem_logs if not uid or item.get("user_id") == uid]
        items = list(reversed(items))[:size]
    return [_log_public(item) for item in items]


def clear() -> None:
    """测试隔离：只清理进程内降级数据。"""
    global _ensured, _last_hold_cleanup
    with _mem_lock:
        _mem_balances.clear()
        _mem_logs.clear()
        _mem_holds.clear()
    _last_hold_cleanup = 0.0
    _ensured = False
