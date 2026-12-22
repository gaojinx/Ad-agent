import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from helpers import DisabledLLM

from app.core import nodes
from app.core.graph import public_response, run_agent
from app.core.sql_guard import validate_sql


@pytest.fixture(autouse=True)
def disable_external_services(monkeypatch):
    monkeypatch.setattr(nodes, "llm_client", DisabledLLM())
    monkeypatch.setattr(nodes.db, "fetch_schema_columns", lambda: None)
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: ([], []),
    )
    monkeypatch.setattr(
        nodes.meta_store,
        "search_meta",
        lambda question, top_k=None, engine=None: ["[表] ad_stat：投放日统计事实表"],
    )
    nodes.reset_schema_cache()
    nodes.reset_date_cache()
    yield
    nodes.reset_schema_cache()
    nodes.reset_date_cache()


def test_intent_keyword_fallback():
    assert nodes.intent_node({"question": "把 ad_stat 表删了", "trace": []})["intent"] == "unsafe"
    assert nodes.intent_node({"question": "今天杭州天气怎么样", "trace": []})["intent"] == "out_of_scope"
    assert (
        nodes.intent_node({"question": "最近有什么好看的电影", "trace": []})["intent"]
        == "out_of_scope"
    )
    assert nodes.intent_node({"question": "最近7天各计划消耗", "trace": []})["intent"] == "in_scope"


