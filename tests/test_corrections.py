from __future__ import annotations

import pytest

from app.core import corrections


@pytest.fixture(autouse=True)
def isolated_corrections(monkeypatch):
    monkeypatch.setattr(corrections, "_ensure_table", lambda: False)
    corrections.clear()
    yield
    corrections.clear()


@pytest.mark.parametrize(
    ("message", "node", "expected"),
    [
        ("刚才回答错了，应该看7天", "gen_sql", "看7天"),
        ("以后不要用 ad_stat 表", "gen_sql", "不要用 ad_stat 表"),
        ("不是看3天，而是看7天", "gen_sql", "看7天"),
        ("以后回答简短点，不要写长段落", "gen_report", "回答简短点"),
        ("记住了，日期口径以stat_date为准", "gen_sql", "stat_date"),
        ("你刚才把3天说成7天了，错了", "gen_sql", "3天"),
        ("以后回答不要用表格", "gen_report", "不要用表格"),
    ],
)
def test_extract_rule_recognizes_correction_patterns(message, node, expected):
    rule = corrections.extract_rule(message)
    assert rule is not None
    assert rule["target_node"] == node
    assert expected in rule["correct_behavior"] or expected in rule["wrong_behavior"]


@pytest.mark.parametrize(
    "message",
    [
        "这个指标应该怎么算？",
        "应该看什么？",
        "不要看抖音，看快手",
        "以后的数据导出去重",
        "昨天各渠道消耗是多少",
        "记住我的手机号 13800138000",
        "这个指标应该看哪张表",
        "这个数据应该按最近7天统计",
        "消耗应该用 ad_stat 还是 imp_bilibili 来查",
        "消耗数据应该按天还是按周统计",
        "这个接口应该用 GET 还是 POST",
        "应该先筛选渠道再算消耗",
        "下次应该用哪张表？",
        "这个字段应该改成什么",
    ],
)
def test_extract_rule_ignores_queries_and_sensitive_text(message):
    assert corrections.extract_rule(message) is None


def test_rules_are_isolated_by_user_and_merge_duplicates():
    first = corrections.create_rule(
        "alice",
        trigger="回答格式",
        wrong_behavior="写长段落",
        correct_behavior="回答简短点",
        target_node="gen_report",
    )
    assert first is not None
    assert corrections.list_rules("alice")
    assert corrections.list_rules("bob") == []
    assert corrections.load_for_turn("bob") == []

    second = corrections.create_rule(
        "alice",
        trigger="回答格式",
        wrong_behavior="写长段落",
        correct_behavior="回答简短点",
        target_node="gen_report",
    )
    assert second is not None
    assert second["id"] == first["id"]
    assert len(corrections.list_rules("alice")) == 1


def test_update_disable_delete_and_revive_ownership():
    rule = corrections.create_rule(
        "alice",
        trigger="取数表",
        wrong_behavior="误用广告主表",
        correct_behavior="使用导入表",
        target_node="gen_sql",
    )
    assert rule is not None
    rid = rule["id"]

    assert corrections.update_rule("bob", rid, {"enabled": False}) is None
    updated = corrections.update_rule("alice", rid, {"enabled": False, "priority": 80})
    assert updated is not None and updated["enabled"] is False and updated["priority"] == 80
    assert corrections.list_rules("alice", include_disabled=False) == []
    assert len(corrections.list_rules("alice", include_disabled=True)) == 1

    assert corrections.delete_rule("bob", rid) is False
    assert corrections.delete_rule("alice", rid) is True
    assert corrections.list_rules("alice") == []

    revived = corrections.create_rule(
        "alice",
        trigger="取数表",
        wrong_behavior="误用广告主表",
        correct_behavior="使用导入表",
        target_node="gen_sql",
    )
    assert revived is not None
    assert revived["id"] == rid
    assert revived["enabled"] is True


def test_global_rule_visible_but_only_editable_with_global_permission():
    global_rule = corrections.create_rule(
        "",
        trigger="全局回答口径",
        wrong_behavior="省略单位",
        correct_behavior="数字必须带单位",
        target_node="all",
        scope="global",
    )
    assert global_rule is not None
    assert any(item["id"] == global_rule["id"] for item in corrections.list_rules("alice"))
    assert corrections.update_rule("alice", global_rule["id"], {"enabled": False}) is None
    changed = corrections.update_rule(
        "alice", global_rule["id"], {"enabled": False}, allow_global=True
    )
    assert changed is not None and changed["enabled"] is False


