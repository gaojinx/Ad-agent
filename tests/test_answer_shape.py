"""回答形态路由：不同问法拿到不同骨架与建议栏，同一问法稳定复现。"""

from __future__ import annotations

from app.core import nodes


def _state(question: str, rows: int = 3, anomalies: int = 0, history=None) -> dict:
    return {
        "question": question,
        "rows": [{"cost": index + 1} for index in range(rows)],
        "anomalies": [{"object": f"计划{index}"} for index in range(anomalies)],
        "period_changes": [],
        "history": history or [],
    }


def test_shape_by_question_type() -> None:
    assert nodes._answer_shape(_state("最近 7 天各渠道的消耗是多少", rows=1)) == "lookup"
    assert nodes._answer_shape(_state("上周各计划消耗排名")) == "rank"
    assert nodes._answer_shape(_state("抖音和小红书的线索成本对比")) == "compare"
    assert nodes._answer_shape(_state("最近 7 天消耗趋势怎么样")) == "trend"
    assert nodes._answer_shape(_state("为什么线索成本突然涨了")) == "diagnose"
    assert nodes._answer_shape(_state("要不要把 A 计划停掉")) == "decide"
    assert nodes._answer_shape(_state("这周整体投放情况怎么样")) == "summary"
    assert nodes._answer_shape(_state("这个系统的 API 怎么配置")) == "explain"


def test_direct_lookup_does_not_swallow_compare() -> None:
    """单行结果也不该把「对比」压成一句取数。"""
    state = _state("A 和 B 的消耗对比", rows=1)
    assert nodes._answer_shape(state) == "compare"


def test_suggestions_follow_shape() -> None:
    assert nodes._allows_suggestions(_state("各计划消耗排名"), "rank") is False
    assert nodes._allows_suggestions(_state("为什么涨了"), "diagnose") is True
    assert nodes._allows_suggestions(_state("要不要停投"), "decide") is True
    # 趋势 / 复盘要有异常才给动作
    assert nodes._allows_suggestions(_state("最近趋势", anomalies=0), "trend") is False
    assert nodes._allows_suggestions(_state("最近趋势", anomalies=1), "trend") is True


def test_previous_opening_comes_from_last_answer() -> None:
    state = _state(
        "再看一下渠道",
        history=[
            {"role": "user", "content": "上周消耗"},
            {"role": "assistant", "content": "近 7 天整体消耗 1,200 元。\n\n建议"},
        ],
    )
    assert nodes._previous_answer_opening(state) == "近 7 天整体消耗 1,200 元。"


def test_shape_brief_allows_override() -> None:
    brief = nodes._shape_brief("diagnose", _state("为什么涨了", anomalies=2))
    assert "推荐形态：异常诊断" in brief
    assert "shape 字段" in brief


def test_field_legend_maps_columns_to_chinese_with_unit() -> None:
    legend = nodes._field_legend(["cost", "leads", "ctr", "plan_name", "COST"])
    assert "- cost → 消耗（单位：元）" in legend
    assert "- leads → 线索数（单位：条）" in legend
    assert "- ctr → 点击率（单位：%）" in legend
    assert "- plan_name → 计划名称（单位：无）" in legend
    # 大小写重复列只保留一条
    assert legend.count("→ 消耗") == 1
    assert nodes._field_legend([]) == "无"


def test_polish_replaces_raw_metric_columns_only() -> None:
    text = nodes._polish_answer_terms(
        "排名第一的 plan_name 计划 cost 6,420.30 元，leads 12 条，CPL 535 元，roi 1.8"
    )
    assert "消耗 6,420.30 元" in text
    assert "线索数 12 条" in text
    assert "投产比 1.8" in text
    # 维度列名与已规范书写的大写缩写保持原样
    assert "plan_name" in text
    assert "CPL 535 元" in text
    # 词内片段不误伤
    assert nodes._polish_answer_terms("costly 指标") == "costly 指标"


def test_gen_report_template_renders_with_new_legend() -> None:
    from app.core.llm import render_prompt

    text = render_prompt(
        "gen_report",
        question="上周各计划消耗排名",
        answer_shape="推荐形态：排名盘点",
        previous_opening="无（本会话第一轮）",
        field_legend="- cost → 消耗（单位：元）",
        date_range="2026-12-07 至 2026-12-13",
        data="[]",
        data_scope="共 3 行",
        anomalies="无",
        period_changes="无",
        account_baseline="无",
        industry_reference="无",
        feedback="无",
    )
    assert "本轮指标口径" in text
    assert "- cost → 消耗（单位：元）" in text
    assert "输出前自检" in text
    assert "$" not in text


def test_shape_contracts_avoid_fixed_sentence_templates():
    for shape in ("rank", "compare", "trend", "diagnose", "decide", "summary"):
        contract = nodes._SHAPE_CONTRACTS[shape]
        assert "第 1 句" not in contract and "第 2 句" not in contract
        assert "有序列表" not in contract or shape == "explain"
    brief = nodes._shape_brief("diagnose", _state("为什么涨了", anomalies=2))
    assert "不是填空模板" in brief