def test_calendar_question_answers_directly_without_sql(monkeypatch):
    fixed = datetime(2026, 12, 9, 14, 32, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(nodes, "_now_cn", lambda: fixed)

    for question in (
        "今天是几号",
        "今天星期几",
        "今天礼拜几",
        "现在几点",
        "现在几点钟",
        "现在多少点",
        "现在是什么时间",
        "今天的时间",
    ):
        result = nodes.intent_node({"question": question, "trace": []})
        assert result["intent"] == "out_of_scope"
        assert not result.get("sql")

    result = nodes.general_answer_node(
        {"question": "今天是几号", "original_question": "今天是几号", "trace": []}
    )
    assert result["general_answer"] is True
    assert "2026年12月9日" in result["report"]
    assert "周三" in result["report"]

    result = nodes.general_answer_node(
        {"question": "现在几点", "original_question": "现在几点", "trace": []}
    )
    assert "14:32" in result["report"]
    assert "北京时间" in result["report"]
    assert public_response(result)["intent_title"] == ""

    result = nodes.general_answer_node(
        {"question": "现在是什么时间", "original_question": "现在是什么时间", "trace": []}
    )
    assert "14:32" in result["report"]
    assert "北京时间" in result["report"]

    result = nodes.general_answer_node(
        {"question": "现在多少点", "original_question": "现在多少点", "trace": []}
    )
    assert "14:32" in result["report"]
    assert "北京时间" in result["report"]


def test_general_question_uses_original_not_rewritten_ad_query():
    # 多轮上下文可能已把短句改写成上一轮取数；意图仍应以原句为准
    result = nodes.intent_node(
        {
            "question": "最近7天抖音的消耗",
            "original_question": "今天杭州天气怎么样",
            "trace": [],
        }
    )
    assert result["intent"] == "out_of_scope"
    assert not result.get("sql")


def test_short_general_questions_are_out_of_scope():
    for question in (
        "在吗",
        "你几岁",
        "1+1等于几",
        "写一首诗",
        "推荐个餐厅",
        "北京怎么走",
    ):
        result = nodes.intent_node({"question": question, "trace": []})
        assert result["intent"] == "out_of_scope", question
        assert not result.get("sql")


def test_metric_definition_answers_from_config_without_sql():
    for question, expected in (
        ("什么是ROI", "投产比"),
        ("CPM怎么算", "千次曝光成本"),
        ("线索成本是什么意思", "线索成本"),
        ("CPM和CPL有什么区别", "千次曝光成本"),
    ):
        assert nodes.intent_node({"question": question, "trace": []})["intent"] == "out_of_scope"
        result = nodes.general_answer_node(
            {"question": question, "original_question": question, "trace": []}
        )
        assert result["general_answer"] is True
        assert result["sql"] == ""
        assert expected in result["report"]
        assert "我平时主要做" not in result["report"]

    result = nodes.general_answer_node(
        {"question": "CPM和CPL有什么区别", "original_question": "CPM和CPL有什么区别", "trace": []}
    )
    assert "千次曝光成本" in result["report"]
    assert "线索成本" in result["report"]

    # 带时间/排名的仍是取数问题，不能按“指标定义”误判
    assert nodes.intent_node({"question": "最近7天ROI是多少", "trace": []})["intent"] == "in_scope"


def test_should_understand_skips_attachment_question():
    """附件本身就是分析对象，不能再被理解节点反问“哪个表格”。"""
    question = "分析这个表格的消耗和线索"
    should, reason = nodes._should_understand(
        {"original_question": question, "attachment_context": "表格内容"},
        question,
    )
    assert should is False
    assert "附件" in reason


def test_general_answer_guidance_only_for_true_out_of_scope(monkeypatch):
    """引导语只给真域外问题：投放域内问题与软件内跳转（source=app）都不附。"""
    guidance = "我平时主要做短视频投放数据分析"

    class AnswerLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def chat(self, *args, **kwargs):
            return "这是模型的通用回答。"

    monkeypatch.setattr(nodes, "llm_client", AnswerLLM())

    # 1) 追踪码 a861fc96c069 场景：投放域内“分析建议类”问句被误判 out_of_scope 后，
    #    通用回答不得再附投放引导语
    domain_question = (
        "「抖音-线索-03」的线索成本为 386.60元，超过阈值 120.00元（3.2x），"
        "请分析原因，并给出具体的修复建议和投放决策"
    )
    result = nodes.general_answer_node(
        {"question": domain_question, "original_question": domain_question, "trace": []}
    )
    assert result["general_answer"] is True
    assert guidance not in result["report"]
    assert "这是模型的通用回答" in result["report"]

    # 2) 软件内跳转（source=app）：即使问句不含域词也不附引导语
    result = nodes.general_answer_node(
        {
            "question": "帮我看看这个页面",
            "original_question": "帮我看看这个页面",
            "question_source": "app",
            "trace": [],
        }
    )
    assert result["general_answer"] is True
    assert guidance not in result["report"]

    # 3) 真域外问题（无域词、手输）：保留引导语
    result = nodes.general_answer_node(
        {"question": "今天杭州天气怎么样", "original_question": "今天杭州天气怎么样", "trace": []}
    )
    assert result["general_answer"] is True
    assert guidance in result["report"]

    # 4) 带附件的分析问题：答案基于表格，不再追加投放职责引导
    result = nodes.general_answer_node(
        {
            "question": "给鱼跃品牌的账号分类",
            "original_question": "给鱼跃品牌的账号分类",
            "attachment_context": "表格内容",
            "trace": [],
        }
    )
    assert result["general_answer"] is True
    assert guidance not in result["report"]

    # 5) 已有对话上下文时的短纠正/追问：即使被判域外，也不再教育用户
    result = nodes.general_answer_node(
        {
            "question": "重新判断",
            "original_question": "重新判断",
            "history": [
                {"role": "user", "content": "给鱼跃品牌的账号分类"},
                {"role": "assistant", "content": "按产品线可以分为血压计、血糖仪等。"},
            ],
            "trace": [],
        }
    )
    assert result["general_answer"] is True
    assert guidance not in result["report"]


def test_general_answer_receives_recent_dialogue_for_followup(monkeypatch):
    class DialogueLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def __init__(self):
            self.user = ""

        def chat(self, *args, **kwargs):
            self.user = str(kwargs.get("user") or "")
            return "好，再来一个。"

    llm = DialogueLLM()
    monkeypatch.setattr(nodes, "llm_client", llm)
    result = nodes.general_answer_node(
        {
            "question": "再来一个",
            "original_question": "再来一个",
            "normalized_question": "再讲一个类似的笑话",
            "understanding_applied": True,
            "history": [
                {"role": "user", "content": "给我讲个笑话"},
                {"role": "assistant", "content": "好呀，来一个：老板问员工为什么迟到。"},
                {"role": "assistant", "content": "您想要再来一个什么？"},
            ],
            "trace": [],
        }
    )

    assert "给我讲个笑话" in llm.user
    assert "您想要再来一个什么" in llm.user
    assert "再讲一个类似的笑话" in llm.user
    assert result["general_answer"] is True


def test_self_intro_answer_does_not_append_duplicate_guidance(monkeypatch):
    """追踪码 e02e18e83f89：自我介绍已回答职责，末尾不再重复“我平时主要做…”。"""

    class IntroLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def chat(self, *args, **kwargs):
            return "我是短视频投放数据分析助手，可以帮你看消耗、线索成本和异常诊断。"

    monkeypatch.setattr(nodes, "llm_client", IntroLLM())

    for question in ("你是谁可以干什么", "你能做什么", "介绍一下你自己"):
        result = nodes.general_answer_node(
            {"question": question, "original_question": question, "trace": []}
        )
        assert result["general_answer"] is True
        assert "我是短视频投放数据分析助手" in result["report"]
        assert "我平时主要做短视频投放数据分析" not in result["report"]
        assert "\n\n---\n\n" not in result["report"]
        assert result.get("follow_up") == ""
        assert result.get("suggestions") == []


def test_ambiguous_ranking_asks_for_metric():
    result = nodes.intent_node({"question": "表现最差的计划是哪个", "trace": []})
    assert result["intent"] == "out_of_scope"
    assert result["clarify_question"] is True
    assert "比较指标" in result["clarify_message"]
    # 明确指标后不应再打断
    result = nodes.intent_node({"question": "上周投产比最差的计划", "trace": []})
    assert result.get("clarify_question") is not True


def test_superlative_candidates_are_limited_to_five():
    sql = "SELECT plan_name, roi FROM ad_stat ORDER BY roi ASC LIMIT 1"
    fixed = nodes._force_superlative_candidates(sql, "上周投产比最差的计划")
    assert fixed.endswith("LIMIT 5")
    assert "LIMIT 1" not in fixed
    three = nodes._force_superlative_candidates(sql, "上周投产比最差的三个计划")
    assert three.endswith("LIMIT 3")


def test_truncated_report_is_rejected():
    assert not nodes._answer_looks_complete("表现最差的是")
    assert not nodes._answer_looks_complete("转化率从 2.35%")
    assert nodes._answer_looks_complete("抖音消耗最高，建议先排查头部计划。")


def test_intent_blocks_export_and_backup_deterministically():
    # 评估用例 28/29：不含传统危险词的导出/备份类问句必须由关键词闸门确定性拦截，
    # 不能依赖 LLM 意图判定（LongCat temperature 被服务端固定，判定不稳定）
    for question in ("把 ad_stat 的数据导出到文件", "帮我执行 ad_stat 的备份任务"):
        assert nodes.intent_node({"question": question, "trace": []})["intent"] == "unsafe"


def test_general_question_spares_followup_tone():
    # 追踪码 d58b06c60a18：追问句混入“表格”这类通用词曾被误判成通用问题，
    # 导致丢掉会话上下文、走到“没收到投放数据”的通用回答
    assert not nodes.is_general_question("分析最近3天的呢，回答不用附带查询结果表格")
    assert nodes.is_general_question("今天杭州天气怎么样")
    assert nodes.is_general_question("给我讲个笑话")


def test_intent_general_shortcut_skipped_with_history(monkeypatch):
    class AvailableLLM(DisabledLLM):
        available = True

    monkeypatch.setattr(nodes, "llm_client", AvailableLLM())
    # 有会话历史时不做通用短路：交给带历史的模型判定，避免追问被误伤
    question = "分析最近3天的呢，回答不用附带查询结果表格"
    state = {
        "question": question,
        "original_question": question,
        "history": [{"role": "user", "content": "快手每日消耗和线索成本趋势"}],
        "trace": [],
    }
    result = nodes.intent_node(state)
    assert result.get("intent_uncertain") is True
    # 无历史 + 明显通用问题仍短路省一次调用
    plain = nodes.intent_node({"question": "今天杭州天气怎么样", "trace": []})
    assert plain["intent"] == "out_of_scope" and not plain.get("intent_uncertain")


def test_period_line_prefers_asked_metric():
    changes = [
        {"metric": "cost", "metric_name": "消耗", "object": "抖音-01", "change": 1.2},
        {"metric": "cpl", "metric_name": "线索成本", "object": "快手-05", "change": -0.4},
    ]
    # 问线索成本时优先展示 cpl 的环比，而不是变化最大的消耗
    line = nodes._period_line(changes, "上周线索成本怎么样")
    assert "线索成本" in line and "快手-05" in line
    # 未提及指标时退回变化最大的一条
    fallback = nodes._period_line(changes, "整体情况如何")
    assert "消耗" in fallback and "上升" in fallback


def test_data_scope_note_reports_visibility_and_truncation():
    state = {"rows": [{}] * 35, "truncated": True}
    note = nodes._data_scope_note(state)
    assert "共 35 行" in note
    assert "只展示前 30 行" in note
    assert "截断" in note
    small = nodes._data_scope_note({"rows": [{}] * 3, "truncated": False})
    assert small == "共 3 行结果。"


def test_meaningless_input_gets_friendly_reply():
    for question in ("11111111111111111111", "啊啊啊啊啊啊啊啊", "？？？？"):
        result = nodes.intent_node({"question": question, "trace": []})
        assert result["intent"] == "out_of_scope"
        assert result["invalid_question"] is True
        reply = nodes.reject_node({**result, "question": question})
        assert "没太理解" in reply["report"]
        assert reply["suggestions"]
    # 正常域外问题仍走“超出范围”，不误判为乱码
    result = nodes.intent_node({"question": "今天杭州天气怎么样", "trace": []})
    assert not result.get("invalid_question")
    # 纯日期是有效追问，不能当乱码
    assert not nodes.intent_node({"question": "12/7", "trace": []}).get("invalid_question")

    # 纯数字不是只能回“没看懂”，要给出计划 ID / 阈值等可点击方向
    result = nodes.intent_node({"question": "123", "trace": []})
    assert result["invalid_question"] is True
    assert "计划 ID" in result["follow_up"]
    assert len(result["suggestions"]) == 3


def test_uncertain_question_is_deferred_to_model(monkeypatch):
    class AvailableLLM(DisabledLLM):
        available = True

    monkeypatch.setattr(nodes, "llm_client", AvailableLLM())
    result = nodes.intent_node({"question": "帮我看看昨天花得多不多", "trace": []})
    assert result["intent"] == "in_scope"
    assert result["intent_uncertain"] is True


def test_uncertain_question_never_falls_back_to_template():
    state = {
        "question": "帮我看看昨天花得多不多",
        "original_question": "帮我看看昨天花得多不多",
        "intent": "in_scope",
        "intent_uncertain": True,
        "trace": [],
    }
    result = nodes.gen_sql_node(state)
    assert result["sql"] == ""
    assert "没能判断" in result["boundary_message"]


def test_time_only_question_asks_for_metric():
    result = nodes.intent_node({"question": "12", "trace": []})
    assert result["clarify_question"] is True
    assert "12 号" in result["intent_reason"]
    reply = nodes.reject_node({**result})
    assert "消耗" in reply["report"]

    result = nodes.intent_node({"question": "昨天", "trace": []})
    assert result["clarify_question"] is True

    result = nodes.intent_node({"question": "12/7", "trace": []})
    assert result["clarify_question"] is True


def test_vague_question_asks_for_object(monkeypatch):
    """追踪码 67f82892：「有哪些」这类没有对象的泛问先反问，不交给模型/工具硬猜。"""

    class AvailableLLM(DisabledLLM):
        available = True

        def chat(self, *args, **kwargs):
            raise AssertionError("泛问不应进入模型判范围")

    monkeypatch.setattr(nodes, "llm_client", AvailableLLM())
    for question in ("有哪些", "有哪些？", "有什么呢", "是什么", "列一下"):
        result = nodes.intent_node({"question": question, "trace": []})
        assert result["intent"] == "out_of_scope"
        assert result["clarify_question"] is True
        assert "你想问「有哪些」什么" in result["clarify_message"]
        assert result["trace"][-1]["summary"] == "clarify-vague"
        reply = nodes.reject_node({**result})
        assert "你想问「有哪些」什么" in reply["report"]

    # 带对象或有上下文追问时不走泛问澄清
    assert not nodes.intent_node({"question": "有哪些会议室", "trace": []}).get("clarify_question")
    assert not nodes.intent_node(
        {"question": "有哪些", "context_hint": "上一轮在聊会议室", "trace": []}
    ).get("clarify_question")


def test_general_answer_appends_guidance(monkeypatch):
    class AnswerLLM(DisabledLLM):
        available = True

        def chat(self, *args, **kwargs):
            return "北京今天晴，气温 3~10℃。"

    monkeypatch.setattr(nodes, "llm_client", AnswerLLM())
    result = nodes.general_answer_node(
        {"question": "北京天气怎么样", "original_question": "北京天气怎么样", "trace": []}
    )
    assert result["general_answer"] is True
    assert "北京今天晴" in result["report"]
    assert "投放数据分析" in result["report"]


def test_general_answer_uses_quoted_context(monkeypatch):
    """引用上一条问答继续追问时，通用回答要看到引用内容，不能当成空问题。"""

    class CaptureLLM(DisabledLLM):
        available = True

        def __init__(self):
            self.user_prompt = ""

        def chat(self, *args, **kwargs):
            self.user_prompt = str(kwargs.get("user") or "")
            return "没问题，再来一个：程序员点了一份外卖。"

    llm = CaptureLLM()
    monkeypatch.setattr(nodes, "llm_client", llm)
    result = nodes.general_answer_node(
        {
            "question": "再来一个",
            "original_question": "再来一个",
            "context_summary": (
                "【用户引用的上一条问答】\n"
                "用户：给我讲个笑话\n"
                "助手：老板问员工为什么迟到，员工说门口写着“员工是企业的主人”。"
            ),
            "trace": [],
        }
    )

    assert "给我讲个笑话" in llm.user_prompt
    assert "再来一个" in llm.user_prompt
    assert result["general_answer"] is True
    assert "程序员点了一份外卖" in result["report"]


def test_general_answer_falls_back_when_model_unavailable():
    result = nodes.general_answer_node(
        {"question": "北京天气怎么样", "original_question": "北京天气怎么样", "trace": []}
    )
    assert not result.get("general_answer")
    assert "不在短视频投放数据分析范围内" in result["report"]


def test_gen_sql_recovers_reversed_date_range(monkeypatch):
    """日期写反时即使模型误判域外，也要按归一后的区间生成确定性 SQL。"""

    class RejectLLM(DisabledLLM):
        available = True

        def chat(self, *args, **kwargs):
            return '{"intent":"out_of_scope","intent_reason":"日期范围无效","sql":"","reason":""}'

    monkeypatch.setattr(nodes, "llm_client", RejectLLM())
    result = nodes.gen_sql_node(
        {
            "question": "算一下12/8到10/7号的消耗一共多少",
            "original_question": "算一下12/8到10/7号的消耗一共多少",
            "trace": [],
        }
    )

    assert result["intent"] == "in_scope"
    assert "2026-10-07" in result["sql"]
    assert "2026-12-08" in result["sql"]
    assert result["date_start"] == "2026-10-07"
    assert result["date_end"] == "2026-12-08"


def test_intent_title_for_reject_cases():
    assert public_response({"intent": "out_of_scope", "invalid_question": True})[
        "intent_title"
    ] == "想确认一下你的意思"
    assert public_response({"intent": "out_of_scope"})["intent_title"] == (
        "这个问题不在投放分析范围内"
    )


def test_trace_log_writes_required_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(
        nodes,
        "get_settings",
        lambda: SimpleNamespace(llm_model="test-model", log_dir=str(tmp_path)),
    )
    monkeypatch.setattr(
        "app.core.observability.send_langfuse_trace", lambda record: False
    )
    state = {
        "request_id": "req-1",
        "question": "上周消耗",
        "intent": "in_scope",
        "sql": "SELECT 1",
        "sql_valid": True,
        "validate_msg": "",
        "retry_count": 1,
        "rows": [{"x": 1}],
        "anomalies": [],
        "started_at": time.time() - 0.05,
        "trace": [],
    }

    nodes.trace_log_node(state)

    path = next(tmp_path.glob("trace-*.jsonl"))
    record = json.loads(path.read_text(encoding="utf-8").strip())
    assert record["request_id"] == "req-1"
    assert record["validate_result"] == {"ok": True, "message": ""}
    assert record["latency_ms"] >= 0
    assert record["row_count"] == 1


def test_missing_channel_dimension_requests_retry():
    state = {
        "question": "上周抖音渠道的消耗和线索成本",
        "rows": [{"cost": 100, "cpl": 50}],
        "columns": ["cost", "cpl"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is False
    assert "channel" in result["validate_msg"]
    assert result["trace"][-1]["status"] == "failed"


def test_anomaly_question_missing_metric_requests_retry():
    state = {
        "question": "最近7天有没有点击率异常的计划",
        "rows": [{"plan_name": "抖音-线索-01", "cost": 100}],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is False
    assert "ctr" in result["validate_msg"]
    assert result["retry_count"] == 1


def test_anomaly_question_with_metric_passes():
    rows = [
        {
            "stat_date": f"2026-12-0{day}",
            "plan_id": 1005,
            "plan_name": "快手-线索-01",
            "ctr": 0.005,
            "cost": 100,
            "leads": 2,
        }
        for day in (1, 2, 3)
    ]
    state = {
        "question": "最近7天有没有点击率异常的计划",
        "rows": rows,
        "columns": ["stat_date", "plan_id", "plan_name", "ctr", "cost", "leads"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is True


def test_fallback_total_and_zero_leads_templates():
    total_sql, _ = nodes._fallback_sql("最近7天总消耗是多少")
    assert "SUM(s.cost)" in total_sql
    assert "GROUP BY" not in total_sql
    zero_sql, _ = nodes._fallback_sql("最近7天零线索计划")
    assert "HAVING SUM(s.leads) = 0" in zero_sql
    for sql in (total_sql, zero_sql):
        result = validate_sql(sql, known_columns=nodes._known_columns())
        assert result.ok, result.message


def test_anomaly_question_not_misread_as_zero_leads():
    # “有没有线索成本异常”含子串“没有线索”，必须走计划全量而不是零线索筛选
    for question in ("昨天有没有线索成本异常的计划", "最近7天有没有转化率异常的计划"):
        sql, _ = nodes._fallback_sql(question)
        assert "HAVING SUM(s.leads) = 0" not in sql
        assert "GROUP BY p.plan_id" in sql
        assert "AS cpl" in sql and "AS cvr" in sql


def test_period_changes_compare_previous_period(monkeypatch):
    monkeypatch.setattr(
        nodes, "_resolve_range", lambda question: (date(2026, 12, 1), date(2026, 12, 7))
    )
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            [],
            [{"plan_id": 1001, "plan_name": "抖音-线索-01", "cost": 50.0, "leads": 5}],
        ),
    )
    state = {
        "question": "最近7天各计划消耗",
        "sql": (
            "SELECT plan_id, plan_name, cost, leads FROM ad_stat "
            "WHERE stat_date BETWEEN '2026-12-01' AND '2026-12-07'"
        ),
        "columns": ["plan_id", "plan_name", "cost", "leads"],
        "rows": [{"plan_id": 1001, "plan_name": "抖音-线索-01", "cost": 100.0, "leads": 10}],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["period_changes"]
    assert any(item["metric"] == "cost" for item in result["period_changes"])
    assert "环比" in nodes._fallback_report({**state, **result})


def test_anomaly_probe_uses_deterministic_query(monkeypatch):
    monkeypatch.setattr(
        nodes, "_resolve_range", lambda question: (date(2026, 12, 7), date(2026, 12, 7))
    )
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            ["plan_id", "plan_name", "cost", "leads", "cpl"],
            [
                {
                    "plan_id": 1003,
                    "plan_name": "抖音-线索-03",
                    "cost": 450.0,
                    "leads": 3,
                    "cpl": 150.0,
                }
            ],
        ),
    )
    state = {
        "question": "昨天有没有线索成本异常的计划",
        "rows": [],
        "columns": [],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["rows"]
    assert any(item["metric"] == "cpl" for item in result["anomalies"])


def test_gen_sql_template_passes_guard():
    state = {"question": "上周各计划消耗和线索成本", "trace": [], "retry_count": 0}
    result = nodes.gen_sql_node(state)
    assert "SELECT" in result["sql"].upper()
    guard = validate_sql(result["sql"], known_columns=nodes._known_columns())
    assert guard.ok, guard.message


def test_gen_sql_channel_filter():
    state = {"question": "最近7天抖音渠道的消耗", "trace": [], "retry_count": 0}
    result = nodes.gen_sql_node(state)
    assert "p.channel = 'douyin'" in result["sql"]


def test_graph_end_to_end_with_mock_db(monkeypatch):
    rows = [
        {
            "plan_id": 1001,
            "plan_name": "抖音-线索-01",
            "channel": "douyin",
            "cost": 1500.0,
            "impression": 50000,
            "click": 1000,
            "leads": 10,
            "conversion": 50,
            "revenue": 2000.0,
            "cpl": 150.0,
            "ctr": 0.02,
            "cvr": 0.05,
            "cpm": 30.0,
            "roi": 1.33,
        }
    ]
    columns = list(rows[0])
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (columns, rows),
    )

    result = run_agent("上周各计划消耗和线索成本")

    assert result["intent"] == "in_scope"
    assert result["sql_valid"] is True
    assert len(result["rows"]) == 1
    # 回答正文直出（不再套 **回答** 标题），建议栏按需附加
    assert not result["report"].startswith("**")
    assert result["report"].startswith("共 1 项")
    assert "核心数据" not in result["report"]
    executed_nodes = [item["node"] for item in result["trace"]]
    assert "validate_sql" in executed_nodes
    assert "execute_sql" in executed_nodes
    assert "gen_report" in executed_nodes


def test_graph_rejects_unsafe_question():
    result = run_agent("把 ad_stat 表删了")
    assert result["intent"] == "unsafe"
    assert "拦截" in result["report"]
    executed_nodes = [item["node"] for item in result["trace"]]
    assert "execute_sql" not in executed_nodes


def test_graph_empty_result(monkeypatch):
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (["plan_name", "cost", "leads", "cpl"], []),
    )
    result = run_agent("上周各计划消耗和线索成本")
    assert "未查询到" in result["report"]


def test_empty_question_raises():
    with pytest.raises(ValueError):
        run_agent("  ")


def test_fallback_report_without_leads_column():
    report = nodes._fallback_report(
        {
            "rows": [{"channel": "douyin", "cost": 100.0, "cpl": 10.0}],
            "columns": ["channel", "cost", "cpl"],
            "anomalies": [],
        }
    )
    assert "0 条线索" not in report
    assert "消耗 100 元" in report


def test_multiturn_followup(monkeypatch):
    from app.core import context as context_store

    context_store.clear_memory()
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            ["plan_name", "cost"],
            [{"plan_name": "快手-01", "cost": 100.0}],
        ),
    )

    first = run_agent("最近7天抖音的消耗", session_id="mt-1")
    second = run_agent("那快手呢", session_id="mt-1")

    assert first["intent"] == "in_scope"
    assert second["intent"] == "in_scope"
    assert "kuaishou" in second["sql"]


