"""单轮回复超时：超时收口内容、流式看门狗、同步入口超时与节点边界止损。"""

from __future__ import annotations

import time

import pytest

from app.core import graph
from app.core.stream_sessions import StreamRegistry


def _snapshot() -> dict:
    return {
        "trace": [
            {"node": "understand", "elapsed_ms": 120, "summary": "原样", "status": "success"},
            {"node": "gen_sql", "elapsed_ms": 2300, "summary": "生成 SQL", "status": "success"},
            {"node": "validate_sql", "elapsed_ms": 20, "summary": "pass", "status": "success"},
            {"node": "execute_sql", "elapsed_ms": 15, "summary": "12 rows", "status": "success"},
            {"node": "check_result", "elapsed_ms": 30, "summary": "ok", "status": "success"},
        ],
        "sql": "SELECT 1",
        "sql_valid": True,
        "rows": [{"cost": i} for i in range(12)],
        "columns": ["cost"],
        "anomalies": [{"object": "计划A"}],
    }


# ---------------------------------------------------------------- 超时说明
def test_timeout_report_lists_completed_unfinished_eta_and_continue_hint():
    result = graph.timeout_result(
        question="上周各渠道消耗是多少",
        request_id="r1",
        session_id=None,
        started=time.perf_counter(),
        timeout_sec=1800,
        snapshot=_snapshot(),
        current_node="gen_report",
    )
    report = result["report"]
    assert result["timed_out"] is True
    assert result["timeout_sec"] == 1800
    assert result["reply_title"] == "处理超时"
    # 按业务结果描述「已完成」：数据查好了几行、有没有异常，而不是节点名
    assert "**已完成**" in report
    assert "投放数据已经查好：共 12 行" in report
    assert "已检查出 1 条指标异常（计划A）" in report
    # 不向用户直出内部执行步骤
    assert "生成查询 SQL" not in report
    assert "校验" not in report
    assert "召回" not in report
    # 未完成、预计耗时、下一轮怎么做
    assert "**未完成**" in report
    assert "分析结论还没生成" in report
    assert "**预计还需**：约 1-2 分钟" in report
    assert "**下一轮**：回复「继续」" in report
    assert "补上分析结论" in report
    assert result["follow_up"] == ""
    assert result["suggestions"][0]["question"] == "继续"
    # trace 末尾带一条超时记录，便于前端时间线展示
    assert result["trace"][-1]["node"] == "timeout"


def test_timeout_report_without_current_node_infers_remaining_pipeline():
    result = graph.timeout_result(
        question="q",
        request_id="r2",
        session_id=None,
        started=time.perf_counter(),
        timeout_sec=1800,
        snapshot=_snapshot(),
        current_node="",
    )
    report = result["report"]
    assert "投放数据已经查好：共 12 行" in report
    assert "**未完成**" in report
    assert "分析结论还没生成" in report
    assert "**预计还需**：约 1-2 分钟" in report


def test_timeout_report_when_query_halfway_lists_ready_and_missing_data():
    """查询提交后结果还没返回：说明数据还没好、下一轮接着把查询跑完。"""
    snapshot = {
        "trace": [
            {"node": "understand", "elapsed_ms": 50, "summary": "原样", "status": "success"},
            {"node": "gen_sql", "elapsed_ms": 900, "summary": "sql", "status": "success"},
            {"node": "validate_sql", "elapsed_ms": 20, "summary": "pass", "status": "success"},
        ],
        "sql": "SELECT channel, SUM(cost) FROM ad_stat ...",
        "sql_valid": True,
        "rows": [],
        "columns": [],
        "date_start": "2026-12-09",
        "date_end": "2026-12-15",
    }
    result = graph.timeout_result(
        question="最近 7 天各渠道消耗",
        request_id="r2b",
        session_id=None,
        started=time.perf_counter(),
        timeout_sec=1800,
        snapshot=snapshot,
        current_node="execute_sql",
    )
    report = result["report"]
    assert "**已完成**\n\n- 暂时还没有可用的数据或结论" in report
    assert "2026-12-09 至 2026-12-15 的数据还没查到：查询已提交，结果还没返回" in report
    assert "分析结论还没生成" in report
    assert "**下一轮**：回复「继续」，我会接着把查询跑完" in report


