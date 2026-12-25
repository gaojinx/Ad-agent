"""从成功对话中自动提炼可复用技能。

约束：
- 只在 LLM 可用、问题未命中已有技能、SQL 有效且有结果时尝试；
- 后台线程执行，不阻塞对话响应；
- 限频、限量、与已有技能去重，避免技能库膨胀；
- 生成的 SKILL.md 带 auto: true，可随时在技能页停用。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from app.config import get_settings
from app.core.llm import extract_json_any, llm_client, render_prompt
from app.skills.registry import LIBRARY_DIR, PENDING_DIR, list_pending_skills, load_skills, reload_skills

logger = logging.getLogger(__name__)

MAX_AUTO_SKILLS = 20
MIN_INTERVAL_SEC = 300
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,39}$")

_lock = threading.Lock()
_last_run = 0.0
_seen_questions: set[str] = set()


@dataclass(frozen=True)
class LearnedSkill:
    name: str
    title: str
    description: str
    keywords: tuple[str, ...]
    guidance: str
    question: str


def _auto_skill_count() -> int:
    return len(list(LIBRARY_DIR.glob("auto_*/SKILL.md")))


def _summary(rows: list[dict[str, Any]]) -> str:
    try:
        return json.dumps(rows[:5], ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(rows[:5])


def _build_skill(insight: dict[str, Any], question: str) -> LearnedSkill | None:
    """校验收敛模型输出，避免写入脏技能。"""
    if not insight.get("should_learn"):
        return None

    name = str(insight.get("name", "")).strip().lower()
    if not _NAME_RE.match(name):
        return None

    existing = load_skills()
    if any(skill.name == name for skill in existing):
        return None
    pending = list_pending_skills()
    if any(skill.get("name") == name for skill in pending):
        return None

    keywords = tuple(
        dict.fromkeys(
            str(item).strip() for item in (insight.get("keywords") or []) if str(item).strip()
        )
    )
    keywords = keywords[:6]
    if len(keywords) < 2 or any(len(word) < 2 for word in keywords):
        return None

    # 与已有技能（含待审核）关键词高度重合时视为重复
    for skill in existing:
        if len(set(keywords) & set(skill.keywords)) >= 3:
            return None
    for skill in pending:
        if len(set(keywords) & set(skill.get("keywords") or [])) >= 3:
            return None

    raw_guidance = insight.get("guidance", "")
    if isinstance(raw_guidance, list):
        guidance = "\n".join(
            f"- {str(item).strip()}" for item in raw_guidance if str(item).strip()
        )
    else:
        guidance = str(raw_guidance).strip()
    if len(guidance) < 20:
        return None

    title = str(insight.get("title") or name).strip()[:12]
    description = str(insight.get("description") or "").strip()[:60]
    return LearnedSkill(
        name=name,
        title=title,
        description=description or title,
        keywords=keywords,
        guidance=guidance,
        question=question,
    )


def _write_skill(skill: LearnedSkill, root: Path | None = None) -> Path:
    # M11：默认写待审核区，管理员审核通过后才进入技能库参与路由
    auto_enable = bool(getattr(get_settings(), "skill_autolearn_auto_enable", False))
    base = root or (LIBRARY_DIR if auto_enable else PENDING_DIR)
    directory = base / f"auto_{skill.name}"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"

    meta = {
        "name": skill.name,
        "title": skill.title,
        "description": skill.description,
        "keywords": list(skill.keywords),
        "priority": 1,
        "auto": True,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "sources": [skill.question[:120]],
    }
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
    path.write_text(f"---\n{front}---\n\n{skill.guidance}\n", encoding="utf-8")
    return path


def _learn(
    question: str, report: str, rows: list[dict[str, Any]], user_id: str = ""
) -> None:
    global _last_run
    if _auto_skill_count() >= MAX_AUTO_SKILLS:
        return

    with _lock:
        now = time.time()
        if now - _last_run < MIN_INTERVAL_SEC:
            return
        _last_run = now

    owner = (user_id or "").strip()
    if owner:
        try:
            from app.core import credits

            credits.ensure_can_use(owner)
        except Exception as exc:  # noqa: BLE001 - 余额不足/记账不可用时跳过后台沉淀，不调用模型
            logger.info("跳过自动学习技能：用户 %s 当前不可用 AI 额度（%s）", owner, exc)
            return

    try:
        existing = "\n".join(
            f"- {skill.name}：{skill.title}（{'、'.join(skill.keywords)}）"
            for skill in load_skills()
        )
        raw = llm_client.chat(
            "你是技能库维护者，只输出 JSON。",
            render_prompt(
                "learn_skill",
                existing=existing or "暂无",
                question=question,
                summary=_summary(rows),
                report=report[:600],
            ),
            json_mode=True,
            temperature=0,
            max_tokens=1200,
        )
        if owner:
            try:
                from app.core import credits

                credits.bill_ai_usage(
                    owner,
                    getattr(llm_client, "last_usage", None),
                    model_info=getattr(llm_client, "last_call_model", None),
                    note="后台自动沉淀技能",
                )
            except Exception as exc:  # noqa: BLE001 - 计费失败不打断技能沉淀
                logger.warning("后台自动沉淀技能计费失败 user=%s：%s", owner, exc)
        skill = _build_skill(extract_json_any(raw), question)
        if skill is None:
            return
        path = _write_skill(skill)
        if bool(getattr(get_settings(), "skill_autolearn_auto_enable", False)):
            reload_skills()
            logger.info("已从对话自动学习技能 %s（%s）", skill.name, path)
        else:
            logger.info("已从对话自动学习技能，待审核 %s（%s）", skill.name, path)
    except Exception as exc:  # 学习失败不影响主流程
        logger.warning("自动学习技能失败：%s", exc)


def schedule_learn(
    *,
    question: str,
    sql: str,
    report: str,
    rows: list[dict[str, Any]],
    skill_name: str = "",
    user_id: str = "",
) -> None:
    """按条件异步学习；调用方不需要等待结果。"""
    if os.getenv("SKILL_AUTOLEARN", "1") != "1":
        return
    # 评估脚本会批量跑问题，不能把评估语料沉淀成技能
    if os.getenv("EVAL_MODE") or os.getenv("EVAL_FAST") == "1":
        return
    if not llm_client.available:
        return
    text = (question or "").strip()
    if len(text) < 6 or skill_name or not sql or not rows:
        return
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()
    if digest in _seen_questions:
        return
    if len(_seen_questions) > 500:
        _seen_questions.clear()
    _seen_questions.add(digest)

    thread = threading.Thread(
        target=_learn,
        args=(text, report, rows, (user_id or "").strip()),
        name="skill-learn",
        daemon=True,
    )
    thread.start()
