"""项目内技能系统。

新增技能只需在 app/skills/library/<name>/SKILL.md 写 front matter
与指引正文，无需改代码。
"""

from app.skills.base import Skill
from app.skills.registry import (
    empty_skill_trash,
    list_skill_versions,
    list_skills,
    list_trashed_skills,
    load_skills,
    purge_skill,
    reload_skills,
    restore_skill,
    restore_skill_version,
    save_skill,
    select_skill,
    trash_skill,
)

__all__ = [
    "Skill",
    "empty_skill_trash",
    "list_skills",
    "list_skill_versions",
    "list_trashed_skills",
    "load_skills",
    "purge_skill",
    "reload_skills",
    "restore_skill",
    "restore_skill_version",
    "save_skill",
    "select_skill",
    "trash_skill",
]
