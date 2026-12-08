"""技能定义。

一个技能 = 一份 SKILL.md（front matter 元数据 + 正文指引）。
技能不直接执行 SQL，只在 gen_sql 阶段向模型注入领域指引，
最终仍由 sql_guard 与只读账号兜底。
"""

from __future__ import annotations

from dataclasses import dataclass

# 维度类通用词：单独出现不足以说明问题类型，不参与技能路由打分，
# 避免自动学习技能靠“计划/渠道”这类词误命中普通聚合问题
_GENERIC_KEYWORDS = frozenset(
    {"计划", "渠道", "创意", "素材", "投放", "广告", "数据", "消耗", "花费", "线索", "成本"}
)


@dataclass(frozen=True)
class Skill:
    name: str
    title: str
    description: str
    keywords: tuple[str, ...]
    priority: int
    guidance: str
    source: str
    # 是否由对话自动学习生成
    auto: bool = False

    def score(self, question: str) -> int:
        """按命中关键词计分；关键词越长越具体，权重越高。

        维度类通用词（如“计划”“渠道”）单独命中不计分，只有与具体
        分析意图词（异常/对比/排名等）组合时才会进入路由。
        """
        text = question.lower()
        total = 0
        for word in self.keywords:
            cleaned = word.strip().lower()
            if cleaned in _GENERIC_KEYWORDS:
                continue
            if cleaned in text:
                total += len(cleaned)
        return total
