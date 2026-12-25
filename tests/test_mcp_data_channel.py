"""数据 MCP 工具与 Agent 数据 MCP 通道测试。"""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from app.config import get_settings
from app.core import coverage, db, mcp_data_nodes
from app.core.state import AgentState
from app.gateway.facade import call_tool
from app.mcp import data_tools


@pytest.fixture()
def sqlite_engine(monkeypatch):
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "CREATE TABLE ad_plan (plan_id INTEGER PRIMARY KEY, plan_name TEXT, channel TEXT,"
            " budget REAL, status TEXT, start_date TEXT, end_date TEXT, created_at TEXT)"
        ))
        conn.execute(sa.text(
            "CREATE TABLE ad_creative (creative_id INTEGER PRIMARY KEY, plan_id INTEGER,"
            " title TEXT, video_type TEXT, duration_sec INTEGER, created_at TEXT)"
        ))
        conn.execute(sa.text(
            "CREATE TABLE ad_stat (stat_date TEXT, plan_id INTEGER, creative_id INTEGER,"
            " cost REAL, impression INTEGER, click INTEGER, leads INTEGER,"
            " conversion INTEGER, revenue REAL, source_table TEXT)"
        ))
        conn.execute(sa.text(
            "CREATE TABLE imported_table (table_name TEXT, display_name TEXT, description TEXT,"
            " source_file TEXT, row_count INTEGER, platform TEXT, last_import_at TEXT,"
            " columns_json TEXT, created_at TEXT)"
        ))
        conn.execute(sa.text(
            "CREATE TABLE imp_demo (stat_date TEXT, plan_name TEXT, channel TEXT, cost REAL, leads INTEGER)"
        ))
        conn.execute(sa.text(
            "INSERT INTO ad_plan VALUES"
            " (1,'春季放量计划','douyin',1000,'running','2026-11-01',NULL,'2026-10-01'),"
            " (2,'快手品牌计划','kuaishou',800,'paused','2026-11-01',NULL,'2026-10-01')"
        ))
        conn.execute(sa.text(
            "INSERT INTO ad_creative VALUES (10,1,'口播A','口播',30,'2026-10-01'),(11,2,'剧情B','剧情',45,'2026-10-01')"
        ))
        conn.execute(sa.text(
            "INSERT INTO ad_stat VALUES"
            " ('2026-12-01',1,10,1000.0,50000,1200,20,5,3000.0,''),"
            " ('2026-12-02',1,10,1200.0,60000,1500,30,8,4200.0,''),"
            " ('2026-12-01',2,11,500.0,20000,600,10,2,900.0,'')"
        ))
        columns_json = json.dumps(
            [
                {"name": "stat_date", "type": "DATE", "original": "日期"},
                {"name": "plan_name", "type": "VARCHAR(64)", "original": "计划名称"},
                {"name": "channel", "type": "VARCHAR(32)", "original": "渠道"},
                {"name": "cost", "type": "DECIMAL", "original": "消耗"},
                {"name": "leads", "type": "INT", "original": "线索"},
            ],
            ensure_ascii=False,
        )
        conn.execute(
            sa.text(
                "INSERT INTO imported_table VALUES"
                " ('imp_demo','演示导入','演示导入表','demo.csv',3,'','',:cols,'2026-12-01 00:00:00')"
            ),
            {"cols": columns_json},
        )
        conn.execute(sa.text(
            "INSERT INTO imp_demo VALUES"
            " ('2026-12-01','计划A','douyin',100.0,2),"
            " ('2026-12-02','计划A','douyin',200.0,3),"
            " ('2026-12-01','计划B','kuaishou',50.0,1)"
        ))
    monkeypatch.setattr(db, "get_read_engine", lambda: engine)
    monkeypatch.setattr(db, "assert_readonly_user", lambda: "ad_ro")
    coverage.reset_cache()
    yield engine
    coverage.reset_cache()


def test_default_config_channel_is_mcp(monkeypatch):
    monkeypatch.delenv("DATA_CHANNEL", raising=False)
    get_settings.cache_clear()
    assert get_settings().data_channel == "mcp"
    get_settings.cache_clear()


