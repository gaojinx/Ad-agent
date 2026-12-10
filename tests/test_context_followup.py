"""追问识别回归（追踪码 ebcf8e96-8c5a-4e26-b2e5-7defea1389e5）。

现象：上一轮“把任务 #1「日报」脚本化”（动作轮，无投放槽位），追问
“发一下前天的”被 `_is_followup` 漏判 → 槽位合并/提示全部跳过 → gen_sql
只看到光秃秃的问句 → 判域外 → general_answer 编出“日报草稿（待实跑数据）”。
"""

from app.core import context as ctx


def _action_turn_context() -> ctx.SessionContext:
    return ctx.SessionContext(
        session_id="s",
        slots={},
        turns=[
            ctx.Turn(
                seq=1,
                question="把任务 #1「日报」脚本化",
                rewritten="把任务 #1「日报」脚本化",
            )
        ],
    )


def test_delivery_verb_with_time_is_followup():
    # “交付动词 + 时间”是在接上一轮的对象，不是独立问题
    for question in (
        "发一下前天的",
        "给我发昨天的",
        "看看上周的",
        "来一份最近7天的",
        "帮我查一下昨天的",
        "发一份上个月的",
    ):
        assert ctx._is_followup(question), question


def test_time_only_followups_still_work():
    for question in ("那前天的呢", "昨天呢", "最近7天呢"):
        assert ctx._is_followup(question), question


def test_non_followups_not_misjudged():
    # 修复不得把通用问题/日历问题/完整问句误判成追问
    for question in (
        "今天几号",
        "现在几点",
        "给我讲个笑话",
        "写一首诗",
        "上周各计划消耗和线索成本",
        "推荐个餐厅",
    ):
        assert not ctx._is_followup(question), question


def test_action_turn_followup_resolves_to_hint_with_time():
    resolved = ctx.resolve_question(_action_turn_context(), "发一下前天的")
    assert resolved.mode == "hint"
    # 合并槽位必须带本轮显式时间，上一轮槽位为空也不能把时间丢掉
    assert resolved.slots.get("time", {}).get("expr") == "前天"
    # 结构化提示要把本轮时间带进去，模型才知道“前天”接的是哪件事
    assert "时间范围=前天" in resolved.hint


def test_time_slot_survives_empty_previous_slots():
    context = ctx.SessionContext(session_id="s", slots={}, turns=[])
    context.turns.append(ctx.Turn(seq=1, question="你好", rewritten="你好", mode="hint"))
    resolved = ctx.resolve_question(context, "看看上周的")
    assert resolved.slots.get("time", {}).get("expr") == "上周"
    assert "时间范围=上周" in resolved.hint