def test_prompt_block_filters_by_node_and_records_hits():
    sql_rule = corrections.create_rule(
        "alice",
        trigger="取数默认表",
        wrong_behavior="误用 ad_stat",
        correct_behavior="必须使用导入表 imp_x",
        target_node="gen_sql",
        priority=90,
    )
    report_rule = corrections.create_rule(
        "alice",
        trigger="回答风格",
        wrong_behavior="写长段落",
        correct_behavior="回答控制在三句话内",
        target_node="gen_report",
        priority=80,
    )
    assert sql_rule and report_rule
    rules = corrections.load_for_turn("alice")

    sql_block = corrections.prompt_block(rules, "gen_sql", "昨天消耗", request_id="req-1")
    assert "导入表 imp_x" in sql_block
    assert "三句话" not in sql_block

    report_block = corrections.prompt_block(rules, "gen_report", "昨天消耗", request_id="req-1")
    assert "三句话" in report_block
    assert "导入表 imp_x" not in report_block
    assert corrections.prompt_block(rules, "config_answer", "配置 API") == ""

    hit_ids = corrections._consume_hits("req-1")
    assert set(hit_ids) == {sql_rule["id"], report_rule["id"]}
    applied = corrections.consume_applied("req-1")
    assert {item["id"] for item in applied} == {sql_rule["id"], report_rule["id"]}
    assert any(item["correct_behavior"] == "必须使用导入表 imp_x" for item in applied)
    assert corrections.consume_applied("req-1") == []
    corrections._flush_hits_now(hit_ids)
    refreshed = {item["id"]: item for item in corrections.list_rules("alice")}
    assert refreshed[sql_rule["id"]]["hit_count"] == 1
    assert refreshed[report_rule["id"]]["hit_count"] == 1
    assert refreshed[sql_rule["id"]]["last_used_at"] is not None


def test_manual_rules_outrank_equivalent_auto_rules_and_priority_controls_order():
    now = corrections._now().isoformat()
    base = {
        "trigger": "回答格式",
        "wrong_behavior": "旧格式",
        "correct_behavior": "自动正确做法",
        "target_node": "all",
        "enabled": True,
        "priority": 50,
        "source": "auto",
        "updated_at": now,
        "hit_count": 0,
    }
    auto = {**base, "id": "corr_auto"}
    manual = {**base, "id": "corr_manual", "source": "manual", "correct_behavior": "手动正确做法"}
    assert corrections._rule_score(manual, "回答格式") > corrections._rule_score(auto, "回答格式")

    low = {**manual, "id": "corr_low", "priority": 10}
    high = {**manual, "id": "corr_high", "priority": 90}
    assert corrections._rule_score(high, "回答格式") > corrections._rule_score(low, "回答格式")

    block = corrections.prompt_block([auto, manual], "general_answer", "回答格式", top_k=1)
    assert "手动正确做法" in block


def test_priority_zero_is_lowest_and_missing_defaults_to_fifty():
    assert corrections._priority_int(None) == 50
    assert corrections._priority_int("") == 50
    assert corrections._priority_int(0) == 0
    base = {
        "trigger": "回答格式",
        "wrong_behavior": "旧格式",
        "correct_behavior": "正确做法",
        "target_node": "all",
        "enabled": True,
        "source": "auto",
        "updated_at": corrections._now().isoformat(),
        "hit_count": 0,
    }
    zero = {**base, "id": "corr_zero", "priority": 0}
    one = {**base, "id": "corr_one", "priority": 1}
    fifty = {**base, "id": "corr_fifty", "priority": 50}
    missing = {key: value for key, value in fifty.items() if key != "priority"}
    assert corrections._rule_score(zero, "回答格式") < corrections._rule_score(one, "回答格式")
    assert corrections._rule_score(one, "回答格式") < corrections._rule_score(fifty, "回答格式")
    assert corrections._rule_score(missing, "回答格式") == corrections._rule_score(fifty, "回答格式")

    block = corrections.prompt_block([fifty, zero], "general_answer", "回答格式", top_k=1)
    assert "正确做法" in block
    zero_rule = {**zero, "id": "corr_zero_manual", "source": "manual", "priority": 0}
    one_manual = {**zero_rule, "id": "corr_one_manual", "priority": 1}
    assert corrections._rule_score(zero_rule, "回答格式") < corrections._rule_score(
        one_manual, "回答格式"
    )
    assert "自动正确做法" not in block


def test_prompt_block_respects_char_budget():
    corrections.create_rule(
        "alice",
        trigger="很长的场景" * 20,
        wrong_behavior="错误做法" * 30,
        correct_behavior="正确做法" * 50,
        target_node="all",
    )
    block = corrections.prompt_block(
        corrections.load_for_turn("alice"), "gen_sql", max_chars=220
    )
    assert len(block) <= 220