def test_graph_builds_mcp_channel(monkeypatch):
    from app.core import graph as graph_module

    monkeypatch.setattr(get_settings(), "data_channel", "mcp")
    compiled = graph_module.build_graph()
    node_names = set(compiled.get_graph().nodes)
    assert {"retrieve_meta", "gen_sql", "validate_sql", "execute_sql"} <= node_names


def test_all_mcp_tool_names_end_with_tool():
    from app.gateway.policy import ALL_TOOLS, ROLE_TOOLS

    assert len(ALL_TOOLS) == 11
    assert all(name.endswith("_tool") for name in ALL_TOOLS)
    assert all(name.endswith("_tool") for names in ROLE_TOOLS.values() for name in names)


def test_data_tools_catalog_and_schema(sqlite_engine):
    sources = data_tools.call_data_tool("list_data_sources_tool", {}, role="agent")
    types = {item["data_type"] for item in sources["data_types"]}
    assert {"ad_stat", "ad_plan", "ad_creative", "imported"} <= types
    imported = next(item for item in sources["data_types"] if item["data_type"] == "imported")
    assert imported["tables"][0]["table_name"] == "imp_demo"

    schema = call_tool("get_data_schema_tool", {"data_type": "imported", "table_name": "imp_demo"}, role="agent")
    assert schema["table_name"] == "imp_demo"
    assert any(col["name"] == "cost" for col in schema["columns"])

    metrics = call_tool("get_metric_definitions_tool", {"metrics": ["cpl"]}, role="agent")
    assert metrics["metrics"][0]["name"] == "cpl" and metrics["metrics"][0]["formula"]


def test_query_ad_stat_metrics_and_dimensions(sqlite_engine):
    result = call_tool(
        "query_ad_stat_tool",
        {
            "metrics": ["cost", "leads", "cpl"],
            "dimensions": ["channel"],
            "date_start": "2026-12-01",
            "date_end": "2026-12-02",
            "order_by": "cost desc",
            "limit": 10,
        },
        role="agent",
    )
    assert result["columns"] == ["channel", "cost", "leads", "cpl"]
    assert result["rows"][0]["channel"] == "douyin"
    assert result["rows"][0]["cost"] == 2200.0
    assert result["tables"] == ["ad_plan", "ad_stat"]

    dry = data_tools.call_data_tool(
        "query_ad_stat_tool",
        {"metrics": ["cost"], "dimensions": ["channel"], "dry_run": True},
        role="agent",
    )
    assert "GROUP BY p.channel" in dry["sql"] and dry["rows"] == []


def test_query_ad_plan_and_creative(sqlite_engine):
    plans = call_tool(
        "query_ad_plan_tool",
        {"fields": ["plan_id", "plan_name", "channel"], "filters": [{"field": "status", "op": "eq", "value": "running"}]},
        role="agent",
    )
    assert plans["rows"] == [{"plan_id": 1, "plan_name": "春季放量计划", "channel": "douyin"}]

    creatives = call_tool(
        "query_ad_creative_tool",
        {"fields": ["creative_id", "title", "plan_name", "channel"], "order_by": "creative_id asc"},
        role="agent",
    )
    assert creatives["rows"][1] == {
        "creative_id": 11,
        "title": "剧情B",
        "plan_name": "快手品牌计划",
        "channel": "kuaishou",
    }


def test_query_imported_data_rows_and_aggregation(sqlite_engine):
    raw = call_tool(
        "query_imported_data_tool",
        {"table_name": "imp_demo", "columns": ["plan_name", "cost"], "limit": 10},
        role="agent",
    )
    assert raw["columns"] == ["plan_name", "cost"] and len(raw["rows"]) == 3

    agg = call_tool(
        "query_imported_data_tool",
        {
            "table_name": "imp_demo",
            "group_by": ["plan_name"],
            "aggregations": [{"column": "cost", "op": "sum", "alias": "total_cost"}],
            "order_by": "total_cost desc",
            "limit": 10,
        },
        role="agent",
    )
    assert agg["rows"][0]["plan_name"] == "计划A"
    assert agg["rows"][0]["total_cost"] == 300.0


