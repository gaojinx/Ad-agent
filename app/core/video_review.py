"""视频审片与投放回流：审片分享、版本对比、投放数据回流。

在视频工坊（渲染/预检/批量）之上补最后一公里：
1. 审片分享：把某个渲染任务固化为免登录只读审片页（可选访问密码/有效期），
   支持外部评审人查看成片与分镜检查项、提交「通过 / 需修改 / 评论」意见；
2. 版本对比：对比两个渲染任务的成片参数、分镜文本/时长/口播变化，并带上两个版本的投放回流数据；
3. 投放数据回流：按渲染任务 + 成片文件录入曝光/点击/消耗/转化/收入，自动计算 CTR / CVR / CPC / CPA / ROI / CPM，
   用来判断哪个版本/画幅真正跑得更好。

数据落盘 JSON（单机/小团队规模）：`config/video_reviews.json`、`config/video_render/performance.json`。
公开审片接口只返回审片快照与反馈，不暴露账号 id、密码哈希与本地绝对路径。
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import secrets
import threading
from pathlib import Path
from typing import Any

from app.config import BASE_DIR
from app.core import material_analysis, shares, video_render, video_studio

REVIEW_FILE = BASE_DIR / "config" / "video_reviews.json"
PERFORMANCE_FILE = BASE_DIR / "config" / "video_render" / "performance.json"
MAX_REVIEWS = 300
MAX_PERFORMANCE = 2000
MAX_FEEDBACK = 50
MAX_ACCESS_LOG = 30
CLEANUP_GRACE_DAYS = 7
_LOCK = threading.Lock()
_REVIEW_DECISIONS = {"approve": "通过", "reject": "需修改", "comment": "评论"}


class ReviewError(Exception):
    """审片 / 投放回流业务错误（中文原因，HTTP 层转 400/404）。"""


class ReviewPasswordRequired(ReviewError):
    """审片链接已设置访问密码，但本次未提供。"""


class ReviewPasswordInvalid(ReviewError):
    """审片链接访问密码错误。"""


# ---------------------------------------------------------------- 通用存取
def _load_json_list(path: Path, key: str = "items") -> list[dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get(key)
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _save_json_list(path: Path, items: list[dict[str, Any]], limit: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    trimmed = items[:limit]
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"items": trimmed}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _parse_iso(value: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _is_expired(record: dict[str, Any], now: dt.datetime | None = None) -> bool:
    now = now or dt.datetime.now()
    expires = _parse_iso(record.get("expires_at"))
    return bool(expires and expires <= now)


def _cleanup_reviews(items: list[dict[str, Any]], now: dt.datetime | None = None) -> tuple[list[dict[str, Any]], int]:
    now = now or dt.datetime.now()
    cutoff = now - dt.timedelta(days=CLEANUP_GRACE_DAYS)
    kept: list[dict[str, Any]] = []
    removed = 0
    for item in items:
        expires = _parse_iso(item.get("expires_at"))
        revoked_at = _parse_iso(item.get("revoked_at"))
        expired_long = bool(expires and expires <= cutoff)
        revoked_long = bool(item.get("revoked") and revoked_at and revoked_at <= cutoff)
        legacy_revoked_long = False
        if item.get("revoked") and not revoked_at:
            created = _parse_iso(item.get("created_at"))
            legacy_revoked_long = bool(created and created <= cutoff)
        if expired_long or revoked_long or legacy_revoked_long:
            removed += 1
            continue
        kept.append(item)
    return kept, removed


# ---------------------------------------------------------------- 审片快照
def _snapshot_job(job_id: str) -> dict[str, Any]:
    """把渲染任务固化成审片快照（只保留审片需要的字段，不含本地绝对路径）。"""
    manifest = video_render.get_job(job_id)
    if manifest is None:
        raise ReviewError(f"渲染任务不存在：{job_id}")
    items: list[dict[str, Any]] = []
    for raw in manifest.get("items") or []:
        if not isinstance(raw, dict) or not raw.get("file"):
            continue
        render = raw.get("render") if isinstance(raw.get("render"), dict) else {}
        validation = raw.get("validation") if isinstance(raw.get("validation"), dict) else {}
        storyboard = raw.get("storyboard") if isinstance(raw.get("storyboard"), dict) else {}
        raw_scenes = storyboard.get("scenes") if isinstance(storyboard.get("scenes"), list) else []
        scenes = [
            {
                "duration": scene.get("duration"),
                "background": str(scene.get("background") or ""),
                "title": str(scene.get("title") or ""),
                "subtitle": str(scene.get("subtitle") or ""),
                "voiceover": str(scene.get("voiceover") or ""),
                "voice": str(scene.get("voice") or ""),
                "transition": str(scene.get("transition") or "none"),
                "has_audio": bool(scene.get("has_audio")),
            }
            for scene in raw_scenes
            if isinstance(scene, dict)
        ]
        checks = [
            {
                "name": str(check.get("name") or ""),
                "ok": bool(check.get("ok")),
                "detail": str(check.get("detail") or ""),
            }
            for check in (validation.get("checks") or [])
            if isinstance(check, dict)
        ]
        hits = video_studio.scan_compliance(storyboard)
        items.append(
            {
                "name": str(raw.get("name") or ""),
                "file": str(raw.get("file") or ""),
                "ok": bool(raw.get("ok")),
                "error": str(raw.get("error") or ""),
                "aspect": str(raw.get("aspect") or ""),
                "render": {
                    key: render.get(key)
                    for key in (
                        "width",
                        "height",
                        "fps",
                        "target_duration",
                        "scenes",
                        "size_bytes",
                        "voiceover_count",
                    )
                    if key in render
                },
                "validation": {
                    "ok": bool(validation.get("ok")),
                    "errors": [str(item) for item in (validation.get("errors") or [])][:5],
                    "checks": checks,
                },
                "storyboard": {
                    "name": str(storyboard.get("name") or ""),
                    "width": storyboard.get("width"),
                    "height": storyboard.get("height"),
                    "fps": storyboard.get("fps"),
                    "total_duration": storyboard.get("total_duration"),
                    "has_bgm": bool(storyboard.get("has_bgm")),
                    "has_voiceover": bool(storyboard.get("has_voiceover")),
                    "scenes": scenes,
                },
                "compliance_hits": hits,
            }
        )
    if not items:
        raise ReviewError("该渲染任务没有可审片的成片")
    return {
        "job_id": str(manifest.get("job_id") or job_id),
        "created_at": str(manifest.get("created_at") or ""),
        "summary": manifest.get("summary") or {},
        "items": items,
    }


def _clean_feedback(record: dict[str, Any]) -> list[dict[str, Any]]:
    feedback = record.get("feedback") if isinstance(record.get("feedback"), list) else []
    return [
        {
            "id": str(item.get("id") or ""),
            "reviewer": str(item.get("reviewer") or ""),
            "decision": str(item.get("decision") or "comment"),
            "decision_label": _REVIEW_DECISIONS.get(str(item.get("decision") or ""), "评论"),
            "comment": str(item.get("comment") or ""),
            "created_at": str(item.get("created_at") or ""),
        }
        for item in feedback[:MAX_FEEDBACK]
        if isinstance(item, dict)
    ]


def _review_meta(record: dict[str, Any], *, include_feedback: bool = False) -> dict[str, Any]:
    feedback = _clean_feedback(record)
    logs = record.get("access_log") if isinstance(record.get("access_log"), list) else []
    clean_logs = [
        {"at": str(item.get("at") or ""), "ip": str(item.get("ip") or ""), "ua": str(item.get("ua") or "")}
        for item in logs[:MAX_ACCESS_LOG]
        if isinstance(item, dict)
    ]
    meta: dict[str, Any] = {
        "token": str(record.get("token") or ""),
        "job_id": str(record.get("job_id") or ""),
        "title": str(record.get("title") or ""),
        "note": str(record.get("note") or ""),
        "owner_name": str(record.get("owner_name") or ""),
        "created_at": str(record.get("created_at") or ""),
        "expires_at": str(record.get("expires_at") or ""),
        "revoked": bool(record.get("revoked")),
        "revoked_at": str(record.get("revoked_at") or ""),
        "expired": _is_expired(record) or bool(record.get("revoked")),
        "views": int(record.get("views") or 0),
        "protected": bool(record.get("password_hash")),
        "path": f"/review/{record.get('token', '')}",
        "feedback_count": len(feedback),
        "latest_feedback": feedback[0] if feedback else None,
        "last_viewed_at": str(record.get("last_viewed_at") or ""),
        "access_log": clean_logs,
    }
    if include_feedback:
        meta["feedback"] = feedback
    return meta


def create_review_share(
    job_id: str,
    *,
    owner_id: str,
    owner_name: str,
    title: str = "",
    note: str = "",
    expires_days: int = 7,
    password: str = "",
) -> dict[str, Any]:
    """为渲染任务创建审片分享链接；有效期 1~30 天，可选访问密码（1~32 位）。"""
    clean_job = str(job_id or "").strip()
    if not clean_job:
        raise ReviewError("请先指定要审片的渲染任务")
    snapshot = _snapshot_job(clean_job)
    days = max(1, min(int(expires_days or 7), 30))
    secret = (password or "").strip()[:32]
    clean_title = (title or "").strip()[:120] or f"审片：{snapshot['items'][0].get('name') or clean_job}"
    clean_note = (note or "").strip()[:500]
    now = dt.datetime.now()
    token = secrets.token_urlsafe(18)
    record: dict[str, Any] = {
        "token": token,
        "owner_id": owner_id,
        "owner_name": owner_name,
        "job_id": clean_job,
        "title": clean_title,
        "note": clean_note,
        "snapshot": snapshot,
        "feedback": [],
        "created_at": now.isoformat(timespec="seconds"),
        "expires_at": (now + dt.timedelta(days=days)).isoformat(timespec="seconds"),
        "revoked": False,
        "views": 0,
        "access_log": [],
    }
    if secret:
        record["password_hash"] = shares._hash_password(token, secret)
    with _LOCK:
        items, _ = _cleanup_reviews(_load_json_list(REVIEW_FILE, "items"), now)
        items.insert(0, record)
        _save_json_list(REVIEW_FILE, items, MAX_REVIEWS)
    return _review_meta(record, include_feedback=True)


def list_review_shares(job_id: str = "") -> list[dict[str, Any]]:
    """审片分享列表（创建人/管理员视角，带完整反馈）。"""
    with _LOCK:
        items = _load_json_list(REVIEW_FILE, "items")
        kept, removed = _cleanup_reviews(items)
        if removed:
            _save_json_list(REVIEW_FILE, kept, MAX_REVIEWS)
            items = kept
    clean_job = str(job_id or "").strip()
    visible = [item for item in items if not clean_job or str(item.get("job_id") or "") == clean_job]
    visible.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return [_review_meta(item, include_feedback=True) for item in visible]


def revoke_review_share(
    token: str,
    *,
    owner_id: str,
    is_admin: bool = False,
    allowed_owner_ids: set[str] | None = None,
) -> bool:
    with _LOCK:
        items = _load_json_list(REVIEW_FILE, "items")
        found = False
        for item in items:
            if item.get("token") != token:
                continue
            allowed = (
                is_admin
                or item.get("owner_id") == owner_id
                or (allowed_owner_ids is not None and item.get("owner_id") in allowed_owner_ids)
            )
            if not allowed:
                raise ReviewError("无权撤销该审片链接")
            item["revoked"] = True
            item.setdefault("revoked_at", dt.datetime.now().isoformat(timespec="seconds"))
            found = True
        if found:
            _save_json_list(REVIEW_FILE, items, MAX_REVIEWS)
        return found


def _get_active_record(
    token: str,
    *,
    password: str = "",
) -> dict[str, Any]:
    """读取仍有效的审片记录并校验密码（不记访问次数）。"""
    clean = (token or "").strip()
    if not clean or len(clean) > 128:
        raise ReviewError("审片链接不存在")
    presented = (password or "").strip()
    with _LOCK:
        items = _load_json_list(REVIEW_FILE, "items")
        record = next((item for item in items if item.get("token") == clean), None)
        if record is None:
            raise ReviewError("审片链接不存在或已被删除")
        if record.get("revoked"):
            raise ReviewError("审片链接已被撤销")
        if _is_expired(record):
            raise ReviewError("审片链接已过期，请联系分享人重新生成")
        stored_hash = str(record.get("password_hash") or "")
    if stored_hash:
        if not presented:
            raise ReviewPasswordRequired("该审片链接已设置访问密码，请输入后查看")
        if not shares._verify_password(clean, presented, stored_hash):
            raise ReviewPasswordInvalid("访问密码错误，请重新输入")
    return record


def get_public_review(
    token: str,
    *,
    touch: bool = True,
    password: str = "",
    ip: str = "",
    user_agent: str = "",
) -> dict[str, Any]:
    """公开读取审片快照；失效/撤销/密码错误抛 ReviewError 子类。"""
    record = _get_active_record(token, password=password)
    if touch:
        clean = token.strip()
        with _LOCK:
            items = _load_json_list(REVIEW_FILE, "items")
            current = next((item for item in items if item.get("token") == clean), None)
            if current is None or current.get("revoked") or _is_expired(current):
                raise ReviewError("审片链接不存在或已失效")
            now = dt.datetime.now()
            current["views"] = int(current.get("views") or 0) + 1
            current["last_viewed_at"] = now.isoformat(timespec="seconds")
            logs = current.get("access_log") if isinstance(current.get("access_log"), list) else []
            logs.insert(
                0,
                {
                    "at": current["last_viewed_at"],
                    "ip": str(ip or "")[:64],
                    "ua": str(user_agent or "")[:160],
                },
            )
            current["access_log"] = logs[:MAX_ACCESS_LOG]
            _save_json_list(REVIEW_FILE, items, MAX_REVIEWS)
            record = current
    snapshot = copy.deepcopy(record.get("snapshot") or {})
    return {
        "title": str(record.get("title") or ""),
        "note": str(record.get("note") or ""),
        "owner_name": str(record.get("owner_name") or ""),
        "created_at": str(record.get("created_at") or ""),
        "expires_at": str(record.get("expires_at") or ""),
        "views": int(record.get("views") or 0),
        "protected": bool(record.get("password_hash")),
        "job": snapshot,
        "feedback": _clean_feedback(record),
    }


def add_review_feedback(
    token: str,
    *,
    reviewer: str,
    decision: str,
    comment: str = "",
    password: str = "",
) -> dict[str, Any]:
    """评审人提交意见：通过 / 需修改 / 评论。"""
    clean_decision = str(decision or "").strip()
    if clean_decision not in _REVIEW_DECISIONS:
        raise ReviewError("审片结论仅支持 approve / reject / comment")
    clean_reviewer = str(reviewer or "").strip()[:30]
    if not clean_reviewer:
        raise ReviewError("请填写审片人称呼")
    clean_comment = str(comment or "").strip()[:500]
    if clean_decision == "reject" and not clean_comment:
        raise ReviewError("选择「需修改」时请填写修改意见")
    if clean_decision == "comment" and not clean_comment:
        raise ReviewError("请填写审片意见")
    _get_active_record(token, password=password)
    entry = {
        "id": f"rv_{secrets.token_hex(4)}",
        "reviewer": clean_reviewer,
        "decision": clean_decision,
        "comment": clean_comment,
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    clean = token.strip()
    with _LOCK:
        items = _load_json_list(REVIEW_FILE, "items")
        current = next((item for item in items if item.get("token") == clean), None)
        if current is None or current.get("revoked") or _is_expired(current):
            raise ReviewError("审片链接不存在或已失效")
        feedback = current.get("feedback") if isinstance(current.get("feedback"), list) else []
        feedback.insert(0, entry)
        current["feedback"] = feedback[:MAX_FEEDBACK]
        _save_json_list(REVIEW_FILE, items, MAX_REVIEWS)
        return {"ok": True, "feedback": _clean_feedback(current)}


def review_video_path(token: str, filename: str, *, password: str = "") -> Path | None:
    """公开审片视频文件：token 有效且密码正确时只允许审片快照里登记的成片。"""
    record = _get_active_record(token, password=password)
    snapshot = record.get("snapshot") if isinstance(record.get("snapshot"), dict) else {}
    allowed = {
        str(item.get("file") or "")
        for item in (snapshot.get("items") or [])
        if isinstance(item, dict) and item.get("file")
    }
    if str(filename or "") not in allowed:
        return None
    return video_render.job_video_path(str(record.get("job_id") or ""), str(filename or ""))


# ---------------------------------------------------------------- 投放数据回流
def _to_number(value: Any, field: str, *, integer: bool = False) -> float | int:
    if value in (None, ""):
        return 0 if integer else 0.0
    if isinstance(value, bool):
        raise ReviewError(f"{field} 必须是数字")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ReviewError(f"{field} 必须是数字") from exc
    if not (number >= 0) or number == float("inf"):
        raise ReviewError(f"{field} 不能为负数")
    if integer:
        if abs(number - round(number)) > 1e-9:
            raise ReviewError(f"{field} 必须是整数")
        return int(round(number))
    return round(number, 4)


def _compute_metrics(entry: dict[str, Any]) -> dict[str, Any]:
    impressions = int(entry.get("impressions") or 0)
    clicks = int(entry.get("clicks") or 0)
    conversions = int(entry.get("conversions") or 0)
    spend = float(entry.get("spend") or 0.0)
    revenue = float(entry.get("revenue") or 0.0)
    return {
        "impressions": impressions,
        "clicks": clicks,
        "conversions": conversions,
        "spend": round(spend, 2),
        "revenue": round(revenue, 2),
        "ctr": round(clicks / impressions, 6) if impressions else 0.0,
        "cvr": round(conversions / clicks, 6) if clicks else 0.0,
        "cpc": round(spend / clicks, 4) if clicks else 0.0,
        "cpa": round(spend / conversions, 4) if conversions else None,
        "roi": round(revenue / spend, 4) if spend else 0.0,
        "cpm": round(spend / impressions * 1000, 4) if impressions else 0.0,
    }


def _performance_public(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(entry.get("id") or ""),
        "job_id": str(entry.get("job_id") or ""),
        "file": str(entry.get("file") or ""),
        "name": str(entry.get("name") or ""),
        "platform": str(entry.get("platform") or "douyin"),
        "date_start": str(entry.get("date_start") or ""),
        "date_end": str(entry.get("date_end") or ""),
        "note": str(entry.get("note") or ""),
        "updated_by": str(entry.get("updated_by") or ""),
        "created_at": str(entry.get("created_at") or ""),
        "updated_at": str(entry.get("updated_at") or ""),
        "metrics": _compute_metrics(entry),
    }


def upsert_performance(payload: dict[str, Any], *, updated_by: str = "") -> dict[str, Any]:
    """按渲染任务 + 成片文件录入/更新投放数据（同任务同文件覆盖更新）。"""
    if not isinstance(payload, dict):
        raise ReviewError("投放数据必须是 JSON 对象")
    job_id = str(payload.get("job_id") or "").strip()
    if not job_id:
        raise ReviewError("请先指定渲染任务")
    manifest = video_render.get_job(job_id)
    if manifest is None:
        raise ReviewError(f"渲染任务不存在：{job_id}")
    items = [
        item
        for item in (manifest.get("items") or [])
        if isinstance(item, dict) and item.get("file")
    ]
    if not items:
        raise ReviewError("该渲染任务没有可关联的成片")
    file_name = str(payload.get("file") or "").strip()
    if not file_name:
        file_name = str(items[0].get("file") or "")
    target_item = next((item for item in items if str(item.get("file") or "") == file_name), None)
    if target_item is None:
        raise ReviewError("成片文件不属于该渲染任务")
    impressions = _to_number(payload.get("impressions"), "曝光次数", integer=True)
    clicks = _to_number(payload.get("clicks"), "点击次数", integer=True)
    conversions = _to_number(payload.get("conversions"), "转化数", integer=True)
    spend = _to_number(payload.get("spend"), "消耗")
    revenue = _to_number(payload.get("revenue"), "成交金额")
    if clicks > impressions:
        raise ReviewError("点击次数不能大于曝光次数")
    if conversions > clicks:
        raise ReviewError("转化数不能大于点击次数")
    now = dt.datetime.now().isoformat(timespec="seconds")
    record: dict[str, Any] = {
        "job_id": job_id,
        "file": file_name,
        "name": str(target_item.get("name") or file_name),
        "platform": str(payload.get("platform") or "douyin").strip()[:30] or "douyin",
        "date_start": str(payload.get("date_start") or "").strip()[:20],
        "date_end": str(payload.get("date_end") or "").strip()[:20],
        "note": str(payload.get("note") or "").strip()[:300],
        "impressions": impressions,
        "clicks": clicks,
        "conversions": conversions,
        "spend": spend,
        "revenue": revenue,
        "updated_by": str(updated_by or "")[:60],
        "updated_at": now,
    }
    with _LOCK:
        entries = _load_json_list(PERFORMANCE_FILE, "items")
        existing = next(
            (
                item
                for item in entries
                if item.get("job_id") == job_id and item.get("file") == file_name
            ),
            None,
        )
        if existing is not None:
            record["id"] = str(existing.get("id") or f"pf_{secrets.token_hex(4)}")
            record["created_at"] = str(existing.get("created_at") or now)
            entries = [item for item in entries if item is not existing]
        else:
            record["id"] = f"pf_{secrets.token_hex(4)}"
            record["created_at"] = now
        entries.insert(0, record)
        _save_json_list(PERFORMANCE_FILE, entries, MAX_PERFORMANCE)
    return _performance_public(record)


def _aggregate_performance(entries: list[dict[str, Any]]) -> dict[str, Any]:
    totals = {
        "impressions": sum(int(item.get("impressions") or 0) for item in entries),
        "clicks": sum(int(item.get("clicks") or 0) for item in entries),
        "conversions": sum(int(item.get("conversions") or 0) for item in entries),
        "spend": round(sum(float(item.get("spend") or 0.0) for item in entries), 2),
        "revenue": round(sum(float(item.get("revenue") or 0.0) for item in entries), 2),
        "count": len(entries),
    }
    totals.update(_compute_metrics(totals))
    return totals


def list_performance(job_id: str = "") -> dict[str, Any]:
    """投放回流列表与汇总；可按渲染任务过滤。"""
    entries = _load_json_list(PERFORMANCE_FILE, "items")
    clean_job = str(job_id or "").strip()
    if clean_job:
        entries = [item for item in entries if str(item.get("job_id") or "") == clean_job]
    entries.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    public = [_performance_public(item) for item in entries]
    return {
        "items": public,
        "summary": _aggregate_performance(entries[:MAX_PERFORMANCE]),
    }


def _render_material_id(job_id: str, file_name: str) -> str:
    """渲染成片在素材库中的 material_id（r_ 前缀，与 material_analysis 同一口径）。"""
    return material_analysis._render_id(str(job_id), str(file_name))  # noqa: SLF001


def _validate_render_file(job_id: str, file_name: str) -> None:
    manifest = video_render.get_job(str(job_id or ""))
    if manifest is None:
        raise ReviewError(f"渲染任务不存在：{job_id}")
    files = {
        str(item.get("file") or "")
        for item in (manifest.get("items") or [])
        if isinstance(item, dict) and item.get("file")
    }
    if str(file_name) not in files:
        raise ReviewError("成片文件不属于该渲染任务")


def get_performance_link(job_id: str, file_name: str) -> dict[str, Any]:
    """查询成片当前绑定的投放创意（经由素材库绑定表）。"""
    _validate_render_file(job_id, file_name)
    material_id = _render_material_id(job_id, file_name)
    binding = material_analysis.get_creative_binding(material_id)
    return {
        "ok": True,
        "job_id": str(job_id),
        "file": str(file_name),
        "material_id": material_id,
        "creative_id": (binding or {}).get("creative_id"),
        "creative_title": (binding or {}).get("title") or "",
    }


def set_performance_link(
    job_id: str, file_name: str, creative_id: int | None, *, title: str = ""
) -> dict[str, Any]:
    """绑定/解绑成片与投放创意：写素材库绑定表（素材分析侧同源生效）。"""
    _validate_render_file(job_id, file_name)
    material_id = _render_material_id(job_id, file_name)
    binding = material_analysis.set_creative_binding(
        material_id, creative_id, title=title
    )
    return {
        "ok": True,
        "job_id": str(job_id),
        "file": str(file_name),
        "material_id": material_id,
        "creative_id": (binding or {}).get("creative_id"),
        "creative_title": (binding or {}).get("title") or "",
    }


def _aspect_label(value: Any, render: Any) -> str:
    """从成片条目推导画幅标签（优先显式 aspect，其次按分辨率比例归类）。"""
    explicit = str(value or "").strip()
    if explicit:
        return explicit
    data = render if isinstance(render, dict) else {}
    try:
        width = int(data.get("width") or 0)
        height = int(data.get("height") or 0)
    except (TypeError, ValueError):
        width, height = 0, 0
    if width <= 0 or height <= 0:
        return "未知"
    ratio = width / height
    if 0.5 <= ratio <= 0.6:
        return "9:16"
    if 0.74 <= ratio <= 0.84:
        return "4:5"
    if 0.94 <= ratio <= 1.06:
        return "1:1"
    if ratio >= 1.6:
        return "16:9"
    return f"{width}×{height}"


def performance_insights() -> dict[str, Any]:
    """投放复盘洞察：成片排名、最佳/待优化、平台/画幅分组与确定性优化建议。"""
    entries = _load_json_list(PERFORMANCE_FILE, "items")
    public = [_performance_public(item) for item in entries]
    summary = _aggregate_performance(entries[:MAX_PERFORMANCE])
    generated_at = dt.datetime.now().isoformat(timespec="seconds")
    platform_labels = {
        "douyin": "抖音 / 巨量引擎",
        "qianchuan": "巨量千川",
        "tencent": "腾讯广告",
        "kuaishou": "快手磁力引擎",
        "generic": "其他 / 通用",
    }
    if not public:
        return {
            "generated_at": generated_at,
            "summary": summary,
            "ranking": [],
            "top": [],
            "bottom": [],
            "platforms": [],
            "aspects": [],
            "suggestions": [
                {
                    "level": "info",
                    "title": "还没有投放数据",
                    "detail": "先在「投放数据」页签录入成片的曝光、点击、转化、消耗与成交金额，再回来查看排名和复盘建议。",
                }
            ],
        }

    job_cache: dict[str, dict[str, Any] | None] = {}
    for rec in public:
        job_id = rec["job_id"]
        if job_id not in job_cache:
            job_cache[job_id] = video_render.get_job(job_id)
        manifest = job_cache.get(job_id) or {}
        target = next(
            (
                item
                for item in (manifest.get("items") or [])
                if isinstance(item, dict) and str(item.get("file") or "") == rec["file"]
            ),
            None,
        )
        target = target or {}
        public_story = target.get("storyboard") if isinstance(target.get("storyboard"), dict) else {}
        rec["aspect"] = _aspect_label(target.get("aspect"), target.get("render"))
        rec["template"] = str(public_story.get("name") or rec.get("name") or "")
        rec["platform_label"] = platform_labels.get(rec["platform"], rec["platform"] or "其他")

    def rank_key(rec: dict[str, Any]) -> tuple[Any, ...]:
        metrics = rec.get("metrics") or {}
        has_spend = 0 if float(metrics.get("spend") or 0) > 0 else 1
        return (
            has_spend,
            -float(metrics.get("roi") or 0),
            -float(metrics.get("ctr") or 0),
            -float(metrics.get("revenue") or 0),
            str(rec.get("name") or ""),
        )

    ranking = sorted(public, key=rank_key)
    for index, rec in enumerate(ranking, start=1):
        rec["rank"] = index
    paid = [rec for rec in ranking if float((rec.get("metrics") or {}).get("spend") or 0) > 0]
    top = paid[:3]
    bottom_pool = paid[1:] if len(paid) > 1 else []
    bottom = list(reversed(bottom_pool))[:3]

    metric_keys = ("impressions", "clicks", "conversions", "spend", "revenue", "ctr", "cvr", "cpc", "cpa", "roi", "cpm")

    def grouped(field: str) -> list[dict[str, Any]]:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for rec in public:
            key = str(rec.get(field) or "未知")
            buckets.setdefault(key, []).append(rec)
        rows: list[dict[str, Any]] = []
        for key, records in buckets.items():
            agg = _aggregate_performance([item["metrics"] for item in records])
            group = {
                "key": key,
                "count": agg["count"],
                "metrics": {name: agg.get(name) for name in metric_keys},
                "names": [str(item.get("name") or "") for item in records[:5]],
            }
            if field == "platform":
                group["label"] = platform_labels.get(key, key)
            else:
                group["label"] = key
            rows.append(group)
        rows.sort(
            key=lambda item: (
                -float((item.get("metrics") or {}).get("roi") or 0),
                -float((item.get("metrics") or {}).get("spend") or 0),
                str(item.get("key") or ""),
            )
        )
        return rows

    platforms = grouped("platform")
    aspects = grouped("aspect")

    suggestions: list[dict[str, Any]] = []
    if not paid:
        suggestions.append(
            {
                "level": "info",
                "title": "尚未录入消耗数据",
                "detail": "已录入曝光/点击数据，但消耗为 0，暂无法计算 ROI 与 CPA；补全消耗和成交金额后能给出更准确的复盘判断。",
            }
        )
    else:
        best = paid[0]
        best_m = best["metrics"]
        if best_m["roi"] >= 1.2:
            suggestions.append(
                {
                    "level": "good",
                    "title": f"最佳成片：{best['name']}（ROI {best_m['roi']:.2f}）",
                    "detail": f"消耗 {best_m['spend']:.2f} 元、成交 {best_m['revenue']:.2f} 元，CTR {best_m['ctr'] * 100:.2f}%、CVR {best_m['cvr'] * 100:.2f}%；建议保留为主推版本，小步追加预算并复用其开头钩子与卖点结构。",
                }
            )
        elif best_m["roi"] >= 1:
            suggestions.append(
                {
                    "level": "info",
                    "title": f"当前最佳成片接近保本：{best['name']}（ROI {best_m['roi']:.2f}）",
                    "detail": "建议先优化转化环节或提高客单价，再逐步放量；同时保留该版本作为对照基准。",
                }
            )
        else:
            suggestions.append(
                {
                    "level": "warn",
                    "title": f"最高 ROI 仍低于 1：{best['name']}（ROI {best_m['roi']:.2f}）",
                    "detail": "当前所有有消耗的成片均未回本，建议暂停放量，优先重做开头钩子、卖点顺序或优惠力度后再小预算测试。",
                }
            )
        if bottom:
            worst = bottom[0]
            worst_m = worst["metrics"]
            suggestions.append(
                {
                    "level": "warn",
                    "title": f"待优化成片：{worst['name']}（ROI {worst_m['roi']:.2f}）",
                    "detail": f"消耗 {worst_m['spend']:.2f} 元、成交 {worst_m['revenue']:.2f} 元、CTR {worst_m['ctr'] * 100:.2f}%、CVR {worst_m['cvr'] * 100:.2f}%；可对照最佳版本做 A/B 迭代，重点检查前 3 秒钩子与 CTA。",
                }
            )

    clickable = [rec for rec in paid if (rec.get("metrics") or {}).get("clicks", 0) > 0]
    if clickable:
        low_ctr = min(clickable, key=lambda rec: float(rec["metrics"].get("ctr") or 0))
        if float(low_ctr["metrics"]["ctr"]) < 0.01:
            suggestions.append(
                {
                    "level": "warn",
                    "title": f"点击率偏低：{low_ctr['name']}（CTR {low_ctr['metrics']['ctr'] * 100:.2f}%）",
                    "detail": "低于 1% 说明素材吸引力不足，建议优先改封面、首镜标题和前 3 秒钩子文案，再重新渲染做小流量测试。",
                }
            )
        low_cvr = min(clickable, key=lambda rec: float(rec["metrics"].get("cvr") or 0))
        if float(low_cvr["metrics"]["cvr"]) < 0.02:
            suggestions.append(
                {
                    "level": "warn",
                    "title": f"转化率偏低：{low_cvr['name']}（CVR {low_cvr['metrics']['cvr'] * 100:.2f}%）",
                    "detail": "点击后转化不足 2%，建议检查卖点是否兑现、结尾 CTA 与优惠信息是否清晰，并与落地页/商品详情保持一致。",
                }
            )

    if float(summary.get("spend") or 0) > 0:
        total_roi = float(summary.get("roi") or 0)
        if total_roi < 1:
            suggestions.append(
                {
                    "level": "danger",
                    "title": f"整体投产为负：ROI {total_roi:.2f}",
                    "detail": f"累计消耗 {float(summary.get('spend') or 0):.2f} 元、成交 {float(summary.get('revenue') or 0):.2f} 元；建议先收缩低效版本预算，集中测试 ROI 最高的 1~2 条素材。",
                }
            )
        elif total_roi >= 1.2:
            suggestions.append(
                {
                    "level": "good",
                    "title": f"整体投放健康：ROI {total_roi:.2f}",
                    "detail": f"累计消耗 {float(summary.get('spend') or 0):.2f} 元、成交 {float(summary.get('revenue') or 0):.2f} 元；可复制高 ROI 版本的结构化模板做批量变体。",
                }
            )

    paid_aspects = [row for row in aspects if float((row.get("metrics") or {}).get("spend") or 0) > 0]
    if len(paid_aspects) >= 2:
        best_aspect = paid_aspects[0]
        best_aspect_m = best_aspect["metrics"]
        suggestions.append(
            {
                "level": "info",
                "title": f"画幅建议：{best_aspect['label']} 平均 ROI 最高（{best_aspect_m['roi']:.2f}）",
                "detail": f"该画幅 {best_aspect['count']} 条成片平均 CTR {best_aspect_m['ctr'] * 100:.2f}%、CVR {best_aspect_m['cvr'] * 100:.2f}%；建议优先在表现更好的画幅上加投预算。",
            }
        )
    paid_platforms = [row for row in platforms if float((row.get("metrics") or {}).get("spend") or 0) > 0]
    if len(paid_platforms) >= 2:
        best_platform = paid_platforms[0]
        best_platform_m = best_platform["metrics"]
        suggestions.append(
            {
                "level": "info",
                "title": f"平台建议：{best_platform['label']} 平均 ROI 最高（{best_platform_m['roi']:.2f}）",
                "detail": f"该平台 {best_platform['count']} 条成片，平均 CTR {best_platform_m['ctr'] * 100:.2f}%；如需跨平台分配预算，可优先倾斜到该平台。",
            }
        )

    return {
        "generated_at": generated_at,
        "summary": summary,
        "ranking": ranking,
        "top": top,
        "bottom": bottom,
        "platforms": platforms,
        "aspects": aspects,
        "suggestions": suggestions,
    }


def delete_performance(record_id: str) -> bool:
    clean = str(record_id or "").strip()
    if not clean:
        return False
    with _LOCK:
        entries = _load_json_list(PERFORMANCE_FILE, "items")
        kept = [item for item in entries if str(item.get("id") or "") != clean]
        if len(kept) == len(entries):
            return False
        _save_json_list(PERFORMANCE_FILE, kept, MAX_PERFORMANCE)
        return True


# ---------------------------------------------------------------- 版本对比
_RENDER_FIELDS: list[tuple[str, str]] = [
    ("width", "画面宽度"),
    ("height", "画面高度"),
    ("fps", "帧率"),
    ("target_duration", "成片时长"),
    ("size_bytes", "文件大小"),
    ("voiceover_count", "口播镜数"),
    ("scenes", "镜头数"),
]
_STORY_FIELDS: list[tuple[str, str]] = [
    ("name", "分镜名称"),
    ("width", "分镜宽度"),
    ("height", "分镜高度"),
    ("fps", "分镜帧率"),
    ("total_duration", "分镜总时长"),
    ("has_bgm", "BGM"),
    ("has_voiceover", "口播"),
]
_SCENE_FIELDS: list[tuple[str, str]] = [
    ("duration", "时长"),
    ("title", "主标题"),
    ("subtitle", "字幕"),
    ("voiceover", "口播文案"),
    ("voice", "音色"),
    ("transition", "转场"),
    ("background", "背景类型"),
    ("has_audio", "音轨"),
]


def _same_value(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return bool(left) == bool(right)
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return abs(float(left) - float(right)) <= 0.001
    return (left or "") == (right or "")


def _compare_storyboards(
    base: dict[str, Any], target: dict[str, Any]
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for field, label in _STORY_FIELDS:
        before, after = base.get(field), target.get(field)
        if not _same_value(before, after):
            changes.append(
                {"scope": "storyboard", "field": field, "label": label, "before": before, "after": after}
            )
    base_tts = base.get("tts") if isinstance(base.get("tts"), dict) else {}
    target_tts = target.get("tts") if isinstance(target.get("tts"), dict) else {}
    for key, label in (("voice", "配音音色"), ("rate", "配音语速")):
        before, after = base_tts.get(key), target_tts.get(key)
        if not _same_value(before, after):
            changes.append(
                {"scope": "storyboard", "field": f"tts.{key}", "label": label, "before": before, "after": after}
            )
    base_scenes = base.get("scenes") if isinstance(base.get("scenes"), list) else []
    target_scenes = target.get("scenes") if isinstance(target.get("scenes"), list) else []
    max_scenes = max(len(base_scenes), len(target_scenes))
    for index in range(max_scenes):
        left = base_scenes[index] if index < len(base_scenes) and isinstance(base_scenes[index], dict) else None
        right = target_scenes[index] if index < len(target_scenes) and isinstance(target_scenes[index], dict) else None
        if left is None or right is None:
            changes.append(
                {
                    "scope": "scene",
                    "scene": index + 1,
                    "field": "exists",
                    "label": "镜头",
                    "before": "存在" if left is not None else "无",
                    "after": "存在" if right is not None else "无",
                }
            )
            continue
        for field, label in _SCENE_FIELDS:
            before, after = left.get(field), right.get(field)
            if not _same_value(before, after):
                changes.append(
                    {
                        "scope": "scene",
                        "scene": index + 1,
                        "field": field,
                        "label": label,
                        "before": before,
                        "after": after,
                    }
                )
    return changes


def _compare_performance(
    base_entry: dict[str, Any] | None, target_entry: dict[str, Any] | None
) -> dict[str, Any] | None:
    if base_entry is None and target_entry is None:
        return None
    base_metrics = base_entry.get("metrics") if base_entry else None
    target_metrics = target_entry.get("metrics") if target_entry else None
    delta: dict[str, Any] = {}
    if base_metrics and target_metrics:
        for key in ("ctr", "cvr", "cpc", "cpa", "roi", "cpm"):
            left, right = base_metrics.get(key), target_metrics.get(key)
            if isinstance(left, (int, float)) and isinstance(right, (int, float)):
                delta[key] = round(float(right) - float(left), 6)
    return {"base": base_entry, "target": target_entry, "delta": delta}


def _public_job(manifest: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for raw in manifest.get("items") or []:
        if not isinstance(raw, dict):
            continue
        items.append(
            {
                "name": str(raw.get("name") or ""),
                "file": str(raw.get("file") or ""),
                "ok": bool(raw.get("ok")),
                "error": str(raw.get("error") or ""),
                "aspect": str(raw.get("aspect") or ""),
                "render": raw.get("render") or {},
                "validation": {
                    "ok": bool((raw.get("validation") or {}).get("ok")),
                    "errors": list((raw.get("validation") or {}).get("errors") or [])[:5],
                },
                "storyboard": raw.get("storyboard") or {},
            }
        )
    return {
        "job_id": str(manifest.get("job_id") or ""),
        "created_at": str(manifest.get("created_at") or ""),
        "summary": manifest.get("summary") or {"total": 0, "ok": 0, "failed": 0},
        "items": items,
    }


def compare_jobs(base_job_id: str, target_job_id: str) -> dict[str, Any]:
    """对比两个渲染任务：成片参数、分镜文本/镜头差异与投放回流数据。"""
    base_id = str(base_job_id or "").strip()
    target_id = str(target_job_id or "").strip()
    if not base_id or not target_id:
        raise ReviewError("请提供基准版本和对比版本两个渲染任务")
    base_manifest = video_render.get_job(base_id)
    if base_manifest is None:
        raise ReviewError(f"基准版本不存在：{base_id}")
    target_manifest = video_render.get_job(target_id)
    if target_manifest is None:
        raise ReviewError(f"对比版本不存在：{target_id}")
    base_job = _public_job(base_manifest)
    target_job = _public_job(target_manifest)
    perf_entries = _load_json_list(PERFORMANCE_FILE, "items")
    perf_map = {
        (str(item.get("job_id") or ""), str(item.get("file") or "")): _performance_public(item)
        for item in perf_entries
    }
    base_items = base_job["items"]
    target_items = target_job["items"]
    item_results: list[dict[str, Any]] = []
    total_changes = 0
    total_scene_changes = 0
    for index in range(max(len(base_items), len(target_items))):
        left = base_items[index] if index < len(base_items) else None
        right = target_items[index] if index < len(target_items) else None
        changes: list[dict[str, Any]] = []
        if left is not None and right is not None:
            for field, label in _RENDER_FIELDS:
                before = (left.get("render") or {}).get(field)
                after = (right.get("render") or {}).get(field)
                if not _same_value(before, after):
                    changes.append(
                        {"scope": "render", "field": field, "label": label, "before": before, "after": after}
                    )
            if bool(left.get("ok")) != bool(right.get("ok")):
                changes.append(
                    {
                        "scope": "render",
                        "field": "ok",
                        "label": "成片校验",
                        "before": "通过" if left.get("ok") else "未通过",
                        "after": "通过" if right.get("ok") else "未通过",
                    }
                )
            if left.get("aspect") != right.get("aspect"):
                changes.append(
                    {
                        "scope": "render",
                        "field": "aspect",
                        "label": "画幅",
                        "before": left.get("aspect") or "原始画幅",
                        "after": right.get("aspect") or "原始画幅",
                    }
                )
            story_changes = _compare_storyboards(
                left.get("storyboard") or {}, right.get("storyboard") or {}
            )
            changes.extend(story_changes)
        else:
            story_changes = []
        scene_changes = [item for item in changes if item.get("scope") == "scene"]
        if left is None or right is None:
            changes = [
                {
                    "scope": "item",
                    "field": "exists",
                    "label": "成片条数",
                    "before": left.get("name") if left else "无",
                    "after": right.get("name") if right else "无",
                }
            ]
            scene_changes = []
        total_changes += len(changes)
        total_scene_changes += len(scene_changes)
        base_file = str((left or {}).get("file") or "")
        target_file = str((right or {}).get("file") or "")
        base_perf = perf_map.get((base_id, base_file)) if base_file else None
        target_perf = perf_map.get((target_id, target_file)) if target_file else None
        key = (
            str((right or left or {}).get("aspect") or "")
            or f"item_{index + 1}"
        )
        item_results.append(
            {
                "index": index,
                "key": key,
                "name": str((right or left or {}).get("name") or ""),
                "base_file": base_file,
                "target_file": target_file,
                "base_item": left,
                "target_item": right,
                "changes": changes,
                "scene_changes": scene_changes,
                "performance": _compare_performance(base_perf, target_perf),
            }
        )
    return {
        "same": total_changes == 0,
        "base": base_job,
        "target": target_job,
        "items": item_results,
        "summary": {
            "base_job_id": base_id,
            "target_job_id": target_id,
            "change_count": total_changes,
            "scene_change_count": total_scene_changes,
            "item_count": len(item_results),
        },
    }