def test_graph_loads_rules_and_config_answer_injects_rule(monkeypatch):
    from app.core import graph, nodes

    corrections.create_rule(
        "alice",
        trigger="配置指引",
        wrong_behavior="给出错误端口",
        correct_behavior="配置说明必须写明后端端口 8000",
        target_node="config_answer",
    )
    loaded = graph._load_correction_rules("alice")
    state = graph._initial_state("怎么配置 API", "req-1", None, user_id="alice", correction_rules=loaded)
    assert state["correction_rules"]
    assert loaded[0]["correct_behavior"] in str(state["correction_rules"])

    captured: dict[str, str] = {}

    def fake_chat(*, system: str, user: str, **_kwargs):
        captured["system"] = system
        captured["user"] = user
        return "配置说明：后端端口 8000。"

    monkeypatch.setattr(type(nodes.llm_client), "available", property(lambda _self: True))
    monkeypatch.setattr(nodes.llm_client, "chat", fake_chat)
    monkeypatch.setattr(nodes.project_guide, "is_model_api_guide_question", lambda _q: False)
    monkeypatch.setattr(nodes.project_guide, "config_facts", lambda: "FACTS")

    result = nodes.config_answer_node(
        {
            "question": "怎么配置 API",
            "original_question": "怎么配置 API",
            "request_id": "req-1",
            "correction_rules": loaded,
            "history": [],
        }
    )
    assert result["report"] == "配置说明：后端端口 8000。"
    assert "配置说明必须写明后端端口 8000" in captured["user"]


def test_understand_node_injects_its_correction_rules(monkeypatch):
    from app.core import nodes

    corrections.create_rule(
        "alice",
        trigger="平台识别",
        wrong_behavior="把本系统识别成巨量引擎",
        correct_behavior="「这个系统」指当前 Agent 系统本身",
        target_node="understand",
    )
    loaded = corrections.load_for_turn("alice")
    captured: dict[str, str] = {}

    def fake_chat(system: str, user: str, **_kwargs):
        captured["system"] = system
        captured["user"] = user
        return '{"normalized_question":"这个系统怎么配置","needs_clarification":false,"reason":"test"}'

    monkeypatch.setattr(type(nodes.llm_client), "available", property(lambda _self: True))
    monkeypatch.setattr(nodes.llm_client, "chat", fake_chat)
    monkeypatch.setattr(nodes, "_should_understand", lambda _state, _q: (True, "test"))

    result = nodes.understand_node(
        {
            "question": "这个系统怎么配置",
            "original_question": "这个系统怎么配置",
            "request_id": "req-understand",
            "correction_rules": loaded,
            "history": [],
        }
    )
    assert result["normalized_question"] == "这个系统怎么配置"
    assert "「这个系统」指当前 Agent 系统本身" in captured["user"]


def test_remember_turn_auto_creates_rule_and_flush_updates_usage():
    rule = corrections.remember_turn(
        "alice",
        "刚才回答错了，应该看7天",
        "抱歉，之前按 3 天统计了。",
        session_id="sess-1",
        request_id="req-2",
    )
    assert rule is not None
    assert rule["source"] == "auto"
    assert rule["target_node"] == "gen_sql"
    assert "看7天" in rule["correct_behavior"]
    assert corrections.remember_turn("alice", "昨天消耗是多少？") is None

    preview = corrections.preview_turn_rule("alice", "刚才回答错了，应该看7天")
    assert preview is not None
    assert preview["target_node"] == "gen_sql"
    assert preview["target_node_label"] == "取数生成"
    assert "看7天" in preview["correct_behavior"]
    assert corrections.preview_turn_rule("alice", "昨天消耗是多少？") is None
    assert corrections.preview_turn_rule("", "刚才回答错了，应该看7天") is None

    from app.core import graph

    public = graph.public_response({"correction_learned": preview})
    assert public["correction_learned"] == preview
    assert public["corrections_applied"] == []


def test_finalize_persists_applied_and_learned_rules_in_stored_response(monkeypatch):
    import time

    from app.core import context as context_store
    from app.core import graph

    rule = corrections.create_rule(
        "alice",
        trigger="报告格式",
        wrong_behavior="用了表格",
        correct_behavior="回答不要用表格，用纯文本列表",
        target_node="gen_report",
    )
    assert rule
    corrections.prompt_block(
        corrections.load_for_turn("alice"), "gen_report", "昨天消耗", request_id="req-final"
    )
    captured: dict = {}
    monkeypatch.setattr(context_store, "record_turn", lambda *a, **kw: captured.update(kw))
    monkeypatch.setattr(graph, "_charge_turn_credits", lambda *a, **kw: None)
    monkeypatch.setattr(corrections, "remember_turn_async", lambda *a, **kw: None)
    monkeypatch.setattr(corrections, "flush_hits_async", lambda *a, **kw: None)
    result = graph._finalize(
        {"report": "纯文本回答", "trace": []},
        "昨天回答错了，应该用纯文本列表",
        "req-final",
        "sess-final",
        time.perf_counter(),
        None,
        "alice",
    )
    stored = captured["response"]
    assert result["corrections_applied"][0]["id"] == rule["id"]
    assert result["corrections_applied"][0]["correct_behavior"] == "回答不要用表格，用纯文本列表"
    assert stored["corrections_applied"] == result["corrections_applied"]
    assert result["correction_learned"] is not None
    assert stored["correction_learned"] == result["correction_learned"]
    assert corrections.consume_applied("req-final") == []


