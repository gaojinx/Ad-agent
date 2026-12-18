"""上下文管理测试：槽位抽取、追问改写、历史构建、持久化降级、LLM history 注入。"""

import time
from types import SimpleNamespace

from app.config import get_settings
from app.core import context as context_store
from app.core.llm import llm_client


def _make_context() -> context_store.SessionContext:
    return context_store.SessionContext(
        session_id="s1",
        title="最近7天抖音的消耗",
        slots={
            "channel": "douyin",
            "time": {"expr": "最近7天", "start": "2026-12-02", "end": "2026-12-08"},
            "metrics": ["cost"],
            "dimension": "channel",
        },
        turns=[
            context_store.Turn(
                seq=1,
                question="最近7天抖音的消耗",
                rewritten="最近7天抖音的消耗",
                answer="上周合计消耗 100 元",
                mode="standalone",
            )
        ],
    )


# ---------------------------------------------------------------- 槽位抽取
def test_extract_slots_channel_time_metrics():
    slots = context_store.extract_slots("最近7天抖音的消耗和线索成本")
    assert slots["channel"] == "douyin"
    assert slots["time"]["expr"] == "最近7天"
    assert "cost" in slots["metrics"] and "cpl" in slots["metrics"]


def test_extract_slots_empty_question():
    assert context_store.extract_slots("") == {}


# ---------------------------------------------------------------- 追问改写
def test_resolve_standalone_without_context():
    resolved = context_store.resolve_question(None, "最近7天各渠道的消耗")
    assert resolved.mode == "standalone"
    assert resolved.question == "最近7天各渠道的消耗"
    assert resolved.hint == ""


def test_calendar_question_is_never_rewritten_as_ad_followup():
    resolved = context_store.resolve_question(_make_context(), "今天是几号")
    assert resolved.mode == "standalone"
    assert resolved.question == "今天是几号"
    assert resolved.hint == ""
    assert "channel" not in resolved.slots
    assert "metrics" not in resolved.slots


def test_general_question_is_never_rewritten_as_ad_followup():
    resolved = context_store.resolve_question(_make_context(), "今天杭州天气怎么样")
    assert resolved.mode == "standalone"
    assert resolved.question == "今天杭州天气怎么样"
    assert resolved.hint == ""
    assert "channel" not in resolved.slots


def test_short_general_questions_do_not_inherit_ad_slots():
    for question in (
        "在吗",
        "你几岁",
        "1+1等于几",
        "写一首诗",
        "推荐个餐厅",
        "北京怎么走",
    ):
        resolved = context_store.resolve_question(_make_context(), question)
        assert resolved.mode == "standalone", question
        assert resolved.question == question
        assert resolved.hint == "", question
        assert "channel" not in resolved.slots, question


def test_ad_followups_still_inherit_context():
    assert context_store.resolve_question(_make_context(), "为什么").mode == "hint"
    assert context_store.resolve_question(_make_context(), "消耗呢").mode == "hint"
    assert context_store.resolve_question(_make_context(), "昨天呢").mode == "swap"


def test_pure_correction_replays_last_effective_question():
    """“重新判断/再分析”没有业务对象，应回放上一轮问题，而不是当域外问题。"""
    for question in ("重新判断", "再分析一下", "重新算一下", "再判断"):
        resolved = context_store.resolve_question(_make_context(), question)
        assert resolved.mode == "swap", question
        assert resolved.question == "最近7天抖音的消耗", question


def test_attachment_memory_is_session_scoped():
    context_store.remember_attachments("s-attach", ["f_1", "f_2"])
    assert context_store.last_attachments("s-attach") == ["f_1", "f_2"]
    assert context_store.last_attachments("s-other") == []