def test_query_imported_data_rejects_unknown_table(sqlite_engine):
    with pytest.raises(data_tools.DataToolError, match="不存在|未登记"):
        data_tools.call_data_tool("query_imported_data_tool", {"table_name": "imp_missing"}, role="agent")


class _ToolLLM:
    available = True
    last_usage: dict = {}

    def __init__(self, payload: dict):
        self.payload = json.dumps(payload, ensure_ascii=False)

    def chat(self, *args, **kwargs):
        return self.payload


def _state(question: str) -> AgentState:
    return {"question": question, "trace": []}  # type: ignore[typeddict-item]


def test_mcp_data_nodes_llm_roundtrip(sqlite_engine, monkeypatch):
    monkeypatch.setattr(
        mcp_data_nodes,
        "llm_client",
        _ToolLLM(
            {
                "intent": "in_scope",
                "intent_reason": "计划消耗",
                "tool": "query_ad_stat_tool",
                "args": {
                    "metrics": ["cost", "cpl"],
                    "dimensions": ["plan_id", "plan_name"],
                    "order_by": "cost desc",
                    "limit": 5,
                },
                "reason": "按计划汇总",
            }
        ),
    )
    state = _state("各计划消耗和线索成本")
    meta = mcp_data_nodes.retrieve_data_sources_node(state)
    generated = mcp_data_nodes.gen_query_node({**state, **meta})
    assert generated["intent"] == "in_scope"
    assert generated["query_spec"]["tool"] == "query_ad_stat_tool"

    validated = mcp_data_nodes.validate_query_node({**state, **generated})
    assert validated["sql_valid"] is True
    assert "ORDER BY" in validated["sql"]

    executed = mcp_data_nodes.execute_query_node({**state, **generated, **validated})
    assert executed["exec_error"] is False
    assert executed["columns"] == ["plan_id", "plan_name", "cost", "cpl"]
    assert executed["rows"][0]["plan_name"] == "春季放量计划"
    assert "ad_stat" in executed["sql_tables"]


def test_mcp_data_nodes_fallback_tool_selection(sqlite_engine, monkeypatch):
    class _Disabled:
        available = False

    monkeypatch.setattr(mcp_data_nodes, "llm_client", _Disabled())
    state = _state("有哪些计划")
    meta = mcp_data_nodes.retrieve_data_sources_node(state)
    generated = mcp_data_nodes.gen_query_node({**state, **meta})
    assert generated["query_spec"]["tool"] == "query_ad_plan_tool"

    imported_state = _state("看看演示导入里最近的消耗")
    imported = mcp_data_nodes.gen_query_node({**imported_state, **meta})
    assert imported["query_spec"]["tool"] == "query_imported_data_tool"
    assert imported["query_spec"]["args"]["table_name"] == "imp_demo"


def test_disabled_query_tool_skipped_in_context_and_fallback(sqlite_engine, monkeypatch):
    class _Disabled:
        available = False

    monkeypatch.setattr(mcp_data_nodes, "llm_client", _Disabled())
    monkeypatch.setattr(get_settings(), "mcp_disabled_tools", ["query_ad_plan_tool"])
    state = _state("有哪些计划")
    meta = mcp_data_nodes.retrieve_data_sources_node(state)
    assert not any("query_ad_plan_tool" in block for block in meta["meta_context"])
    generated = mcp_data_nodes.gen_query_node({**state, **meta})
    assert generated["intent"] == "out_of_scope"

    monkeypatch.setattr(
        get_settings(),
        "mcp_disabled_tools",
        [
            "query_ad_stat_tool",
            "query_ad_plan_tool",
            "query_ad_creative_tool",
            "query_imported_data_tool",
        ],
    )
    generated = mcp_data_nodes.gen_query_node({**_state("最近7天各渠道消耗"), **meta})
    assert generated["intent"] == "out_of_scope"
    assert "没有启用的数据查询工具" in generated["intent_reason"]