def test_public_response_carries_applied_rule_summary():
    from app.core import graph

    applied = [
        {
            "id": "corr_1",
            "trigger": "报告格式",
            "correct_behavior": "不要用表格",
            "target_node": "gen_report",
            "target_node_label": "报告回答",
            "source": "manual",
        }
    ]
    public = graph.public_response({"corrections_applied": applied})
    assert public["corrections_applied"] == applied


def test_extract_rule_splits_prefer_and_dont_do_patterns():
    preferred = corrections.extract_rule("我要的是7天，不是3天")
    assert preferred is not None
    assert preferred["correct_behavior"] == "7天"
    assert preferred["wrong_behavior"] == "3天"

    switched = corrections.extract_rule("以后不要用 ad_stat 表，用 imp_bilibili")
    assert switched is not None
    assert "ad_stat" in switched["wrong_behavior"]
    assert "imp_bilibili" in switched["correct_behavior"]
    assert "ad_stat" not in switched["correct_behavior"]

    retried = corrections.extract_rule("别再按3天查了，按7天查")
    assert retried is not None
    assert "3天" in retried["wrong_behavior"]
    assert retried["correct_behavior"] == "按7天查"

    table = corrections.extract_rule("以后不要用表格，用列表")
    assert table is not None
    assert table["target_node"] == "gen_report"
    assert table["wrong_behavior"] == "用表格"
    assert table["correct_behavior"] == "用列表"


def test_forbidden_tables_guard_matches_only_explicit_table_bans():
    rules = [
        corrections.create_rule(
            "alice",
            trigger="不要再用旧表",
            wrong_behavior="用了 ad_stat",
            correct_behavior="以后不要用 ad_stat 表，用 imp_bilibili",
            target_node="gen_sql",
        ),
        corrections.create_rule(
            "alice",
            trigger="取消停用的规则",
            correct_behavior="不要用 imp_old 表",
            target_node="gen_sql",
            enabled=False,
        ),
        corrections.create_rule(
            "alice",
            trigger="别用 join 这个词",
            correct_behavior="不要用 join",
            target_node="gen_sql",
        ),
    ]
    assert {item["trigger"] for item in rules if item}
    loaded = corrections.load_for_turn("alice")
    banned = corrections.forbidden_tables(loaded, "gen_sql")
    assert set(banned) == {"ad_stat"}

    bad_sql = "SELECT plan_id, SUM(cost) FROM ad_stat WHERE stat_date='2026-12-24'"
    violations = corrections.sql_table_violations(bad_sql, loaded, "gen_sql")
    assert violations and violations[0]["table"] == "ad_stat"
    msg = corrections.sql_guard_message(violations)
    assert "ad_stat" in msg and "不要使用表" in msg and "imp_bilibili" in msg

    ok_sql = "SELECT plan_id, SUM(cost) FROM imp_bilibili WHERE stat_date='2026-12-24'"
    assert corrections.sql_table_violations(ok_sql, loaded, "gen_sql") == []
    # 其他节点不应用 SQL 规则的硬约束
    assert corrections.sql_table_violations(bad_sql, loaded, "gen_report") == []


def test_sql_table_guard_matches_real_tables_only_not_alias_column_or_literal():
    rule = corrections.create_rule(
        "alice",
        trigger="取数不要走旧表",
        wrong_behavior="用了 ad_stat",
        correct_behavior="以后不要用 ad_stat 表，用 imp_ad_stat_daily",
        target_node="gen_sql",
    )
    assert rule is not None
    loaded = corrections.load_for_turn("alice")
    for ok_sql in [
        "SELECT SUM(cost) FROM imp_ad_stat_daily",
        "SELECT SUM(cost) FROM imp_ad_stat_daily ad_stat",
        "SELECT ad_stat, SUM(cost) FROM imp_ads GROUP BY ad_stat",
        "SELECT SUM(cost) FROM imp_ads WHERE source = 'ad_stat'",
        "WITH ad_stat AS (SELECT * FROM imp_ads) SELECT * FROM ad_stat",
    ]:
        assert corrections.sql_table_violations(ok_sql, loaded, "gen_sql") == [], ok_sql
    for bad_sql in [
        "SELECT SUM(cost) FROM ad_stat",
        "SELECT SUM(cost) FROM imp_ads JOIN ad_stat ON imp_ads.plan_id = ad_stat.plan_id",
        "SELECT SUM(cost) FROM `ad_stat`",
        "SELECT SUM(cost) FROM db.ad_stat",
    ]:
        assert corrections.sql_table_violations(bad_sql, loaded, "gen_sql"), bad_sql
    # MCP 显式传入的 table_name 仍参与校验
    assert corrections.sql_table_violations("", loaded, "gen_sql", tables=["ad_stat"])
    assert corrections.sql_table_violations("", loaded, "gen_sql", tables=["imp_ad_stat_daily"]) == []