def test_general_turn_does_not_become_swap_base():
    context = _make_context()
    context.turns.append(
        context_store.Turn(
            seq=2,
            question="今天杭州天气怎么样",
            rewritten="今天杭州天气怎么样",
            intent="out_of_scope",
            mode="standalone",
        )
    )
    resolved = context_store.resolve_question(context, "昨天呢")
    assert resolved.mode == "swap"
    assert resolved.question == "昨天抖音的消耗"


def test_resolve_slot_swap_channel():
    resolved = context_store.resolve_question(_make_context(), "那快手呢")
    assert resolved.mode == "swap"
    assert resolved.question == "最近7天快手的消耗"
    # 槽位继承：渠道换成快手，时间沿用上一轮
    assert resolved.slots["channel"] == "kuaishou"
    assert resolved.slots["time"]["expr"] == "最近7天"


def test_resolve_slot_swap_time():
    resolved = context_store.resolve_question(_make_context(), "换成最近30天")
    assert resolved.mode == "swap"
    assert resolved.question == "最近30天抖音的消耗"


def test_resolve_hint_mode_for_complex_followup():
    resolved = context_store.resolve_question(_make_context(), "它的环比变化怎么样")
    assert resolved.mode == "hint"
    assert resolved.question == "它的环比变化怎么样"
    assert "时间范围=最近7天" in resolved.hint
    assert "渠道=抖音" in resolved.hint


def test_resolve_standalone_resets_slots():
    resolved = context_store.resolve_question(_make_context(), "上月小红书的转化率")
    assert resolved.mode == "standalone"
    assert resolved.slots["channel"] == "xiaohongshu"
    assert resolved.slots["time"]["expr"] == "上月"


# ---------------------------------------------------------------- 历史构建
def _context_with_turns(count: int, summary: str = "") -> context_store.SessionContext:
    turns = [
        context_store.Turn(
            seq=index + 1,
            question=f"第{index + 1}轮的问题",
            rewritten=f"第{index + 1}轮的问题",
            answer=f"第{index + 1}轮的回答",
            mode="standalone",
        )
        for index in range(count)
    ]
    return context_store.SessionContext(session_id="s2", turns=turns, summary=summary)


def test_build_history_limits_turns():
    messages, summary = context_store.build_history(
        _context_with_turns(5), max_turns=3, max_chars=4000
    )
    # 3 轮 = 6 条消息，且最旧的一轮被裁掉
    assert len(messages) == 6
    assert messages[0]["content"] == "第3轮的问题"
    assert summary == ""


def test_build_history_respects_char_budget():
    messages, _summary = context_store.build_history(
        _context_with_turns(5), max_turns=5, max_chars=60
    )
    assert len(messages) < 10
    # 预算不足时至少保留最近一轮
    assert messages[-2]["content"] == "第5轮的问题"


def test_build_history_returns_summary():
    messages, summary = context_store.build_history(
        _context_with_turns(2, summary="早期讨论过抖音 CPL 异常")
    )
    assert summary == "早期讨论过抖音 CPL 异常"
    assert len(messages) == 4


def test_build_history_without_context():
    assert context_store.build_history(None) == ([], "")


# ---------------------------------------------------------------- record_turn / 持久化
class FakeConn:
    def __init__(self, statements):
        self.statements = statements

    def execute(self, sql, params=None):
        self.statements.append((str(sql), params))


class FakeBegin:
    def __init__(self, statements):
        self.statements = statements

    def __enter__(self):
        return FakeConn(self.statements)

    def __exit__(self, *args):
        return False


class FakeEngine:
    def __init__(self):
        self.statements: list[tuple[str, dict | None]] = []

    def begin(self):
        return FakeBegin(self.statements)