def test_imported_brand_subject_overrides_tool_and_aligns_range(sqlite_engine, monkeypatch):
    """问题里的品牌/客户名命中导入表时，必须查该导入表并按其实有日期对齐（追踪码 f14cc5f0）。"""
    with sqlite_engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE imp_brand (stat_date TEXT, account_name TEXT, customer_name TEXT,"
                " plan_name TEXT, cost REAL, impression INTEGER, click INTEGER, revenue REAL)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO imp_brand VALUES"
                " ('2026-11-30','黑白调-A','上海黑白调科技有限公司','黑白调计划',100.0,1000,100,10.0),"
                " ('2026-12-01','黑白调-B','上海黑白调科技有限公司','黑白调计划2',200.0,2000,200,20.0)"
            )
        )
        cols = json.dumps(
            [
                {"name": "stat_date", "type": "DATE", "original": "日期"},
                {"name": "account_name", "type": "VARCHAR(64)", "original": "账号名称"},
                {"name": "customer_name", "type": "VARCHAR(64)", "original": "客户名称"},
                {"name": "plan_name", "type": "VARCHAR(64)", "original": "计划名称"},
                {"name": "cost", "type": "DOUBLE", "original": "消耗"},
                {"name": "impression", "type": "BIGINT", "original": "展示量"},
                {"name": "click", "type": "BIGINT", "original": "点击量"},
                {"name": "revenue", "type": "DOUBLE", "original": "成交金额"},
            ],
            ensure_ascii=False,
        )
        conn.execute(
            sa.text(
                "INSERT INTO imported_table VALUES"
                " ('imp_brand','品牌投放数据','品牌投放','brand.csv',2,'','',:cols,'2026-12-02 00:00:00')"
            ),
            {"cols": cols},
        )

    # 模型即使仍误选 ad_stat + 计划名过滤，也要被强制纠偏到命中的导入表
    monkeypatch.setattr(
        mcp_data_nodes,
        "llm_client",
        _ToolLLM(
            {
                "intent": "in_scope",
                "intent_reason": "按天看日报",
                "tool": "query_ad_stat_tool",
                "args": {
                    "metrics": ["cost"],
                    "dimensions": ["stat_date"],
                    "filters": [{"dimension": "plan_name", "op": "like", "value": "黑白调"}],
                },
                "reason": "按天汇总",
            }
        ),
    )
    state = _state("给我黑白调最近7天的日报")
    meta = mcp_data_nodes.retrieve_data_sources_node(state)
    assert any("问题命中导入表" in block and "imp_brand" in block for block in meta["meta_context"])
    generated = mcp_data_nodes.gen_query_node({**state, **meta})
    spec = generated["query_spec"]
    assert spec["tool"] == "query_imported_data_tool"
    assert spec["args"]["table_name"] == "imp_brand"
    assert spec["args"]["group_by"] == ["stat_date"]
    assert spec["args"]["date_start"] == "2026-11-30"
    assert spec["args"]["date_end"] == "2026-12-01"
    assert "2026-12-01" in generated["range_note"]

    validated = mcp_data_nodes.validate_query_node({**state, **meta, **generated})
    executed = mcp_data_nodes.execute_query_node(
        {**state, **meta, **generated, **validated}
    )
    assert executed["exec_error"] is False
    assert [row["stat_date"] for row in executed["rows"]] == ["2026-11-30", "2026-12-01"]
    assert {row["cost"] for row in executed["rows"]} == {100.0, 200.0}

    # 无 LLM 模板降级同样命中导入表
    class _Disabled:
        available = False

    monkeypatch.setattr(mcp_data_nodes, "llm_client", _Disabled())
    fallback = mcp_data_nodes.gen_query_node({**state, **meta})
    assert fallback["query_spec"]["tool"] == "query_imported_data_tool"
    assert fallback["query_spec"]["args"]["table_name"] == "imp_brand"