def test_update_row_db_releases_soft_deleted_hash_conflict(monkeypatch):
    class FakeResult:
        rowcount = 1

    class FakeConn:
        def __init__(self):
            self.calls: list[tuple[str, dict]] = []

        def execute(self, statement, params=None):
            self.calls.append((str(statement), dict(params or {})))
            return FakeResult()

    conn = FakeConn()

    class FakeTx:
        def __enter__(self):
            return conn

        def __exit__(self, *args):
            return False

    class FakeEngine:
        def begin(self):
            return FakeTx()

    monkeypatch.setattr(corrections, "_ensure_table", lambda: True)
    monkeypatch.setattr(corrections, "_rw_engine", lambda: FakeEngine())
    row = {
        "id": "corr_new",
        "user_id": "alice",
        "trigger": "取数表规则",
        "wrong_behavior": "用了旧表",
        "correct_behavior": "看7天",
        "examples": "",
        "target_node": "gen_sql",
        "enabled": True,
        "priority": 0,
        "normalized_hash": "b" * 64,
    }
    deleted = {
        "id": "corr_deleted",
        "user_id": "alice",
        "normalized_hash": "a" * 64,
        "deleted_at": "2026-12-25T10:00:00",
    }
    assert corrections._update_row_db(row, release_deleted=deleted) is True
    assert len(conn.calls) == 2
    release_sql, release_params = conn.calls[0]
    assert "deleted_at IS NOT NULL" in release_sql
    assert release_params["release_id"] == "corr_deleted"
    assert len(release_params["tombstone"]) == 64
    assert release_params["tombstone"] != "a" * 64
    _, update_params = conn.calls[1]
    assert update_params["priority"] == 0
    # 不释放时只执行主更新
    conn.calls.clear()
    assert corrections._update_row_db(row) is True
    assert len(conn.calls) == 1


def test_validate_sql_node_blocks_forbidden_table_and_requests_retry(monkeypatch):
    from app.core import nodes

    rule = corrections.create_rule(
        "alice",
        trigger="取数不要走旧表",
        wrong_behavior="查询 ad_stat",
        correct_behavior="以后不要用 ad_stat 表，用 imp_bilibili",
        target_node="gen_sql",
    )
    assert rule is not None

    class OkResult:
        ok = True
        sql = "SELECT plan_name, cost FROM ad_stat WHERE stat_date='2026-12-24'"
        tables = ["ad_stat"]
        warnings: list[str] = []
        message = "ok"

    monkeypatch.setattr(nodes, "_known_columns", lambda: None)
    monkeypatch.setattr(nodes, "validate_sql", lambda *a, **k: OkResult())
    out = nodes.validate_sql_node(
        {
            "sql": OkResult.sql,
            "correction_rules": [rule],
            "retry_count": 0,
            "trace": [],
        }
    )
    assert out["sql_valid"] is False
    assert out["retry_count"] == 1
    assert "ad_stat" in out["validate_msg"] and "纠错规则" in out["validate_msg"]
    assert out["trace"][-1]["summary"] == "correction-guard"

    allowed = OkResult()
    allowed.sql = "SELECT plan_name, cost FROM imp_bilibili WHERE stat_date='2026-12-24'"
    allowed.tables = ["imp_bilibili"]
    monkeypatch.setattr(nodes, "validate_sql", lambda *a, **k: allowed)
    ok = nodes.validate_sql_node(
        {
            "sql": allowed.sql,
            "correction_rules": [rule],
            "retry_count": 0,
            "trace": [],
        }
    )
    assert ok["sql_valid"] is True
    assert ok["validate_msg"] == "ok"

    # 合规表使用被禁表名作为别名时，不应被裸词正则误拦截
    alias_result = OkResult()
    alias_result.sql = "SELECT SUM(cost) FROM imp_bilibili ad_stat"
    alias_result.tables = ["imp_bilibili"]
    monkeypatch.setattr(nodes, "validate_sql", lambda *a, **k: alias_result)
    alias_ok = nodes.validate_sql_node(
        {
            "sql": alias_result.sql,
            "correction_rules": [rule],
            "retry_count": 0,
            "trace": [],
        }
    )
    assert alias_ok["sql_valid"] is True
    assert alias_ok["validate_msg"] == "ok"