def test_record_turn_dual_write_to_engine(monkeypatch):
    engine = FakeEngine()
    monkeypatch.setattr(context_store, "_rw_engine", lambda: engine)
    monkeypatch.setattr(context_store, "_response_json_ready", True)
    context_store.clear_memory()

    context_store.record_turn(
        "s9",
        question="最近7天抖音的消耗",
        rewritten="最近7天抖音的消耗",
        answer="消耗 100 元",
        sql="SELECT 1",
        intent="in_scope",
        slots={"channel": "douyin"},
        mode="standalone",
        request_id="req-9",
        response={"report": "消耗 100 元", "rows": [{"cost": 100}], "request_id": "req-9"},
    )

    upserts = [item for item in engine.statements if "chat_session" in item[0]]
    inserts = [item for item in engine.statements if "chat_turn" in item[0]]
    assert len(upserts) == 1 and len(inserts) == 1
    assert inserts[0][1]["seq"] == 1
    assert '"channel": "douyin"' in upserts[0][1]["slots"]
    assert "response_json" in inserts[0][0]
    assert '"report": "消耗 100 元"' in inserts[0][1]["response_json"]

    context = context_store.load("s9")
    assert context is not None and context.turn_count == 1
    assert context.turns[0].question == "最近7天抖音的消耗"


def test_compact_response_json_truncates_heavy_payload():
    raw = context_store._compact_response_json(
        {
            "report": "报告",
            "rows": [{"x": "a" * 1_000_000}],
            "trace": [{"detail": "b" * 100_000}],
            "follow_up": "继续",
        }
    )
    parsed = context_store.json.loads(raw)
    assert parsed["report"] == "报告"
    assert parsed["follow_up"] == "继续"
    assert parsed["truncated"] is True
    assert parsed["rows"] == []


def test_load_turns_restores_response_json(monkeypatch):
    class FakeTurnResult:
        def scalar(self):
            return 1

        def mappings(self):
            return self

        def all(self):
            return [
                {
                    "seq": 1,
                    "question": "最近7天消耗",
                    "rewritten": "最近7天消耗",
                    "answer": "消耗 100 元",
                    "sql_text": "SELECT 1",
                    "intent": "in_scope",
                    "created_at": "2026-12-17T10:00:00",
                    "request_id": "req-1",
                    "response_json": '{"report":"消耗 100 元","rows":[{"cost":100}],"request_id":"req-1"}',
                }
            ]

    class FakeReadConn:
        def execute(self, sql, params=None):
            return FakeTurnResult()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeReadEngine:
        def connect(self):
            return FakeReadConn()

    monkeypatch.setattr(context_store, "_ro_engine", lambda: FakeReadEngine())
    monkeypatch.setattr(context_store, "_request_id_column_ready", True)
    monkeypatch.setattr(context_store, "_response_json_ready", True)

    turns = context_store.load_turns("s1", owner_id="u1")
    assert turns and len(turns) == 1
    assert turns[0]["request_id"] == "req-1"
    assert turns[0]["response"]["rows"] == [{"cost": 100}]


def test_load_turns_restores_feedback_state(monkeypatch):
    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def scalar(self):
            return 1

        def mappings(self):
            return self

        def all(self):
            return self._rows

    class FakeReadConn:
        def execute(self, sql, params=None):
            text_sql = str(sql)
            if "FROM suggestion_feedback" in text_sql:
                return FakeResult(
                    [
                        {"request_id": "req-1", "rating": "bad", "reason": "口径不对"},
                        {"request_id": "req-1", "rating": "good", "reason": "旧反馈"},
                    ]
                )
            if "FROM chat_turn" in text_sql:
                return FakeResult(
                    [
                        {
                            "seq": 1,
                            "question": "最近7天消耗",
                            "rewritten": "最近7天消耗",
                            "answer": "消耗 100 元",
                            "sql_text": "SELECT 1",
                            "intent": "in_scope",
                            "created_at": "2026-12-17T10:00:00",
                            "request_id": "req-1",
                            "response_json": '{"report":"消耗 100 元","request_id":"req-1"}',
                        }
                    ]
                )
            return FakeResult([])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeReadEngine:
        def connect(self):
            return FakeReadConn()

    monkeypatch.setattr(context_store, "_ro_engine", lambda: FakeReadEngine())
    monkeypatch.setattr(context_store, "_request_id_column_ready", True)
    monkeypatch.setattr(context_store, "_response_json_ready", True)

    turns = context_store.load_turns("s1", owner_id="u1")
    assert turns and len(turns) == 1
    assert turns[0]["feedback"] == "down"
    assert turns[0]["feedback_reason"] == "口径不对"


