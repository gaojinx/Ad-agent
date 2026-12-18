"""对话里显式“生成技能”：从上一轮成功问答提炼并写入技能库。"""

from __future__ import annotations

import logging
from typing import Any

from app.core.llm import extract_json_any, llm_client, render_prompt
from app.skills.learner import _build_skill, _write_skill
from app.skills.registry import reload_skills

logger = logging.getLogger(__name__)


class SkillCreateError(RuntimeError):
    """技能生成失败，message 可直接展示给用户。"""


def create_skill_from_turn(
    question: str, sql: str, report: str, user_id: str = ""
) -> dict[str, Any]:
    if not llm_client.available:
        raise SkillCreateError("当前未配置模型，无法提炼技能。配置模型后再试。")
    if not question.strip():
        raise SkillCreateError("没找到要固化的数据问题，先问一句再让我做成技能。")

    owner = (user_id or "").strip()
    if owner:
        try:
            from app.core import credits

            credits.ensure_can_use(owner)
        except Exception as exc:  # noqa: BLE001 - 余额不足/存储异常都直接回显中文原因
            raise SkillCreateError(str(exc) or "积分不足，请联系超级管理员分配积分") from exc

    try:
        raw = llm_client.chat(
            "你是投放分析技能库维护者，只输出 JSON。",
            render_prompt(
                "create_skill",
                question=question[:300],
                sql=(sql or "（本轮没有 SQL，可能是附件或通用问答）")[:3000],
                report=(report or "")[:800],
            ),
            json_mode=True,
            temperature=0.2,
            max_tokens=1200,
        )
        if owner:
            try:
                from app.core import credits

                credits.bill_ai_usage(
                    owner,
                    getattr(llm_client, "last_usage", None),
                    model_info=getattr(llm_client, "last_call_model", None),
                    note="生成技能消耗",
                )
            except Exception as exc:  # noqa: BLE001 - 计费失败不打断技能生成
                logger.warning("生成技能计费失败 user=%s：%s", owner, exc)
        insight = extract_json_any(raw)
    except Exception as exc:
        raise SkillCreateError(f"技能提炼失败：{exc}") from exc

    insight["should_learn"] = True
    skill = _build_skill(insight, question)
    if skill is None:
        raise SkillCreateError(
            "这次没能生成技能：信息不足，或与已有技能名称/关键词重复。换一个问法再试。"
        )

    path = _write_skill(skill)
    reload_skills()
    return {
        "name": skill.name,
        "title": skill.title,
        "description": skill.description,
        "keywords": list(skill.keywords),
        "path": str(path),
    }
