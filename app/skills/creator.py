"""对话里显式“生成技能”：从上一轮成功问答提炼并写入技能库。"""

from __future__ import annotations

from typing import Any

from app.core.llm import extract_json_any, llm_client, render_prompt
from app.skills.learner import _build_skill, _write_skill
from app.skills.registry import reload_skills


class SkillCreateError(RuntimeError):
    """技能生成失败，message 可直接展示给用户。"""


def create_skill_from_turn(question: str, sql: str, report: str) -> dict[str, Any]:
    if not llm_client.available:
        raise SkillCreateError("当前未配置模型，无法提炼技能。配置模型后再试。")
    if not question.strip():
        raise SkillCreateError("没找到要固化的数据问题，先问一句再让我做成技能。")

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