def test_delete_turns_updates_count_and_drops_memory(monkeypatch):
    statements: list[tuple[str, dict | None]] = []

    class FakeResult:
        def __init__(self, *, scalar=None, rowcount=0):
            self._scalar = scalar
            self.rowcount = rowcount

        def scalar(self):
            return self._scalar

    class FakeConn:
        def execute(self, sql, params=None):
            text_sql = str(sql)
            statements.append((text_sql, params))
            if text_sql.startswith("SELECT 1 FROM chat_session"):
                return FakeResult(scalar=1)
            if text_sql.startswith("DELETE FROM chat_turn"):
                return FakeResult(rowcount=2)
            if "SELECT COALESCE(MAX(seq), 0)" in text_sql:
                return FakeResult(scalar=5)
            return FakeResult(rowcount=1)

    class FakeBegin:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, *args):
            return False

    class FakeEngine:
        def begin(self):
            return FakeBegin()

    monkeypatch.setattr(context_store, "_rw_engine", lambda: FakeEngine())
    monkeypatch.setattr(context_store, "_request_id_column_ready", True)
    monkeypatch.setattr(context_store, "_session_meta_ready", True)
    monkeypatch.setattr(context_store, "ensure_session_owner_column", lambda: True)
    context_store._memory["s1"] = (time.time(), _make_context())

    removed = context_store.delete_turns("s1", request_ids=["req-1"], seqs=[2], owner_id="u1")
    assert removed == 2
    delete_sql, delete_params = next(
        (sql, params) for sql, params in statements if sql.startswith("DELETE FROM chat_turn")
    )
    assert "request_id IN" in delete_sql and "seq IN" in delete_sql
    assert delete_params["rids"] == ["req-1"] and delete_params["seqs"] == [2]
    update_sql, update_params = next(
        (sql, params) for sql, params in statements if "UPDATE chat_session" in sql
    )
    assert update_params["count"] == 5
    assert "s1" not in context_store._memory


def test_record_turn_survives_db_failure(monkeypatch):
    def _broken():
        raise RuntimeError("db down")

    monkeypatch.setattr(context_store, "_rw_engine", _broken)
    context_store.clear_memory()

    context_store.record_turn("s10", question="昨天各计划消耗", answer="ok")

    context = context_store.load("s10")
    assert context is not None and context.turn_count == 1


def test_record_turn_without_session_is_noop():
    context_store.record_turn(None, question="日报", answer="ok")  # 不应抛错
    assert context_store.load(None) is None


def test_load_readthrough_from_db(monkeypatch):
    context_store.clear_memory()
    preset = _make_context()
    calls = []

    def fake_db_load(session_id, *, engine=None, owner_id=None):
        calls.append(session_id)
        return preset

    monkeypatch.setattr(context_store, "_db_load", fake_db_load)
    assert context_store.load("s1") is preset
    assert context_store.load("s1") is preset
    # 第二次命中内存，不再穿透数据库
    assert len(calls) == 1


