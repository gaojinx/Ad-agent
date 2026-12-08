"""上下文管理测试：槽位抽取、追问改写、历史构建、持久化降级、LLM history 注入。"""

from types import SimpleNamespace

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
    )

    upserts = [item for item in engine.statements if "chat_session" in item[0]]
    inserts = [item for item in engine.statements if "chat_turn" in item[0]]
    assert len(upserts) == 1 and len(inserts) == 1
    assert inserts[0][1]["seq"] == 1
    assert '"channel": "douyin"' in upserts[0][1]["slots"]

    context = context_store.load("s9")
    assert context is not None and context.turn_count == 1
    assert context.turns[0].question == "最近7天抖音的消耗"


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

    def fake_db_load(session_id, *, engine=None):
        calls.append(session_id)
        return preset

    monkeypatch.setattr(context_store, "_db_load", fake_db_load)
    assert context_store.load("s1") is preset
    assert context_store.load("s1") is preset
    # 第二次命中内存，不再穿透数据库
    assert len(calls) == 1


# ---------------------------------------------------------------- 摘要触发
def test_summary_not_triggered_below_threshold(monkeypatch):
    recording = []

    class RecordingThread:
        def __init__(self, *args, **kwargs):
            recording.append(kwargs.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(context_store.threading, "Thread", RecordingThread)
    monkeypatch.setattr(
        context_store,
        "llm_client",
        SimpleNamespace(available=True),
    )
    context = context_store.SessionContext(session_id="s20", turn_count=5, summarized_seq=0)
    context_store._summarize_maybe(context)
    assert recording == []


def test_summary_triggered_and_skipped_without_llm(monkeypatch):
    recording = []

    class RecordingThread:
        def __init__(self, *args, **kwargs):
            recording.append(kwargs.get("name"))

        def start(self):
            pass

    monkeypatch.setattr(context_store.threading, "Thread", RecordingThread)
    monkeypatch.setattr(
        context_store,
        "llm_client",
        SimpleNamespace(available=False),
    )
    context = context_store.SessionContext(
        session_id="s21", turn_count=20, summarized_seq=0  # 老化 8 轮 ≥ 4
    )
    context_store._summarize_maybe(context)
    assert recording == []  # LLM 不可用时不启动线程

    monkeypatch.setattr(
        context_store,
        "llm_client",
        SimpleNamespace(available=True),
    )
    context_store._summarize_maybe(context)
    assert recording and recording[0].startswith("ctx-summary-")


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
    llm_client.chat("s", "u")
    assert [item["role"] for item in captured[0]["messages"]] == ["system", "user"]