def test_mcp_and_semantic_validate_nodes_enforce_forbidden_table_guard(monkeypatch):
    from app.core import mcp_data_nodes, semantic_nodes

    rule = corrections.create_rule(
        "alice",
        trigger="取数不要走旧表",
        wrong_behavior="查询 ad_stat",
        correct_behavior="以后不要用 ad_stat 表，用 imp_bilibili",
        target_node="gen_sql",
    )
    assert rule is not None
    state = {
        "correction_rules": [rule],
        "retry_count": 0,
        "trace": [],
    }

    monkeypatch.setattr(
        mcp_data_nodes,
        "call_tool",
        lambda *a, **k: {"sql": "SELECT plan_name FROM ad_stat LIMIT 10"},
    )
    mcp_guard = mcp_data_nodes.validate_query_node(
        {
            **state,
            "query_spec": {
                "tool": "query_imported_data_tool",
                "args": {"table_name": "imp_bilibili"},
            },
        }
    )
    assert mcp_guard["sql_valid"] is False
    assert "ad_stat" in mcp_guard["validate_msg"]
    assert mcp_guard["trace"][-1]["summary"] == "correction-guard"

    monkeypatch.setattr(
        mcp_data_nodes,
        "call_tool",
        lambda *a, **k: {"sql": "SELECT SUM(cost) FROM imp_bilibili ad_stat LIMIT 10"},
    )
    mcp_alias_ok = mcp_data_nodes.validate_query_node(
        {
            **state,
            "query_spec": {
                "tool": "query_imported_data_tool",
                "args": {"table_name": "imp_bilibili"},
            },
        }
    )
    assert mcp_alias_ok["sql_valid"] is True

    monkeypatch.setattr(
        semantic_nodes,
        "call_tool",
        lambda *a, **k: {"sql": "SELECT plan_name FROM ad_stat LIMIT 10"},
    )
    semantic_guard = semantic_nodes.validate_query_node(
        {**state, "query_spec": {"report": "1001"}}
    )
    assert semantic_guard["sql_valid"] is False
    assert "ad_stat" in semantic_guard["validate_msg"]
    assert semantic_guard["trace"][-1]["summary"] == "correction-guard"

    monkeypatch.setattr(
        semantic_nodes,
        "call_tool",
        lambda *a, **k: {"sql": "SELECT plan_name FROM imp_bilibili LIMIT 10"},
    )
    semantic_ok = semantic_nodes.validate_query_node(
        {**state, "query_spec": {"report": "1001"}}
    )
    assert semantic_ok["sql_valid"] is True
    assert "imp_bilibili" in semantic_ok["sql"]


def test_report_rule_violation_and_deterministic_table_strip():
    rule = corrections.create_rule(
        "alice",
        trigger="回答不要用表格",
        wrong_behavior="输出 Markdown 表格",
        correct_behavior="回答不要用表格，用简洁的纯文本列表",
        target_node="gen_report",
    )
    assert rule is not None
    table_answer = "近 7 天消耗如下：\n\n| 计划 | 消耗 |\n| --- | --- |\n| 计划A | 100 |\n| 计划B | 80 |\n\n整体表现稳定。"
    issue = corrections.report_rule_violation(table_answer, [rule], "gen_report")
    assert "表格" in issue
    guarded = corrections.apply_report_rules(table_answer, [rule], "gen_report")
    assert "|" not in guarded
    assert "计划A" in guarded and "消耗：100" in guarded
    assert "计划B" in guarded and "整体表现稳定" in guarded
    # 无违规或非报告节点不改写
    assert corrections.apply_report_rules("整体表现稳定。", [rule], "gen_report") == "整体表现稳定。"
    assert corrections.report_rule_violation(table_answer, [rule], "gen_sql") == ""