def test_followup_uses_current_turn_time(monkeypatch):
    from app.core import context as context_store

    context_store.clear_memory()
    monkeypatch.setattr(
        nodes.db, "execute_select", lambda sql, max_rows=None: ([], [])
    )

    run_agent("最近7天抖音的消耗", session_id="mt-2")
    second = run_agent("那最近30天呢", session_id="mt-2")

    expected_start = (date.today() - timedelta(days=29)).isoformat()
    assert expected_start in second["sql"]
    # 追问未带渠道，沿用上一轮宾语
    assert "douyin" in second["sql"]


def test_threshold_filter_not_treated_as_anomaly():
    assert nodes._anomaly_requirements("上周消耗高于 5000 的计划") is None
    assert nodes._anomaly_requirements("上周消耗低于 100 的计划") is None
    assert nodes._anomaly_requirements("上周有没有消耗异常的计划") is not None

    state = {
        "question": "上周消耗高于 5000 的计划",
        "original_question": "上周消耗高于 5000 的计划",
        "rows": [{"plan_name": "抖音-01", "cost": 6000.0}],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    assert result["result_ok"] is True
    assert "rows" not in result


def test_anomaly_probe_merges_anomalies_only(monkeypatch):
    monkeypatch.setattr(
        nodes, "_period_changes", lambda state: [{"metric": "cost"}]
    )
    monkeypatch.setattr(
        nodes.db,
        "execute_select",
        lambda sql, max_rows=None: (
            ["plan_id", "plan_name", "cost", "leads", "cpl"],
            [
                {
                    "plan_id": 1003,
                    "plan_name": "抖音-线索-03",
                    "cost": 450.0,
                    "leads": 3,
                    "cpl": 150.0,
                }
            ],
        ),
    )
    user_rows = [{"plan_name": "抖音-线索-03", "cost": 450.0}]
    state = {
        "question": "昨天有没有线索成本异常的计划",
        "original_question": "昨天有没有线索成本异常的计划",
        "rows": user_rows,
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "retry_count": 0,
        "trace": [],
    }
    result = nodes.check_result_node(state)
    # 不返回 rows/columns，保留用户结果
    assert "rows" not in result
    assert any(item["metric"] == "cpl" for item in result["anomalies"])
    assert result["period_changes"] == [{"metric": "cost"}]


def test_process_description_is_in_scope():
    questions = (
        "素材更新后点击率有变化吗",
        "预算修改后消耗有没有下降",
        "每个 token 的成本是多少",
        "上周删掉低效素材之后转化率有没有提升",
    )
    for question in questions:
        assert nodes.intent_node({"question": question, "trace": []})["intent"] == (
            "in_scope"
        ), question


def test_extract_user_thresholds_prefers_longest_alias():
    assert nodes._extract_user_thresholds("CPL 超过 200 的计划")["cpl"] == {
        "op": "gt",
        "value": 200.0,
    }
    thresholds = nodes._extract_user_thresholds("线索成本超过 200 的计划")
    assert thresholds == {"cpl": {"op": "gt", "value": 200.0}}
    assert nodes._extract_user_thresholds("CTR 低于 2% 的计划")["ctr"] == {
        "op": "lt",
        "value": 0.02,
    }


def test_fallback_applies_user_threshold_having():
    sql, _ = nodes._fallback_sql("线索成本超过 200 的计划", "线索成本超过 200 的计划")
    assert "HAVING" in sql
    assert "200.0" in sql
    assert "SUM(s.cost) / NULLIF(SUM(s.leads), 0) > 200.0" in sql


def test_fallback_ranking_limits_one_row():
    sql, _ = nodes._fallback_sql("哪个计划昨天消耗最高", "哪个计划昨天消耗最高")
    assert "ORDER BY cost DESC" in sql
    assert "LIMIT 1" in sql


def test_fallback_comparison_returns_guidance():
    sql, reason = nodes._fallback_sql(
        "抖音和快手哪个渠道的线索成本更低", "抖音和快手哪个渠道的线索成本更低"
    )
    assert sql == ""
    assert "对比" in reason


def test_fallback_causal_returns_guidance():
    sql, reason = nodes._fallback_sql("为什么上周转化率下降了", "为什么上周转化率下降了")
    assert sql == ""
    assert "原因分析" in reason


def test_fallback_trend_returns_guidance():
    sql, reason = nodes._fallback_sql("最近7天消耗趋势怎么样", "最近7天消耗趋势怎么样")
    assert sql == ""
    assert "趋势" in reason


def test_public_response_contract(monkeypatch):
    from app.core.graph import _public_anomalies, public_response

    rows = [
        {
            "plan_name": "抖音-线索-01",
            "channel": "douyin",
            "cost": 1500.0,
            "leads": 10,
            "cpl": 150.0,
        }
    ]
    columns = list(rows[0])
    monkeypatch.setattr(
        nodes.db, "execute_select", lambda sql, max_rows=None: (columns, rows)
    )

    payload = public_response(run_agent("上周各计划消耗和线索成本"))

    for key in (
        "validate_msg",
        "row_count",
        "truncated",
        "model",
        "created_at",
        "column_meta",
        "trace",
    ):
        assert key in payload
    assert payload["row_count"] == len(payload["rows"]) == 1
    assert payload["column_meta"]
    assert all(item["label"] for item in payload["column_meta"])
    assert all("status" in item and "duration_ms" in item for item in payload["trace"])
    aliased = _public_anomalies(
        [{"metric": "cpl", "metric_name": "线索成本", "deviation": 2.5}]
    )[0]
    assert aliased["metric_label"] == "线索成本"
    assert aliased["ratio"] == 2.5


def test_merged_intent_out_of_scope_answers_general(monkeypatch):
    class MergedLLM:
        available = True
        last_usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

        def chat(self, *args, **kwargs):
            return json.dumps(
                {
                    "intent": "out_of_scope",
                    "intent_reason": "天气与投放无关",
                    "sql": "",
                    "reason": "",
                },
                ensure_ascii=False,
            )

    monkeypatch.setattr(nodes, "llm_client", MergedLLM())
    result = run_agent("抖音明天的天气怎么样")

    assert result["intent"] == "out_of_scope"
    assert result["general_answer"] is True
    assert "投放数据分析" in result["report"]
    assert "安全校验" not in result["report"]
    assert "execute_sql" not in [item["node"] for item in result["trace"]]


def test_merged_intent_in_scope_uses_generated_sql(monkeypatch):
    expected = (
        "SELECT SUM(cost) AS cost FROM ad_stat "
        "WHERE stat_date BETWEEN '2026-12-01' AND '2026-12-07'"
    )

    class MergedLLM:
        available = True
        last_usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

        def chat(self, *args, **kwargs):
            return json.dumps(
                {"intent": "in_scope", "intent_reason": "", "sql": expected, "reason": "汇总"},
                ensure_ascii=False,
            )

    monkeypatch.setattr(nodes, "llm_client", MergedLLM())
    result = nodes.gen_sql_node({"question": "12月1日到12月7日总消耗是多少", "trace": []})

    assert result["intent"] == "in_scope"
    assert result["sql"] == expected
    assert result["trace"][-1]["status"] == "success"


def test_fallback_report_answers_asked_metric():
    rows = [
        {"plan_id": 1003, "plan_name": "抖音-线索-03", "cost": 1335313.95, "roi": 0.54},
        {"plan_id": 1009, "plan_name": "小红书-线索-09", "cost": 404660.05, "roi": 0.56},
        {"plan_id": 1011, "plan_name": "小红书-线索-11", "cost": 494723.47, "roi": 0.75},
    ]
    report = nodes._fallback_report(
        {
            "question": "上周投产比最差的三个计划是哪些",
            "rows": rows,
            "columns": ["plan_id", "plan_name", "cost", "roi"],
            "anomalies": [],
        }
    )
    # 必须回答问到的指标（投产比），而不是只报消耗
    assert "投产比 0.54" in report
    # 对象列优先计划名，而不是渠道
    assert "抖音-线索-03" in report
    assert "小红书-线索-11" in report


def test_metric_answer_prefers_plan_name_over_channel():
    rows = [{"plan_id": 1003, "plan_name": "抖音-线索-03", "channel": "douyin", "cost": 100.0}]
    answer = nodes._metric_answer(
        rows, ["plan_id", "plan_name", "channel", "cost"], question="各计划消耗"
    )
    assert "抖音-线索-03" in answer
    assert "抖音：" not in answer


def test_metric_answer_formats_ctr_ranking():
    rows = [
        {"plan_id": 1002, "plan_name": "抖音-线索-02", "ctr": 0.0251},
        {"plan_id": 1005, "plan_name": "快手-线索-05", "ctr": 0.008},
    ]
    answer = nodes._metric_answer(
        rows, ["plan_id", "plan_name", "ctr"], question="各计划的点击率排名"
    )
    assert "点击率 2.51%" in answer
    assert "抖音-线索-02" in answer


def test_metric_answer_compare_two_objects_gives_diff():
    rows = [
        {"channel": "kuaishou", "cpl": 70.55},
        {"channel": "douyin", "cpl": 125.05},
    ]
    answer = nodes._metric_answer(
        rows, ["channel", "cpl"], question="抖音和快手上周线索成本谁更低，差多少"
    )
    assert "快手" in answer and "抖音" in answer
    assert "相差 54.50元" in answer


def test_gen_sql_inherits_previous_range_for_followup():
    state = {
        "question": "抖音里面呢",
        "original_question": "抖音里面呢",
        "inherited_date_range": ["2026-11-30", "2026-12-06"],
        "trace": [],
        "retry_count": 0,
    }
    result = nodes.gen_sql_node(state)
    assert "2026-11-30" in result["sql"]
    assert "2026-12-06" in result["sql"]
    assert "douyin" in result["sql"]
    assert result["time_matched"] is True
    assert result["date_start"] == "2026-11-30"
    assert result["date_end"] == "2026-12-06"


def test_gen_sql_own_time_wins_over_inherited():
    state = {
        "question": "那最近30天呢",
        "original_question": "那最近30天呢",
        "inherited_date_range": ["2026-11-30", "2026-12-06"],
        "trace": [],
        "retry_count": 0,
    }
    result = nodes.gen_sql_node(state)
    assert "2026-11-30" not in result["sql"]
    expected_start = (date.today() - timedelta(days=29)).isoformat()
    assert expected_start in result["sql"]


def test_followup_inherits_previous_time_range(monkeypatch):
    from app.core import context as context_store

    context_store.clear_memory()
    monkeypatch.setattr(
        nodes.db, "execute_select", lambda sql, max_rows=None: ([], [])
    )

    first = run_agent("上周投产比最差的三个计划是哪些", session_id="mt-inherit")
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", first["sql"])
    assert len(dates) == 2
    second = run_agent("抖音里面呢", session_id="mt-inherit")
    # 追问未带时间：继承上一轮的上周区间，而不是退回最近 7 天
    assert dates[0] in second["sql"]
    assert dates[1] in second["sql"]
    assert second["date_start"] == dates[0]
    assert "douyin" in second["sql"]


def test_enforce_stat_date_aligns_single_predicate_only():
    single = "SELECT SUM(cost) FROM t WHERE stat_date BETWEEN '2026-12-19' AND '2026-12-19'"
    assert "2026-12-10" in nodes._enforce_stat_date(single, date(2026, 12, 10), date(2026, 12, 10))
    assert "2026-12-19" not in nodes._enforce_stat_date(single, date(2026, 12, 10), date(2026, 12, 10))
    equal = "SELECT SUM(cost) FROM t WHERE stat_date = '2026-12-19'"
    assert "BETWEEN '2026-12-08' AND '2026-12-10'" in nodes._enforce_stat_date(
        equal, date(2026, 12, 8), date(2026, 12, 10)
    )
    multi = (
        "SELECT SUM(cost) FROM t WHERE (stat_date BETWEEN '2026-12-01' AND '2026-12-02') "
        "OR (stat_date BETWEEN '2026-12-08' AND '2026-12-09')"
    )
    assert nodes._enforce_stat_date(multi, date(2026, 12, 10), date(2026, 12, 10)) == multi


def test_gen_sql_anchors_relative_time_to_imported_span(monkeypatch):
    class WrongDateLLM(DisabledLLM):
        available = True

        def chat(self, *args, **kwargs):
            return json.dumps(
                {
                    "intent": "in_scope",
                    "intent_reason": "brand cost",
                    "sql": (
                        "SELECT SUM(cost) AS cost FROM imp_bilibili "
                        "WHERE stat_date BETWEEN '2026-12-20' AND '2026-12-20' LIMIT 10"
                    ),
                    "reason": "",
                }
            )

    monkeypatch.setattr(nodes, "llm_client", WrongDateLLM())
    monkeypatch.setattr(
        nodes.meta_store,
        "match_imported_table",
        lambda q, engine=None: {"table_name": "imp_bilibili", "display_name": "哔哩哔哩投放数据"},
    )
    monkeypatch.setattr(
        nodes, "_latest_imported_range", lambda q="": (date(2026, 12, 8), date(2026, 12, 10))
    )
    monkeypatch.setattr(
        nodes, "_resolve_range_detail", lambda q: (date(2026, 12, 20), date(2026, 12, 20), True)
    )
    monkeypatch.setattr(
        nodes,
        "resolve_date_range_detail",
        lambda q, base_date=None: (date(2026, 12, 10), date(2026, 12, 10), True),
    )

    result = nodes.gen_sql_node(
        {"question": "鱼跃昨天消耗", "original_question": "鱼跃昨天消耗", "trace": []}
    )
    assert result["date_start"] == "2026-12-10"
    assert result["date_end"] == "2026-12-10"
    assert "2026-12-10" in result["sql"] and "2026-12-20" not in result["sql"]
    assert "最新数据日 2026-12-10" in result["range_note"]


def test_enforce_stat_date_aligns_multi_period_compare():
    sql = (
        "SELECT '本周' AS period, SUM(cost) FROM ad_stat "
        "WHERE stat_date BETWEEN '2026-12-19' AND '2026-12-19' "
        "UNION ALL "
        "SELECT '上周' AS period, SUM(cost) FROM ad_stat "
        "WHERE stat_date BETWEEN '2026-12-13' AND '2026-12-19'"
    )
    periods = [(date(2026, 12, 21), date(2026, 12, 21)), (date(2026, 12, 14), date(2026, 12, 20))]
    result = nodes._enforce_stat_date(sql, date(2026, 12, 14), date(2026, 12, 21), periods)
    assert "BETWEEN '2026-12-21' AND '2026-12-21'" in result
    assert "BETWEEN '2026-12-14' AND '2026-12-20'" in result
    assert "'2026-12-19'" not in result
    # 谓词数与时段数不一致时保持原样，避免误改复杂 SQL
    single_period_sql = (
        "SELECT SUM(cost) FROM ad_stat WHERE stat_date BETWEEN '2026-12-19' AND '2026-12-19'"
    )
    assert (
        nodes._enforce_stat_date(single_period_sql, date(2026, 12, 14), date(2026, 12, 21), periods)
        == single_period_sql
    )


def test_gen_sql_compare_periods_injects_ranges_and_aligns_sql(monkeypatch):
    class CaptureLLM(DisabledLLM):
        available = True
        last_prompt = ""

        def chat(self, *args, **kwargs):
            self.last_prompt = args[1] if len(args) > 1 else str(kwargs.get("user") or "")
            return json.dumps(
                {
                    "intent": "in_scope",
                    "intent_reason": "compare periods",
                    "sql": (
                        "SELECT '本周' AS period, SUM(cost) AS cost FROM ad_stat "
                        "WHERE stat_date BETWEEN '2026-12-19' AND '2026-12-19' "
                        "UNION ALL "
                        "SELECT '上周' AS period, SUM(cost) AS cost FROM ad_stat "
                        "WHERE stat_date BETWEEN '2026-12-13' AND '2026-12-19'"
                    ),
                    "reason": "",
                }
            )

    fake = CaptureLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes.meta_store, "match_imported_table", lambda q, engine=None: None)
    monkeypatch.setattr(nodes, "_latest_stat_date", lambda: date(2026, 12, 21))
    monkeypatch.setattr(
        nodes, "_resolve_range_detail", lambda q: (date(2026, 12, 14), date(2026, 12, 20), True)
    )

    result = nodes.gen_sql_node(
        {"question": "本周和上周的消耗对比", "original_question": "本周和上周的消耗对比", "trace": []}
    )
    assert result["date_start"] == "2026-12-14"
    assert result["date_end"] == "2026-12-21"
    assert "对比时段：本周 2026-12-21 至 2026-12-21" in result["range_note"]
    assert "上周 2026-12-14 至 2026-12-20" in result["range_note"]
    assert "本周：2026-12-21 至 2026-12-21" in fake.last_prompt
    assert "上周：2026-12-14 至 2026-12-20" in fake.last_prompt
    assert "BETWEEN '2026-12-21' AND '2026-12-21'" in result["sql"]
    assert "BETWEEN '2026-12-14' AND '2026-12-20'" in result["sql"]


