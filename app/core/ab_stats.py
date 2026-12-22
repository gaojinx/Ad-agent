"""A/B 结论判定：两比例显著性检验 + 最小样本量提示，防止过早下结论。

实际投放最常见的错误之一：两条素材各跑了两三百元消耗就按 ROI 排名定生死——
这个量级的差距大概率是噪音。本模块给出：

- two_proportion_z：CTR / CVR 这类比例指标的两样本 z 检验（正态近似）；
- required_impressions：检出观测差所需的最小曝光量（80% 功效经验公式）；
- verdict：把两个创意的聚合数据翻译成「能不能下结论 + 还要再跑多少」。
纯确定性计算，无模型调用。
"""

from __future__ import annotations

import math
from typing import Any

SIGNIFICANCE_LEVEL = 0.05
# 80% 功效、α=0.05 双侧的经验系数（n per arm = C * p(1-p) / d²）
_SAMPLE_CONSTANT = 15.7


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def two_proportion_z(
    successes_a: int, trials_a: int, successes_b: int, trials_b: int
) -> dict[str, Any]:
    """两比例 z 检验（双侧）。返回 z / p_value / 显著性与方向。"""
    n1, n2 = int(trials_a), int(trials_b)
    s1, s2 = int(successes_a), int(successes_b)
    if n1 <= 0 or n2 <= 0:
        return {"ok": False, "reason": "没有样本量", "z": None, "p_value": None, "significant": False}
    p1, p2 = s1 / n1, s2 / n2
    pooled = (s1 + s2) / (n1 + n2)
    stderr = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))
    if stderr == 0:
        return {"ok": True, "z": 0.0, "p_value": 1.0, "significant": False, "direction": "same"}
    z = (p1 - p2) / stderr
    # 双侧 p 值：正态近似，erfc 互补
    p_value = math.erfc(abs(z) / math.sqrt(2))
    return {
        "ok": True,
        "z": round(z, 3),
        "p_value": round(p_value, 4),
        "significant": p_value < SIGNIFICANCE_LEVEL,
        "direction": "a" if p1 > p2 else ("b" if p2 > p1 else "same"),
        "rate_a": round(p1, 6),
        "rate_b": round(p2, 6),
    }


def required_impressions(rate_a: float, rate_b: float) -> int | None:
    """检出两比例差异所需的最小曝光量（每组，80% 功效经验公式）。"""
    d = abs(rate_a - rate_b)
    if d <= 1e-9:
        return None
    pooled = (rate_a + rate_b) / 2
    per_arm = _SAMPLE_CONSTANT * pooled * (1 - pooled) / (d * d)
    return max(1, math.ceil(per_arm))


def sample_note(cost: float, conversions: int, leads: int = 0) -> str:
    """单条素材的样本充足度提示（经验阈值，用于榜单/卡片角标）。"""
    if cost < 300:
        return f"样本不足（消耗 ¥{cost:.0f} < 300）"
    if conversions < 10 and leads < 10:
        return f"样本不足（转化 {conversions} / 线索 {leads} 偏少）"
    return ""


def verdict(
    item_a: dict[str, Any], item_b: dict[str, Any]
) -> dict[str, Any]:
    """两个创意（素材效果聚合行）的 A/B 判定。

    item_a / item_b 需含：title/name、cost、impression、click、conversion、cpl、roi。
    输出：CTR/CVR 两项检验 + 最小曝光换算的「还要再跑多少消耗」提示。
    """
    def _field(item: dict[str, Any], key: str) -> float:
        return _num(item.get(key))

    impression_a, impression_b = _field(item_a, "impression"), _field(item_b, "impression")
    ctr_test = two_proportion_z(
        int(_field(item_a, "click")), int(impression_a),
        int(_field(item_b, "click")), int(impression_b),
    )
    click_a, click_b = _field(item_a, "click"), _field(item_b, "click")
    cvr_test = two_proportion_z(
        int(_field(item_a, "conversion")), int(click_a),
        int(_field(item_b, "conversion")), int(click_b),
    )

    tests = []
    for name, label, test, base in (
        ("ctr", "点击率 CTR", ctr_test, (impression_a, impression_b)),
        ("cvr", "转化率 CVR", cvr_test, (click_a, click_b)),
    ):
        if not test.get("ok"):
            tests.append({"key": name, "label": label, "testable": False, "note": "样本量为 0"})
            continue
        required = required_impressions(test.get("rate_a", 0), test.get("rate_b", 0))
        # 用双方平均 CPM 把缺口曝光换算成消耗参考
        cpm_basis = (impression_a + impression_b) > 0 and (
            _field(item_a, "cost") + _field(item_b, "cost")
        ) > 0
        cost_hint = None
        if required is not None and cpm_basis:
            avg_cpm = (
                (_field(item_a, "cost") + _field(item_b, "cost"))
                / (impression_a + impression_b)
                * 1000
            )
            gap = max(0, required * 2 - (base[0] + base[1]))
            cost_hint = round(gap / 1000 * avg_cpm, 0) if gap > 0 else 0
        tests.append(
            {
                "key": name,
                "label": label,
                "testable": True,
                "z": test.get("z"),
                "p_value": test.get("p_value"),
                "significant": test.get("significant"),
                "direction": test.get("direction"),
                "better": (
                    (item_a.get("creative_title") or item_a.get("title") or "A")
                    if test.get("direction") == "a"
                    else (
                        (item_b.get("creative_title") or item_b.get("title") or "B")
                        if test.get("direction") == "b"
                        else ""
                    )
                ),
                "required_per_arm": required,
                "additional_cost_hint": cost_hint,
            }
        )

    any_significant = any(t.get("significant") for t in tests if t.get("testable"))
    gaps = [
        t.get("additional_cost_hint")
        for t in tests
        if t.get("testable") and isinstance(t.get("additional_cost_hint"), (int, float))
    ]
    max_gap = max(gaps) if gaps else None
    if any_significant:
        conclusion = "已有统计学显著的差异，可以下结论"
    elif max_gap and max_gap > 0:
        conclusion = f"差距未达显著，约再跑 ¥{max_gap:.0f} 消耗后可判定"
    elif not any(t.get("testable") for t in tests):
        conclusion = "样本量为 0，无法检验"
    else:
        conclusion = "暂无显著差异，继续同预算跑，凑够样本再判断"

    return {
        "ok": True,
        "a": {
            "title": item_a.get("creative_title") or item_a.get("title") or "A",
            "cost": round(_field(item_a, "cost"), 2),
            "roi": item_a.get("roi"),
            "cpl": item_a.get("cpl"),
        },
        "b": {
            "title": item_b.get("creative_title") or item_b.get("title") or "B",
            "cost": round(_field(item_b, "cost"), 2),
            "roi": item_b.get("roi"),
            "cpl": item_b.get("cpl"),
        },
        "tests": tests,
        "significant": any_significant,
        "conclusion": conclusion,
        "significance_level": SIGNIFICANCE_LEVEL,
    }