def test_gen_report_retries_and_strips_table_when_rule_persists(monkeypatch):
    from app.core import nodes

    corrected = corrections.create_rule(
        "alice",
        trigger="回答不要用表格",
        wrong_behavior="输出 Markdown 表格",
        correct_behavior="回答不要用表格，用简洁的纯文本列表",
        target_node="gen_report",
    )
    assert corrected is not None

    class FakeLLM:
        available = True
        last_usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        last_call_model = {"model": "fake", "name": "fake"}
        last_meta: dict = {}

        def __init__(self) -> None:
            self.user_prompts: list[str] = []
            self.calls = 0

        def chat(self, *, system: str, user: str, **kwargs):
            self.user_prompts.append(user)
            self.calls += 1
            if self.calls == 1:
                answer = "近 7 天消耗如下：\\n| 计划 | 消耗 |\\n| --- | --- |\\n| 计划A | 100 |\\n\\n整体表现稳定。"
            else:
                answer = "近 7 天消耗如下：\\n| 计划 | 消耗 |\\n| --- | --- |\\n| 计划A | 100 |\\n| 计划B | 80 |\\n\\n整体表现稳定。"
            return '{"shape":"summary","answer":"' + answer + '","suggestions":[]}'

    fake = FakeLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "_eval_fast", lambda: False)
    monkeypatch.setattr(nodes, "_resolve_thinking", lambda state: ("fast", "测试"))
    monkeypatch.setattr(nodes, "_answer_shape", lambda state: "summary")
    monkeypatch.setattr(nodes, "_shape_brief", lambda shape, state: "summary")
    monkeypatch.setattr(nodes, "_report_visible_limit", lambda state: 20)
    monkeypatch.setattr(nodes, "_data_scope_note", lambda state: "全量 2 行")
    monkeypatch.setattr(nodes, "_field_legend", lambda columns: "cost=消耗（元）")
    monkeypatch.setattr(nodes, "_previous_answer_opening", lambda state: "")
    monkeypatch.setattr(nodes, "_current_question", lambda state: state.get("question", ""))
    monkeypatch.setattr(nodes.baseline_store, "account_baseline_note", lambda *a, **k: "无")
    monkeypatch.setattr(nodes.knowledge, "select_knowledge", lambda question: [])
    monkeypatch.setattr(nodes.feedback_store, "prompt_sections", lambda question: ("", ""))
    monkeypatch.setattr(nodes.memory_store, "preference_prompt", lambda *a, **k: "")
    monkeypatch.setattr(nodes.answer_cache, "get", lambda *a, **k: None)
    monkeypatch.setattr(nodes.answer_cache, "put", lambda *a, **k: None)

    state = {
        "question": "最近 7 天各计划消耗",
        "rows": [
            {"plan_name": "计划A", "cost": 100},
            {"plan_name": "计划B", "cost": 80},
        ],
        "columns": ["plan_name", "cost"],
        "anomalies": [],
        "period_changes": [],
        "trace": [],
        "history": [],
        "thinking_mode": "fast",
        "date_start": "2026-12-01",
        "date_end": "2026-12-07",
        "correction_rules": [corrected],
    }
    result = nodes.gen_report_node(state)
    assert fake.calls == 2
    assert "违反纠错规则" in fake.user_prompts[1]
    assert "|" not in result["report"]
    assert "计划A" in result["report"] and "消耗：100" in result["report"]
    assert "自动修正" in result["trace"][-1].get("note", "")


def test_attachment_and_mcp_answer_inject_general_answer_rules_and_strip_tables(monkeypatch):
    import json

    from app.core import mcp_hub, nodes

    rule = corrections.create_rule(
        "alice",
        trigger="回答不要用表格",
        wrong_behavior="输出了 Markdown 表格",
        correct_behavior="回答不要用表格，用简洁的纯文本列表",
        target_node="general_answer",
    )
    assert rule is not None
    state = {
        "question": "帮我查一下梦想大会议室今天能不能用",
        "attachment_context": "梦想大会议室可容纳 20 人",
        "intent": "out_of_scope",
        "correction_rules": [rule],
        "request_id": "req-extra",
        "trace": [],
    }

    captured: dict[str, str] = {}
    calls: list[str] = []

    class FakeLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def chat(self, system="", user="", *args, **kwargs):
            calls.append(f"{system}\n{user}")
            if "外部工具路由助手" in system:
                return json.dumps(
                    {
                        "match": True,
                        "server": "demo",
                        "tool": "query_room",
                        "args": {"room": "梦想"},
                        "reason": "查询会议室",
                    },
                    ensure_ascii=False,
                )
            return "| 会议室 | 容纳 |\n| --- | --- |\n| 梦想大会议室 | 20 人 |"

    def fake_reply(system, user, **kwargs):
        captured["attachment_user"] = user
        return "| 会议室 | 容纳 |\n| --- | --- |\n| 梦想大会议室 | 20 人 |"

    monkeypatch.setattr(nodes, "llm_client", FakeLLM())
    monkeypatch.setattr(nodes, "_llm_reply", fake_reply)
    attachment = nodes.attachment_answer_node(
        {**state, "attachment_context": "梦想大会议室可容纳 20 人"}
    )
    assert "纠错规则" in captured["attachment_user"]
    assert rule["correct_behavior"] in captured["attachment_user"]
    assert "梦想大会议室" in attachment["report"]
    assert not corrections.has_markdown_table(attachment["report"])

    monkeypatch.setattr(
        mcp_hub,
        "collect_tool_catalog",
        lambda: [
            {
                "server": "demo",
                "name": "query_room",
                "description": "按会议室名称查询容量与预订",
                "params": [{"name": "room", "type": "string", "description": "名称关键词"}],
            }
        ],
    )
    monkeypatch.setattr(mcp_hub, "call_tool", lambda *a, **k: "梦想大会议室可容纳 20 人")
    monkeypatch.setattr(nodes, "llm_client", FakeLLM())
    mcp_result = nodes.mcp_answer_node(dict(state))
    answer_prompts = [item for item in calls if "外部工具路由助手" not in item]
    assert answer_prompts and "纠错规则" in answer_prompts[0]
    assert rule["correct_behavior"] in answer_prompts[0]
    assert "梦想大会议室" in mcp_result["report"]
    assert not corrections.has_markdown_table(mcp_result["report"])