def test_timeout_report_when_query_done_with_zero_rows():
    snapshot = {
        "trace": [
            {"node": "gen_sql", "elapsed_ms": 900, "summary": "sql", "status": "success"},
            {"node": "validate_sql", "elapsed_ms": 20, "summary": "pass", "status": "success"},
            {"node": "execute_sql", "elapsed_ms": 15, "summary": "0 rows", "status": "success"},
        ],
        "sql": "SELECT 1",
        "sql_valid": True,
        "rows": [],
        "columns": [],
        "anomalies": [],
    }
    result = graph.timeout_result(
        question="q",
        request_id="r2c",
        session_id=None,
        started=time.perf_counter(),
        timeout_sec=1800,
        snapshot=snapshot,
        current_node="check_result",
    )
    report = result["report"]
    assert "数据查询已经跑完，没有查到符合条件的记录" in report
    assert "指标异常还没检查完" in report
    assert "补上异常检查和分析结论" in report


def test_timeout_report_when_nothing_completed_yet():
    result = graph.timeout_result(
        question="q",
        request_id="r3",
        session_id=None,
        started=time.perf_counter(),
        timeout_sec=1800,
        snapshot={},
        current_node="understand",
    )
    report = result["report"]
    assert "暂时还没有可用的数据或结论" in report
    assert "数据还没开始查" in report
    assert "分析结论还没生成" in report
    assert "约 2-5 分钟" in report
    assert "**下一轮**：回复「继续」" in report


def test_public_response_exposes_timeout_fields():
    result = graph.timeout_result(
        question="q",
        request_id="r4",
        session_id=None,
        started=time.perf_counter(),
        timeout_sec=1800,
        snapshot=_snapshot(),
        current_node="gen_report",
    )
    payload = graph.public_response(result)
    assert payload["timed_out"] is True
    assert payload["timeout_sec"] == 1800
    assert payload["intent_title"] == "处理超时"


# ---------------------------------------------------------------- 节点边界止损
def test_deadline_guard_raises_after_deadline():
    calls: list[str] = []

    def node(state):
        calls.append("run")
        return {}

    guard = graph._deadline_guard(node)
    assert guard({"deadline": time.time() + 60}) == {}
    with pytest.raises(TimeoutError):
        guard({"deadline": time.time() - 1})
    assert calls == ["run"]


# ---------------------------------------------------------------- 流式看门狗
def test_stream_session_expires_at_deadline_and_drops_late_events():
    registry = StreamRegistry()

    def producer(session):
        yield {"type": "content", "text": "半截正文"}
        time.sleep(0.5)
        yield {"type": "content", "text": "迟到正文"}
        yield {"type": "done", "response": {"report": "完整回答"}}

    session = registry.get_or_start(
        "s-timeout",
        "fp",
        producer,
        timeout_sec=0.15,
        on_timeout=lambda _s: {"type": "done", "response": {"report": "超时说明", "timed_out": True}},
    )
    deadline_at = time.time() + 3
    while not session.done and time.time() < deadline_at:
        time.sleep(0.02)
    assert session.done is True
    assert session.timed_out is True
    # 立即能拿到收尾事件，不等 producer 跑完
    batch, done = session.wait_after(0, timeout=0.01)
    assert done is True
    types = [event.get("type") for _seq, event in batch]
    assert types[-1] == "done"
    assert batch[-1][1]["response"]["timed_out"] is True
    # producer 之后产出的事件都被丢弃
    time.sleep(0.6)
    texts = [e.get("text") for e in session.events if e.get("type") == "content"]
    assert texts == ["半截正文"]


