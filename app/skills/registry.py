"""技能注册表：扫描 app/skills/library/*/SKILL.md 并按关键词路由。"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import yaml

from app.config import BASE_DIR, get_settings, update_runtime_settings
from app.core.meta_store import load_metrics_config
from app.skills.base import Skill

logger = logging.getLogger(__name__)

LIBRARY_DIR = Path(__file__).parent / "library"
# 自动学习生成的技能先落待审核区（M11）：不在 LIBRARY_DIR 一级目录下，不会进入路由
PENDING_DIR = LIBRARY_DIR / "_pending"
SKILL_TRASH_DIR = BASE_DIR / "config" / "skill_trash"
SKILL_TRASH_INDEX = BASE_DIR / "config" / "skill_trash_index.json"
SKILL_TRASH_RETENTION_DAYS = 30
SKILL_VERSIONS_DIR = BASE_DIR / "config" / "skill_versions"
SKILL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
SKILL_VERSION_KEEP = 20


def _parse_skill(path: Path) -> Skill | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("读取技能文件失败 %s: %s", path, exc)
        return None

    if not raw.lstrip().startswith("---"):
        logger.warning("技能文件缺少 front matter：%s", path)
        return None

    parts = raw.split("---", 2)
    if len(parts) < 3:
        logger.warning("技能文件 front matter 不完整：%s", path)
        return None

    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as exc:
        logger.warning("技能元数据解析失败 %s: %s", path, exc)
        return None
    if not isinstance(meta, dict):
        logger.warning("技能元数据不是对象：%s", path)
        return None

    name = str(meta.get("name") or path.parent.name).strip()
    keywords = tuple(
        str(item).strip() for item in (meta.get("keywords") or []) if str(item).strip()
    )
    if not name or not keywords:
        logger.warning("技能缺少 name/keywords，已跳过：%s", path)
        return None

    try:
        priority = int(meta.get("priority") or 0)
    except (TypeError, ValueError):
        priority = 0

    return Skill(
        name=name,
        title=str(meta.get("title") or name),
        description=str(meta.get("description") or "").strip(),
        keywords=keywords,
        priority=priority,
        guidance=parts[2].strip(),
        source=str(path),
        auto=bool(meta.get("auto")),
    )


@lru_cache(maxsize=1)
def load_skills() -> tuple[Skill, ...]:
    if not LIBRARY_DIR.exists():
        return ()
    include_auto = os.getenv("SKILL_LOAD_AUTO", "1") != "0"
    skills = [
        skill
        for path in sorted(LIBRARY_DIR.glob("*/SKILL.md"))
        if (skill := _parse_skill(path)) is not None
        and (include_auto or not skill.auto)
    ]
    return tuple(sorted(skills, key=lambda item: (-item.priority, item.name)))


def _disabled_names() -> set[str]:
    """读取运行时配置中被停用的技能名；配置不可用时视为全部启用。"""
    try:
        return {str(item) for item in (get_settings().disabled_skills or [])}
    except Exception:  # pragma: no cover - 配置异常时不影响路由
        return set()


@lru_cache(maxsize=1)
def _metric_words() -> frozenset[str]:
    """指标口径里出现过的词（key/中文名/别名），用于识别“只堆指标”的自动技能。"""
    words: set[str] = set()
    for key, meta in load_metrics_config().items():
        words.add(str(key).lower())
        words.add(str(meta.get("display_name", "")).lower())
        for alias in meta.get("aliases") or []:
            words.add(str(alias).lower())
    return frozenset(word for word in words if word)


def select_skill(question: str) -> Skill | None:
    """返回得分最高的技能；无命中返回 None。"""
    text = (question or "").strip()
    if not text:
        return None

    disabled = _disabled_names()
    metric_words = _metric_words()
    best: Skill | None = None
    best_score = 0
    for skill in load_skills():
        if skill.name in disabled:
            continue
        # 自动学习技能必须有维度/指标以外的意图词，否则不参与路由
        if skill.auto and not skill.has_specific_keyword(metric_words):
            continue
        # 指标口径词同样不参与打分：否则“各创意的消耗和线索成本”会被指标词带分
        score = skill.score(text, metric_words)
        if score <= 0:
            continue
        if score > best_score or (
            score == best_score and best is not None and skill.priority > best.priority
        ):
            best, best_score = skill, score
    return best


def _relative_source(path: str) -> str:
    try:
        return Path(path).resolve().relative_to(BASE_DIR).as_posix()
    except (OSError, ValueError):
        return path


def _skill_version(path: str) -> str:
    try:
        import hashlib

        return hashlib.sha1(Path(path).read_bytes()).hexdigest()[:8]
    except OSError:
        return ""


def _skill_payload(skill: Skill, enabled: bool = True) -> dict[str, object]:
    return {
        "name": skill.name,
        "title": skill.title,
        "description": skill.description,
        "keywords": list(skill.keywords),
        "priority": skill.priority,
        "enabled": enabled,
        "guidance": skill.guidance,
        "source": _relative_source(skill.source),
        "auto": skill.auto,
        # 技能内容版本（M11）：回答引用技能时可展示来源与版本
        "version": _skill_version(skill.source),
    }


def list_skills() -> list[dict[str, object]]:
    disabled = _disabled_names()
    return [
        _skill_payload(skill, enabled=skill.name not in disabled) for skill in load_skills()
    ]


def get_skill_payload(name: str) -> dict[str, object] | None:
    """按技能名取公开信息（来源/版本/是否自动学习），供回答引用展示（M11）。"""
    disabled = _disabled_names()
    for skill in load_skills():
        if skill.name == name:
            return _skill_payload(skill, enabled=skill.name not in disabled)
    return None


def reload_skills() -> None:
    load_skills.cache_clear()


def _pending_skill_name(dir_name: str) -> str:
    """待审核目录名 auto_<name> → 技能名 name。"""
    return dir_name[5:] if dir_name.startswith("auto_") else dir_name


def list_pending_skills() -> list[dict[str, object]]:
    """待审核的自动学习技能（M11）：不影响路由；审核通过后才迁入技能库。"""
    if not PENDING_DIR.is_dir():
        return []
    items: list[dict[str, object]] = []
    for directory in sorted(PENDING_DIR.glob("auto_*")):
        skill = _parse_skill(directory / "SKILL.md")
        if skill is None:
            continue
        payload = _skill_payload(skill, enabled=False)
        payload["pending"] = True
        payload["dir_name"] = directory.name
        items.append(payload)
    return items


def approve_pending_skill(dir_name: str) -> dict[str, object]:
    """审核通过待审核技能：迁入技能库并立即参与路由。"""
    if not re.match(r"^auto_[a-z][a-z0-9_]{1,63}$", dir_name or ""):
        raise ValueError("待审核技能标识不合法")
    source = PENDING_DIR / dir_name
    if not (source / "SKILL.md").is_file():
        raise FileNotFoundError("待审核技能不存在")
    target = LIBRARY_DIR / dir_name
    if target.exists():
        raise FileExistsError("技能库中已存在同名技能")
    shutil.move(str(source), str(target))
    reload_skills()
    # 直接解析迁移后的 SKILL.md：不受 SKILL_LOAD_AUTO 等路由加载开关影响
    skill = _parse_skill(target / "SKILL.md")
    if skill is None:
        raise ValueError("待审核技能解析失败，请检查内容")
    return _skill_payload(skill, enabled=skill.name not in _disabled_names())


def reject_pending_skill(dir_name: str) -> bool:
    """丢弃待审核技能（审核不通过）：直接从待审核区删除。"""
    if not re.match(r"^auto_[a-z][a-z0-9_]{1,63}$", dir_name or ""):
        raise ValueError("待审核技能标识不合法")
    source = PENDING_DIR / dir_name
    if not source.is_dir():
        return False
    shutil.rmtree(source, ignore_errors=True)
    return True


def _now() -> datetime:
    return datetime.now()


def _read_trash_index() -> list[dict[str, object]]:
    try:
        data = json.loads(SKILL_TRASH_INDEX.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get("name")]


def _write_trash_index(entries: list[dict[str, object]]) -> None:
    SKILL_TRASH_INDEX.parent.mkdir(parents=True, exist_ok=True)
    SKILL_TRASH_INDEX.write_text(
        json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _trash_path(entry: dict[str, object]) -> Path:
    return SKILL_TRASH_DIR / str(entry.get("dir_name") or entry.get("name") or "")


def _remove_trash_files(entry: dict[str, object]) -> None:
    path = _trash_path(entry)
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _drop_expired_trash(
    entries: list[dict[str, object]],
) -> tuple[list[dict[str, object]], int]:
    deadline = _now() - timedelta(days=SKILL_TRASH_RETENTION_DAYS)
    kept: list[dict[str, object]] = []
    removed = 0
    for entry in entries:
        try:
            expired = datetime.fromisoformat(str(entry.get("deleted_at"))) < deadline
        except ValueError:
            expired = True
        if expired:
            _remove_trash_files(entry)
            removed += 1
            continue
        kept.append(entry)
    return kept, removed


def list_trashed_skills() -> list[dict[str, object]]:
    """回收站技能列表；读取时顺带清理超过保留期的目录。"""
    entries, removed = _drop_expired_trash(_read_trash_index())
    if removed:
        _write_trash_index(entries)
    return sorted(entries, key=lambda item: str(item.get("deleted_at")), reverse=True)


def trash_skill(name: str) -> bool:
    """把技能目录移入回收站，保留 30 天，期间可恢复。"""
    skill = next((item for item in load_skills() if item.name == name), None)
    if skill is None:
        return False

    source_dir = Path(skill.source).parent
    SKILL_TRASH_DIR.mkdir(parents=True, exist_ok=True)
    target = SKILL_TRASH_DIR / source_dir.name
    if target.exists():
        target = SKILL_TRASH_DIR / f"{source_dir.name}_{int(time.time())}"
    shutil.move(str(source_dir), str(target))

    entries = [item for item in _read_trash_index() if item.get("name") != name]
    entries.append(
        {
            **_skill_payload(skill),
            "dir_name": target.name,
            "deleted_at": _now().isoformat(timespec="seconds"),
        }
    )
    _write_trash_index(entries)
    reload_skills()

    disabled = _disabled_names()
    if name in disabled:
        update_runtime_settings({"disabled_skills": sorted(disabled - {name})})
    return True


def restore_skill(name: str) -> dict[str, object] | None:
    """从回收站恢复技能目录，并重新扫描注册表。"""
    entries = _read_trash_index()
    entry = next((item for item in entries if item.get("name") == name), None)
    if entry is None:
        return None

    source = _trash_path(entry)
    if not source.is_dir():
        _write_trash_index([item for item in entries if item is not entry])
        return None

    target = LIBRARY_DIR / source.name
    if target.exists():
        target = LIBRARY_DIR / f"{source.name}_{int(time.time())}"
    shutil.move(str(source), str(target))
    _write_trash_index([item for item in entries if item is not entry])
    reload_skills()

    skill = _parse_skill(target / "SKILL.md")
    if skill is not None:
        return _skill_payload(skill)
    return {key: value for key, value in entry.items() if key not in {"dir_name", "deleted_at"}}


def purge_skill(name: str) -> bool:
    """彻底删除回收站中的技能目录。"""
    entries = _read_trash_index()
    entry = next((item for item in entries if item.get("name") == name), None)
    if entry is None:
        return False
    _remove_trash_files(entry)
    _write_trash_index([item for item in entries if item is not entry])
    return True


def empty_skill_trash() -> int:
    """清空技能回收站，返回清理数量。"""
    entries = _read_trash_index()
    if not entries:
        return 0
    for entry in entries:
        _remove_trash_files(entry)
    _write_trash_index([])
    return len(entries)


def _skill_dir(name: str) -> Path:
    """技能名必须符合白名单正则，避免路径穿越写库。"""
    if not SKILL_NAME_RE.match(name or ""):
        raise ValueError("技能标识只能包含小写字母、数字与下划线，且以字母开头（2~64 位）")
    return LIBRARY_DIR / name


def _render_skill_md(
    *, name: str, title: str, description: str, keywords: list[str], priority: int,
    guidance: str, auto: bool = False,
) -> str:
    meta: dict[str, object] = {
        "name": name,
        "title": (title or name).strip()[:80],
        "description": (description or "").strip()[:500],
        "keywords": [str(item).strip() for item in keywords if str(item).strip()][:30],
        "priority": int(priority),
    }
    if auto:
        meta["auto"] = True
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    body = (guidance or "").strip()
    return f"---\n{front}\n---\n\n{body}\n"


def _backup_skill_version(name: str, raw: str) -> None:
    if not raw.strip():
        return
    folder = SKILL_VERSIONS_DIR / name
    folder.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y%m%d_%H%M%S_%f")
    (folder / f"{stamp}.md").write_text(raw, encoding="utf-8")
    files = sorted(folder.glob("*.md"))
    for old in files[:-SKILL_VERSION_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass


def list_skill_versions(name: str) -> list[dict[str, object]]:
    """技能历史版本（最新在前），仅管理员可查。"""
    folder = SKILL_VERSIONS_DIR / name
    if not folder.is_dir() or not SKILL_NAME_RE.match(name or ""):
        return []
    items: list[dict[str, object]] = []
    for path in sorted(folder.glob("*.md"), reverse=True):
        try:
            raw = path.read_text(encoding="utf-8")
            stat = path.stat()
        except OSError:
            continue
        items.append(
            {
                "version": path.stem,
                "size": stat.st_size,
                "created_at": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "preview": raw[:160],
            }
        )
    return items


def restore_skill_version(name: str, version: str) -> dict[str, object]:
    """回滚到指定历史版本：先备份当前内容，再覆盖 SKILL.md 并重载。"""
    if not SKILL_NAME_RE.match(name or ""):
        raise ValueError("技能标识不合法")
    if not re.match(r"^[0-9_]+$", version or ""):
        raise ValueError("版本号格式不正确")
    folder = SKILL_VERSIONS_DIR / name
    source = folder / f"{version}.md"
    if not source.is_file():
        raise FileNotFoundError("该历史版本不存在")
    target = _skill_dir(name) / "SKILL.md"
    if not target.is_file():
        raise FileNotFoundError("技能不存在")
    current = target.read_text(encoding="utf-8")
    restored = source.read_text(encoding="utf-8")
    if not restored.lstrip().startswith("---"):
        raise ValueError("历史版本内容无效，无法回滚")
    _backup_skill_version(name, current)
    target.write_text(restored, encoding="utf-8")
    reload_skills()
    skill = next((item for item in load_skills() if item.name == name), None)
    if skill is None:
        raise ValueError("回滚后的技能无法解析，请检查内容")
    return _skill_payload(skill, enabled=name not in _disabled_names())


def save_skill(
    name: str,
    *,
    title: str | None = None,
    description: str | None = None,
    keywords: list[str] | None = None,
    priority: int | None = None,
    guidance: str | None = None,
    enabled: bool | None = None,
    create: bool = False,
) -> dict[str, object]:
    """在线新建或编辑技能：写入 SKILL.md 并保留上一版本，支持启停。"""
    dir_path = _skill_dir(name)
    current = next((item for item in load_skills() if item.name == name), None)
    if create and current is not None:
        raise FileExistsError("同名技能已存在")
    if not create and current is None:
        raise FileNotFoundError("技能不存在")
    if current is None and dir_path.exists():
        raise FileExistsError("同名技能目录已存在")

    if create or guidance is not None or title is not None or keywords is not None or description is not None or priority is not None:
        base = (
            {
                "title": current.title,
                "description": current.description,
                "keywords": list(current.keywords),
                "priority": current.priority,
                "guidance": current.guidance,
                "auto": current.auto,
            }
            if current is not None
            else {"title": name, "description": "", "keywords": [], "priority": 0, "guidance": "", "auto": False}
        )
        new_title = base["title"] if title is None else title
        new_desc = base["description"] if description is None else description
        new_keywords = base["keywords"] if keywords is None else keywords
        new_priority = base["priority"] if priority is None else priority
        new_guidance = base["guidance"] if guidance is None else guidance
        if not str(new_title).strip():
            raise ValueError("技能标题不能为空")
        if not [str(item).strip() for item in new_keywords if str(item).strip()]:
            raise ValueError("至少填写一个触发关键词")
        if not str(new_guidance).strip():
            raise ValueError("技能指引正文不能为空")
        raw = _render_skill_md(
            name=name, title=str(new_title), description=str(new_desc),
            keywords=[str(item) for item in new_keywords], priority=int(new_priority),
            guidance=str(new_guidance), auto=bool(base["auto"]),
        )
        dir_path.mkdir(parents=True, exist_ok=True)
        skill_file = dir_path / "SKILL.md"
        if skill_file.is_file():
            _backup_skill_version(name, skill_file.read_text(encoding="utf-8"))
        skill_file.write_text(raw, encoding="utf-8")
        reload_skills()

    if enabled is not None:
        disabled = _disabled_names()
        if enabled:
            disabled.discard(name)
        else:
            disabled.add(name)
        update_runtime_settings({"disabled_skills": sorted(disabled)})

    saved = next((item for item in load_skills() if item.name == name), None)
    if saved is None:
        raise ValueError("技能保存后解析失败，请检查 front matter 与关键词")
    return _skill_payload(saved, enabled=name not in _disabled_names())