def test_corrections_api_crud_is_scoped(monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.main import app

    settings = get_settings()
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "auth_enabled", False)
    headers = {"Authorization": "Bearer test-token", "X-User-Id": "alice"}
    other_headers = {"Authorization": "Bearer test-token", "X-User-Id": "bob"}
    client = TestClient(app)

    created = client.post(
        "/corrections",
        headers=headers,
        json={
            "trigger": "三天与七天切换",
            "wrong_behavior": "点了三天仍按七天查询",
            "correct_behavior": "点击三天后按三天查询",
            "target_node": "gen_sql",
            "priority": 70,
        },
    )
    assert created.status_code == 201, created.text
    rule = created.json()
    assert rule["trigger"] == "三天与七天切换"
    assert rule["editable"] is True
    assert rule["target_node_label"] == "取数生成"

    alice_list = client.get("/corrections", headers=headers).json()
    assert alice_list["count"] == 1
    assert alice_list["nodes"][0]["value"] == "all"
    assert alice_list["can_manage_global"] is True
    assert client.get("/corrections", headers=other_headers).json()["count"] == 0

    global_created = client.post(
        "/corrections",
        headers=headers,
        json={
            "trigger": "全局单位口径",
            "wrong_behavior": "省略金额单位",
            "correct_behavior": "金额必须带「元」",
            "target_node": "all",
            "scope": "global",
        },
    )
    assert global_created.status_code == 201, global_created.text
    assert global_created.json()["scope"] == "global"
    assert client.get("/corrections", headers=other_headers).json()["count"] == 1

    forbidden = client.patch(f"/corrections/{rule['id']}", headers=other_headers, json={"enabled": False})
    assert forbidden.status_code == 404

    patched = client.patch(
        f"/corrections/{rule['id']}",
        headers=headers,
        json={"enabled": False},
    )
    assert patched.status_code == 200
    assert patched.json()["enabled"] is False

    deleted = client.delete(f"/corrections/{rule['id']}", headers=headers)
    assert deleted.status_code == 200
    assert client.get("/corrections", headers=headers).json()["count"] == 1


def test_corrections_api_non_admin_cannot_create_or_edit_global_rules(monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.core.api_auth import current_user
    from app.core.auth import User
    from app.main import app

    settings = get_settings()
    monkeypatch.setattr(settings, "api_token", "test-token")
    monkeypatch.setattr(settings, "auth_enabled", False)
    headers = {"Authorization": "Bearer test-token"}
    client = TestClient(app)

    app.dependency_overrides[current_user] = lambda: User(
        id="normal-user", username="normal", role="user", status="active"
    )
    try:
        listed = client.get("/corrections", headers=headers).json()
        assert listed["can_manage_global"] is False

        denied = client.post(
            "/corrections",
            headers=headers,
            json={
                "trigger": "全局规则",
                "correct_behavior": "所有人都必须遵守",
                "scope": "global",
            },
        )
        assert denied.status_code == 403

        created = client.post(
            "/corrections",
            headers=headers,
            json={
                "trigger": "个人规则",
                "correct_behavior": "仅我自己生效",
                "scope": "user",
            },
        )
        assert created.status_code == 201, created.text
        own_rule = created.json()
        assert own_rule["scope"] == "user"
        assert own_rule["editable"] is True

        # 全局规则对非管理员只读且不可修改/删除
        global_rule = corrections.create_rule(
            "",
            trigger="全局统一口径",
            correct_behavior="金额必须带单位",
            target_node="all",
            scope="global",
        )
        assert global_rule is not None
        public = client.get("/corrections", headers=headers).json()
        global_item = next(item for item in public["items"] if item["id"] == global_rule["id"])
        assert global_item["editable"] is False
        assert client.patch(
            f"/corrections/{global_rule['id']}", headers=headers, json={"enabled": False}
        ).status_code == 404
        assert client.delete(f"/corrections/{global_rule['id']}", headers=headers).status_code == 404
    finally:
        app.dependency_overrides.pop(current_user, None)
