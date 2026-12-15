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
    {
        "计划",
        "渠道",
        "创意",
        "素材",
        "投放",
        "广告",
        "数据",
        "消耗",
        "花费",
        "线索",
        "成本",
        # 维度短语同样是“看哪个维度”，不构成分析意图
        "各渠道",
        "各计划",
        "各创意",
        "各素材",
        "每个渠道",
        "每个计划",
        "分渠道",
        "分计划",
        "按渠道",
        "按计划",
        "渠道维度",
        "计划维度",
        "创意维度",
    }
)

# 异常诊断类词：命中后给固定加分，避免“线索成本/投产比”这类长指标词
# 在长度计分下压过“异常”这个真正的分析意图
_ANOMALY_KEYWORDS = frozenset({"异常", "超标", "偏高", "过低", "偏低", "告警", "波动"})
_ANOMALY_BOOST = 6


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

    def score(self, question: str, noisy: frozenset[str] | set[str] = frozenset()) -> int:
        """按命中关键词计分；关键词越长越具体，权重越高。

        维度类通用词（如“计划”“各渠道”）与指标口径词（如“线索成本”“cpl”）
        单独命中都不计分，避免“各创意的消耗和线索成本”这类普通聚合问题
        被自动技能抢走；异常类词额外加固定分，确保“线索成本异常”优先落到
        异常诊断而不是指标解读。
        """
        text = question.lower()
        blocked = _GENERIC_KEYWORDS | set(noisy)
        total = 0
        for word in self.keywords:
            cleaned = word.strip().lower()
            if cleaned in blocked:
                continue
            if cleaned in text:
                total += len(cleaned)
                if cleaned in _ANOMALY_KEYWORDS:
                    total += _ANOMALY_BOOST
        return total

    def has_specific_keyword(self, noisy: frozenset[str] | set[str] = frozenset()) -> bool:
        """是否至少有一个关键词超出“维度/指标/通用词”范围。

        自动学习技能必须能表达一种分析意图（异常、排名、趋势、对比等）；
        只由“渠道 + 线索成本”这类维度/指标词拼成的技能不具备路由价值，
        否则会把“各创意的线索成本”也误判成渠道成本问题。
        """
        blocked = _GENERIC_KEYWORDS | set(noisy)
        return any(
            word.strip().lower() not in blocked for word in self.keywords if word.strip()
        )