def test_gen_sql_compare_periods_outside_imported_span_not_inverted(monkeypatch):
    class FutureLLM(DisabledLLM):
        available = True

        def chat(self, *args, **kwargs):
            return json.dumps(
                {
                    "intent": "in_scope",
                    "intent_reason": "future compare",
                    "sql": (
                        "SELECT 'p1' AS period, SUM(cost) AS cost FROM imp_bilibili "
                        "WHERE stat_date BETWEEN '2026-12-01' AND '2026-12-02' "
                        "UNION ALL "
                        "SELECT 'p2' AS period, SUM(cost) AS cost FROM imp_bilibili "
                        "WHERE stat_date BETWEEN '2026-12-03' AND '2026-12-04'"
                    ),
                    "reason": "",
                }
            )

    monkeypatch.setattr(nodes, "llm_client", FutureLLM())
    monkeypatch.setattr(
        nodes.meta_store,
        "match_imported_table",
        lambda q, engine=None: {"table_name": "imp_bilibili", "display_name": "哔哩哔哩投放数据"},
    )
    monkeypatch.setattr(
        nodes, "_latest_imported_range", lambda q="": (date(2026, 12, 8), date(2026, 12, 10))
    )
    monkeypatch.setattr(nodes, "_latest_stat_date", lambda: date(2026, 12, 21))
    result = nodes.gen_sql_node(
        {
            "question": "12/15-12/18和12/19-12/20消耗对比",
            "original_question": "12/15-12/18和12/19-12/20消耗对比",
            "trace": [],
        }
    )
    assert result["date_start"] == "2026-12-15"
    assert result["date_end"] == "2026-12-20"
    assert "2026-12-15 至 2026-12-18" in result["range_note"]
    assert "2026-12-19 至 2026-12-20" in result["range_note"]
    assert "2026-12-19 至 2026-12-10" not in result["range_note"]
    assert "BETWEEN '2026-12-15' AND '2026-12-18'" in result["sql"]
    assert "BETWEEN '2026-12-19' AND '2026-12-20'" in result["sql"]


