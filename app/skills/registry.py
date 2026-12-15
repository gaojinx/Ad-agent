"""技能注册表：扫描 app/skills/library/*/SKILL.md 并按关键词路由。"""

from __future__ import annotations

import json
import logging
import os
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
SKILL_TRASH_DIR = BASE_DIR / "config" / "skill_trash"
SKILL_TRASH_INDEX = BASE_DIR / "config" / "skill_trash_index.json"
SKILL_TRASH_RETENTION_DAYS = 30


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
    }


def list_skills() -> list[dict[str, object]]:
    disabled = _disabled_names()
    return [
        _skill_payload(skill, enabled=skill.name not in disabled) for skill in load_skills()
    ]


def reload_skills() -> None:
    load_skills.cache_clear()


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