def test_producer_finishing_after_deadline_still_gets_timeout_closing_event():
    """节点边界先于看门狗退出时，由 producer 收尾线程补齐超时收口，且回调只跑一次。"""
    from app.core.stream_sessions import StreamSession

    calls: list[int] = []

    def on_timeout(_session):
        calls.append(1)
        return {"type": "done", "response": {"timed_out": True}}

    session = StreamSession(
        id="s-late",
        fingerprint="fp",
        deadline=time.time() - 1,
        timeout_handler=on_timeout,
    )

    def producer(_session):
        yield {"type": "content", "text": "半截"}

    StreamRegistry._run(session, producer)
    StreamRegistry._expire(session, on_timeout)  # 看门狗后到：不重复执行
    assert session.done is True
    assert session.timed_out is True
    assert session.events[-1]["type"] == "done"
    assert calls == [1]


def test_stream_session_without_timeout_runs_normally():
    registry = StreamRegistry()

    def producer(_session):
        yield {"type": "content", "text": "正文"}
        yield {"type": "done", "response": {"report": "正文"}}

    session = registry.get_or_start("s-ok", "fp", producer)
    batch, done = session.wait_after(0, timeout=2.0)
    assert done is True
    assert batch[-1][1]["type"] == "done"
    assert session.timed_out is False


# ---------------------------------------------------------------- 同步入口超时
def test_run_agent_returns_timeout_result_when_graph_exceeds_limit(monkeypatch):
    class SlowGraph:
        def stream(self, initial, stream_mode=None):
            # 模拟卡在某一步：先产出一个已完成节点快照，再长时间阻塞
            yield {
                **initial,
                "trace": [
                    {"node": "understand", "elapsed_ms": 50, "summary": "原样", "status": "success"},
                    {"node": "gen_sql", "elapsed_ms": 2000, "summary": "sql", "status": "success"},
                ],
            }
            time.sleep(0.6)

    monkeypatch.setattr(graph, "get_graph", lambda: SlowGraph())
    result = graph.run_agent("上周各渠道消耗", request_id="r-timeout", timeout_sec=0.15)
    assert result["timed_out"] is True
    assert "**已完成**" in result["report"]
    assert "**未完成**" in result["report"]
    assert "**预计还需**" in result["report"]
    assert "数据还没开始查" in result["report"]
    assert "分析结论还没生成" in result["report"]
    assert "**下一轮**：回复「继续」" in result["report"]


# ---------------------------------------------------------------- 流式接口超时
def test_chat_stream_returns_timeout_done_event_with_partial_progress(monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.main import app

    settings = get_settings()
    monkeypatch.setattr(settings, "reply_timeout_sec", 1)

    def fake_stream_agent(question, **kwargs):
        progress = kwargs.get("progress")
        yield {"type": "node_start", "node": "understand", "status": "running", "duration_ms": 0, "summary": ""}
        if progress is not None:
            progress["snapshot"] = {
                "trace": [
                    {"node": "understand", "elapsed_ms": 40, "summary": "原样", "status": "success"},
                    {"node": "retrieve_meta", "elapsed_ms": 300, "summary": "召回", "status": "success"},
                ],
                "sql": "",
                "rows": [],
                "columns": [],
                "anomalies": [],
            }
            progress["current_node"] = "gen_sql"
        yield {"type": "node", "node": "understand", "status": "success", "duration_ms": 40, "summary": "原样"}
        time.sleep(1.6)  # 卡在生成 SQL，超过 1 秒上限
        yield {"type": "done", "response": {"report": "不应该到达的完整回答"}}

    monkeypatch.setattr("app.main.stream_agent", fake_stream_agent)
    with TestClient(app) as client:
        with client.stream(
            "POST", "/chat/stream", json={"question": "上周各渠道消耗是多少"}
        ) as response:
            assert response.status_code == 200
            body = "".join(response.iter_text())

    assert '"timed_out": true' in body
    assert "**已完成**" in body
    assert "**未完成**" in body
    assert "**预计还需**" in body
    assert "继续" in body
    assert "不应该到达的完整回答" not in body