# ---------------------------------------------------------------- 摘要触发
def test_summary_not_triggered_when_context_is_small(monkeypatch):
    recording = []

    class RecordingThread:
        def __init__(self, *args, **kwargs):
            recording.append(kwargs.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(context_store.threading, "Thread", RecordingThread)
    context = context_store.SessionContext(session_id="s20", turn_count=5, summarized_seq=0)
    context_store._summarize_maybe(context)
    assert recording == []


def test_summary_triggered_when_model_budget_exceeded(monkeypatch):
    recording = []

    class RecordingThread:
        def __init__(self, *args, **kwargs):
            recording.append(kwargs.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(context_store.threading, "Thread", RecordingThread)
    monkeypatch.setattr(
        context_store,
        "context_budget",
        lambda settings=None: {"window": 1000, "history_tokens": 300, "summary_tokens": 100},
    )
    turns = [
        context_store.Turn(
            seq=index + 1,
            question=f"第{index + 1}轮问题" * 20,
            answer=f"第{index + 1}轮回答" * 20,
        )
        for index in range(8)
    ]
    context = context_store.SessionContext(session_id="s21", turns=turns, turn_count=8)
    context_store._summarize_maybe(context)
    assert recording and recording[0].startswith("ctx-compact-")


def test_model_window_scales_history_budget(monkeypatch):
    context = _context_with_turns(60)
    monkeypatch.setattr(
        context_store,
        "context_budget",
        lambda settings=None: {
            "window": 8000,
            "history_tokens": 200,
            "summary_tokens": 200,
            "summary_chars": 500,
        },
    )
    small, _ = context_store.build_history(context)
    monkeypatch.setattr(
        context_store,
        "context_budget",
        lambda settings=None: {
            "window": 128000,
            "history_tokens": 12000,
            "summary_tokens": 2000,
            "summary_chars": 2400,
        },
    )
    large, _ = context_store.build_history(context)
    assert 0 < len(small) < len(large)


def test_compact_context_uses_model_summary(monkeypatch):
    context = _context_with_turns(10)
    context_store._memory_put("s22", context)
    captured = {}

    def fake_chat(_system, prompt, **_kwargs):
        captured["prompt"] = prompt
        return "旧轮次摘要：讨论了抖音消耗与线索成本"

    monkeypatch.setattr(
        context_store,
        "llm_client",
        SimpleNamespace(available=True, chat=fake_chat),
    )
    assert context_store.compact_context("s22", keep=2) is True
    saved = context_store.load("s22")
    assert saved is not None
    assert "抖音消耗" in saved.summary
    assert saved.summarized_seq == 8
    assert "第1轮的问题" in captured["prompt"]


def test_compact_messages_falls_back_without_model(monkeypatch):
    monkeypatch.setattr(
        context_store,
        "llm_client",
        SimpleNamespace(available=False),
    )
    result = context_store.compact_messages(
        [
            {"role": "user", "text": "昨天渠道消耗怎么样"},
            {"role": "assistant", "text": "抖音消耗 79 万，投产比 1.12"},
        ],
        task_name="#1 日报",
        max_chars=800,
    )
    assert result["compressed"] is False
    assert "抖音消耗 79 万" in result["summary"]
    assert result["count"] == 2


def test_prepare_for_prompt_auto_compacts_over_budget(monkeypatch):
    context = _context_with_turns(12)
    history = context.turns
    for turn in history:
        turn.answer = turn.answer * 40
    context_store._memory_put("s23", context)
    monkeypatch.setattr(
        context_store,
        "context_budget",
        lambda settings=None: {
            "window": 8000,
            "history_tokens": 300,
            "summary_tokens": 100,
            "summary_chars": 400,
        },
    )
    monkeypatch.setattr(
        context_store,
        "llm_client",
        SimpleNamespace(
            available=True,
            chat=lambda *_args, **_kwargs: "已压缩：早期轮次讨论过抖音消耗异常",
        ),
    )
    assert context_store._over_budget(context) is True
    _, messages, summary, meta = context_store.prepare_for_prompt("s23")
    assert meta["compressed"] is True
    assert "早期轮次" in summary
    assert 0 < len(messages) < 24


# ---------------------------------------------------------------- llm.chat history
def test_llm_chat_injects_history_messages(monkeypatch):
    captured: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            captured.append(kwargs)
            message = SimpleNamespace(content='{"sql": "SELECT 1"}')
            choice = SimpleNamespace(message=message, finish_reason="stop")
            return SimpleNamespace(choices=[choice], usage=None)

    monkeypatch.setattr(
        llm_client,
        "_client",
        SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
    )
    # 配置完整性检查在 API 调用前：桩一个可用配置，避免依赖真实 .env / 环境变量；
    # chat() 走 _get_client(profile)（profile 非空时用 _alt_clients 真连网），
    # 所以直接桩 _get_client 拦截所有取客户端路径
    _settings = get_settings()
    monkeypatch.setattr(_settings, "llm_base_url", "https://mock.local/v1")
    monkeypatch.setattr(_settings, "llm_api_key", "test-key")
    _fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(llm_client, "_get_client", lambda profile=None: _fake_client)
    llm_client.chat(
        "system-prompt",
        "user-prompt",
        json_mode=True,
        history=[
            {"role": "user", "content": "第一轮问题"},
            {"role": "assistant", "content": "第一轮回答"},
            {"role": "bogus", "content": "应被过滤"},
        ],
    )
    messages = captured[0]["messages"]
    assert [item["role"] for item in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "第一轮问题"
    assert messages[-1]["content"] == "user-prompt"


def test_llm_chat_without_history_unchanged(monkeypatch):
    captured: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            captured.append(kwargs)
            message = SimpleNamespace(content='{"sql": "SELECT 1"}')
            choice = SimpleNamespace(message=message, finish_reason="stop")
            return SimpleNamespace(choices=[choice], usage=None)

    monkeypatch.setattr(
        llm_client,
        "_client",
        SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
    )
    # 配置完整性检查在 API 调用前：桩一个可用配置，避免依赖真实 .env / 环境变量；
    # chat() 走 _get_client(profile)（profile 非空时用 _alt_clients 真连网），
    # 所以直接桩 _get_client 拦截所有取客户端路径
    _settings = get_settings()
    monkeypatch.setattr(_settings, "llm_base_url", "https://mock.local/v1")
    monkeypatch.setattr(_settings, "llm_api_key", "test-key")
    _fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setattr(llm_client, "_get_client", lambda profile=None: _fake_client)
    llm_client.chat("s", "u")
    assert [item["role"] for item in captured[0]["messages"]] == ["system", "user"]

def test_task_context_seed_is_merged_into_summary():
    from app.core.graph import _prepare_context

    _, history, summary, meta = _prepare_context(
        "继续看上周",
        None,
        "【上一段任务对话的最近上下文】\n- 用户：上周渠道消耗\n- 助手：抖音消耗最高",
    )
    assert history == []
    assert "上一段任务对话" in summary
    assert "抖音消耗最高" in summary
    assert meta["seeded"] is True


# ---------------------------------------------------------------- 跨会话搜索
def test_search_turns_builds_like_query(monkeypatch):
    statements: list = []

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def mappings(self):
            return self

        def all(self):
            return self._rows

    class FakeConn:
        def execute(self, sql, params=None):
            statements.append((str(sql), params))
            return FakeResult(
                [
                    {
                        "session_id": "s1",
                        "title": "周报会话",
                        "seq": 3,
                        "question": "上周各计划消耗",
                        "answer": "消耗最高是抖音-01",
                        "created_at": "2026-12-10 10:00:00",
                    }
                ]
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(context_store, "_ro_engine", lambda: SimpleNamespace(connect=lambda: FakeConn()))
    result = context_store.search_turns("消耗", 20)

    assert result[0]["session_id"] == "s1"
    assert "消耗最高" in result[0]["answer"]
    sql, params = statements[0]
    assert "LIKE :kw" in sql and "chat_turn" in sql
    assert params == {"kw": "%消耗%", "n": 20}


def test_search_turns_empty_keyword_returns_empty():
    assert context_store.search_turns("   ") == []