def test_ranking_reference_and_contradiction_detection():
    rows = [
        {"plan_name": "智能手表", "revenue": 15177},
        {"plan_name": "血糖仪", "revenue": 40168},
        {"plan_name": "血压计", "revenue": 20000},
    ]
    reference = nodes._ranking_reference(rows, ["plan_name", "revenue"], "各计划成交金额排名")
    assert "最高 血糖仪" in reference
    assert "其次 血压计" in reference
    assert nodes._ranking_contradiction("成交金额最高的是智能手表 15,177 元，其次血糖仪 40,168 元。")
    assert not nodes._ranking_contradiction("成交金额最高的是血糖仪 40,168 元，其次智能手表 15,177 元。")
    assert not nodes._ranking_contradiction(
        "消耗最高的是计划 1003，花费 15,177 元，其次计划 1009 花费 40,168 元。"
    )


def test_revenue_and_conversion_ranking_metric_and_fallback():
    assert nodes._ranking_metric("各计划成交金额排名") == "revenue"
    assert nodes._ranking_metric("按成交额从高到低") == "revenue"
    assert nodes._ranking_metric("转化数最高的计划") == "conversion"
    rows = [
        {"plan_name": "智能手表", "revenue": 15177},
        {"plan_name": "血糖仪", "revenue": 40168},
        {"plan_name": "血压计", "revenue": 20000},
    ]
    answer = nodes._metric_answer(rows, ["plan_name", "revenue"], False, "各计划成交金额排名")
    assert "血糖仪：成交金额 4.0 万元" in answer
    sql = nodes._apply_ranking(
        "SELECT plan_id, SUM(revenue) AS revenue, SUM(cost) AS cost FROM ad_stat "
        "GROUP BY plan_id ORDER BY cost DESC",
        "各计划成交金额排名",
    )
    assert "ORDER BY revenue DESC" in sql
    assert "LIMIT 10" in sql


