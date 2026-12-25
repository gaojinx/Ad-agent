"""Agent 语义通道节点测试：DATA_CHANNEL=semantic 时的取数链。

覆盖：目录检索、模板兜底生成查询规格、dry_run 校验回灌、真实执行产出 rows、
graph 在 semantic 模式下装配出语义通道节点。
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from app.config import get_settings
from app.core import db, semantic_nodes
from app.core.state import AgentState


@pytest.fixture(autouse=True)
def _default_ro_user(monkeypatch):
    monkeypatch.setattr(get_settings(), "mysql_user_ro", "ad_ro")
    monkeypatch.setattr(get_settings(), "mcp_gateway_rate_per_min", 0)  # 测试不限流
    monkeypatch.setattr(get_settings(), "mcp_disabled_tools", [])


@pytest.fixture()
def sqlite_engine(monkeypatch):
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "CREATE TABLE ad_plan (plan_id INTEGER PRIMARY KEY, plan_name TEXT, channel TEXT)"
        ))
        conn.execute(sa.text(
            "CREATE TABLE ad_creative (creative_id INTEGER PRIMARY KEY, title TEXT, video_type TEXT)"
        ))
        conn.execute(sa.text(
            "CREATE TABLE ad_stat (stat_date TEXT, plan_id INTEGER, creative_id INTEGER,"
            " cost REAL, impression INTEGER, click INTEGER, leads INTEGER,"
            " conversion INTEGER, revenue REAL)"
        ))
        conn.execute(sa.text(
            "INSERT INTO ad_plan VALUES (1,'春季放量计划','douyin'),(2,'快手品牌计划','kuaishou')"
        ))
        conn.execute(sa.text("INSERT INTO ad_creative VALUES (10,'口播A','口播')"))
        conn.execute(sa.text(
            "INSERT INTO ad_stat VALUES"
            " ('2026-12-01',1,10,1000.0,50000,1200,20,5,3000.0),"
            " ('2026-12-02',1,10,1200.0,60000,1500,30,8,4200.0)"
        ))
    monkeypatch.setattr(db, "get_read_engine", lambda: engine)
    return engine


def test_retrieve_reports_node_builds_catalog():
    state: AgentState = {"trace": []}  # type: ignore[typeddict-item]
    result = semantic_nodes.retrieve_reports_node(state)
    blocks = result["meta_context"]
    assert len(blocks) == 5
    joined = "\n".join(blocks)
    assert "channel_summary" in joined and "cpl" in joined


class _DisabledLLM:
    available = False

    def chat(self, *args, **kwargs):  # pragma: no cover - 不会被调用
        raise RuntimeError("LLM disabled")


class _SpecLLM:
    available = True
    last_usage: dict = {}

    def chat(self, *args, **kwargs):
        return (
            '{"intent":"in_scope","intent_reason":"计划排名","report":"plan_performance",'
            '"metrics":["cost","cpl"],"dimensions":["plan_id","plan_name"],'
            '"order_by":"cpl desc","limit":5,"reason":"按CPL升序取前5"}'
        )


def test_gen_query_node_template_fallback(monkeypatch):
    """无 LLM 时按关键词模板兜底：渠道问句 → channel_summary + 渠道维度。"""
    monkeypatch.setattr(semantic_nodes, "llm_client", _DisabledLLM())
    state: AgentState = {
        "question": "最近7天各渠道的消耗和线索成本",
        "trace": [],
    }  # type: ignore[typeddict-item]
    result = semantic_nodes.gen_query_node(state)
    assert result["intent"] == "in_scope"
    spec = result["query_spec"]
    assert spec["report"] == "channel_summary"
    assert spec["dimensions"] == ["channel"]
    assert spec["date_start"] and spec["date_end"]


def test_gen_query_node_llm_output(monkeypatch):
    monkeypatch.setattr(semantic_nodes, "llm_client", _SpecLLM())
    state: AgentState = {"question": "最近7天线索成本最低的5个计划", "trace": []}  # type: ignore[typeddict-item]
    result = semantic_nodes.gen_query_node(state)
    assert result["intent"] == "in_scope"
    spec = result["query_spec"]
    assert spec["report"] == "plan_performance"
    assert spec["order_by"] == "cpl desc"
    assert spec["limit"] == 5


def test_query_report_tool_disabled_short_circuits(monkeypatch):
    monkeypatch.setattr(semantic_nodes, "llm_client", _SpecLLM())
    monkeypatch.setattr(get_settings(), "mcp_disabled_tools", ["query_report_tool"])
    state: AgentState = {"question": "最近7天线索成本最低的5个计划", "trace": []}  # type: ignore[typeddict-item]
    result = semantic_nodes.gen_query_node(state)
    assert result["intent"] == "out_of_scope"
    assert result["trace"][-1]["summary"] == "query-report-tool-disabled"
    assert result["trace"][-1]["source"] == "policy"
    assert semantic_nodes._catalog_blocks() == []


def test_validate_and_execute_roundtrip(sqlite_engine):
    spec = {
        "report": "channel_summary",
        "metrics": ["cost", "cpl"],
        "dimensions": ["channel"],
        "filters": [],
        "order_by": "cost desc",
        "limit": 10,
        "date_start": "2026-12-01",
        "date_end": "2026-12-31",
    }
    state: AgentState = {"query_spec": spec, "trace": []}  # type: ignore[typeddict-item]

    validated = semantic_nodes.validate_query_node(state)
    assert validated["sql_valid"] is True
    assert "GROUP BY p.channel" in validated["sql"]

    executed = semantic_nodes.execute_query_node({**state, "sql": validated["sql"]})
    assert executed["exec_error"] is False
    assert executed["columns"] == ["channel", "cost", "cpl"]
    assert executed["rows"][0]["channel"] == "douyin"
    assert round(executed["rows"][0]["cpl"], 2) == 44.0
    # 回填物理表名，check_result 的数据新鲜度提醒依赖它
    assert executed["sql_tables"] == ["ad_stat", "ad_plan"]


def test_validate_feedback_on_semantic_rejection():
    """语义层拒绝（未知指标）→ validate_msg 回灌，retry_count 递增，路由回生成节点。"""
    spec = {
        "report": "channel_summary",
        "metrics": ["not_a_metric"],
        "dimensions": ["channel"],
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
    }
    state: AgentState = {"query_spec": spec, "trace": []}  # type: ignore[typeddict-item]
    result = semantic_nodes.validate_query_node(state)
    assert result["sql_valid"] is False
    assert "语义层拒绝" in result["validate_msg"]
    assert result["retry_count"] == 1


def test_graph_builds_semantic_channel(monkeypatch):
    """DATA_CHANNEL=semantic 时 graph 装配语义通道节点（节点名不变，路由兼容）。"""
    from app.core import graph as graph_module

    monkeypatch.setattr(get_settings(), "data_channel", "semantic")
    compiled = graph_module.build_graph()
    node_names = set(compiled.get_graph().nodes)
    assert {"retrieve_meta", "gen_sql", "validate_sql", "execute_sql"} <= node_names

    monkeypatch.setattr(get_settings(), "data_channel", "nl2sql")
    compiled_nl2sql = graph_module.build_graph()
    assert set(compiled_nl2sql.get_graph().nodes) == node_names