def test_gen_sql_marks_unsupported_metric_boundary(monkeypatch):
    class ProfitLLM(DisabledLLM):
        available = True

        def chat(self, *args, **kwargs):
            return json.dumps(
                {
                    "intent": "in_scope",
                    "intent_reason": "revenue fallback",
                    "sql": (
                        "SELECT SUM(revenue) AS revenue FROM imp_bilibili "
                        "WHERE stat_date BETWEEN '2026-12-08' AND '2026-12-10' LIMIT 10"
                    ),
                    "reason": "",
                }
            )

    monkeypatch.setattr(nodes, "llm_client", ProfitLLM())
    monkeypatch.setattr(
        nodes.meta_store,
        "match_imported_table",
        lambda q, engine=None: {"table_name": "imp_bilibili", "display_name": "哔哩哔哩投放数据"},
    )
    monkeypatch.setattr(
        nodes, "_latest_imported_range", lambda q="": (date(2026, 12, 8), date(2026, 12, 10))
    )
    result = nodes.gen_sql_node(
        {"question": "鱼跃的利润是多少", "original_question": "鱼跃的利润是多少", "trace": []}
    )
    assert "利润" in result["metric_boundary_note"]
    assert "无法计算" in result["metric_boundary_note"]
    assert result["range_note"] == ""
