from app.core import entity_resolver, nodes


def _table_row():
    return {
        "table_name": "imp_data",
        "display_name": "仪表盘-三连历史投放数据",
        "description": (
            "字段：\n"
            "  stat_date 日期（原列名：日期）\n"
            "  col1 整数（原列名：账号id）\n"
            "  col2 VARCHAR(42)（原列名：账号名称）\n"
            "  col3 整数（原列名：客户id）\n"
            "  col4 VARCHAR(37)（原列名：客户名称）\n"
            "  col5 整数（原列名：展示量）\n"
            "  click 整数（原列名：点击量）\n"
            "  col6 小数（原列名：三连投放总消耗(毫分)）\n"
            "  col10 小数（原列名：订单提交金额）\n"
            "  col11 整数（原列名：播放量）\n"
            "  col14 整数（原列名：互动量）\n"
            "  col18 整数（原列名：涨粉数）\n"
            "  col23 整数（原列名：直播间预约数）\n"
        ),
        "columns_json": None,
        "created_at": "2026-12-10 16:26:57",
    }


def _rows():
    return [
        {
            "account_id": 3571320,
            "account_name": "黑白调-带货起飞-淘联-E3新",
            "customer_id": 3065291,
            "customer_name": "芜湖黑白调科技有限公司镜湖分公司",
        },
        {
            "account_id": 4469295,
            "account_name": "黑白调T8-带货起飞--淘联",
            "customer_id": 3065291,
            "customer_name": "芜湖黑白调科技有限公司镜湖分公司",
        },
        {
            "account_id": 3571359,
            "account_name": "黑白调-带货起飞-淘联-E3搜索",
            "customer_id": 3065291,
            "customer_name": "芜湖黑白调科技有限公司镜湖分公司",
        },
    ]


def test_extract_identifiers_skips_dates_and_amounts():
    assert entity_resolver.extract_identifiers(
        "3065291发一下这个账号的12/8的数据，消耗6383.26元，日期2026-12-08"
    ) == ["3065291"]


def test_identity_question_detection():
    assert entity_resolver.is_identity_question("3065291是什么")
    assert entity_resolver.is_identity_question("3065291")
    assert entity_resolver.is_identity_question("3065291是客户还是账号")
    assert entity_resolver.is_identity_question("3065291下面有哪些账号")
    assert not entity_resolver.is_identity_question("3065291这个账号12/8的数据")
    assert not entity_resolver.is_identity_question("3065291是什么数据")
    assert not nodes._looks_meaningless("3065291")


def test_entity_columns_from_description():
    cols = entity_resolver.entity_columns(_table_row())

    assert cols.account_id == "col1"
    assert cols.account_name == "col2"
    assert cols.customer_id == "col3"
    assert cols.customer_name == "col4"
    assert cols.cost == "col6"
    assert cols.impression == "col5"
    assert cols.revenue == "col10"
    assert cols.revenue_alias == "order_amount"
    assert cols.metrics["play_count"] == "col11"
    assert cols.metrics["interaction_count"] == "col14"


def test_customer_resolution_explains_and_lists_accounts():
    cols = entity_resolver.entity_columns(_table_row())
    resolution = entity_resolver._build_resolution(
        "3065291", _table_row(), cols, _rows(), "查询账号3065291在12月8日的数据"
    )

    assert resolution.kind == "customer"
    assert "客户ID" in resolution.note
    assert "不是账号ID" in resolution.note
    assert "3571320" in resolution.note
    assert "4469295" in resolution.note
    assert "3571359" in resolution.note
    assert len(resolution.accounts) == 3


def test_account_resolution_explains_owner():
    cols = entity_resolver.entity_columns(_table_row())
    resolution = entity_resolver._build_resolution(
        "3571320", _table_row(), cols, _rows(), "查询账号3571320在12月8日的数据"
    )

    assert resolution.kind == "account"
    assert "账号ID" in resolution.note
    assert "所属客户ID：3065291" in resolution.note


def test_customer_sql_filters_customer_and_groups_by_account():
    cols = entity_resolver.entity_columns(_table_row())
    resolution = entity_resolver._build_resolution(
        "3065291", _table_row(), cols, _rows(), "查询账号3065291在12月8日的数据"
    )

    sql = entity_resolver.build_customer_sql(
        resolution, "2026-12-08", "2026-12-08", question="发一下这个账号12/8的数据"
    )

    assert "`col3` = 3065291" in sql
    assert "`col1` = 3065291" not in sql
    assert "AS account_id" in sql
    assert "AS order_amount" in sql
    assert "GROUP BY `stat_date`, `col3`, `col4`, `col1`, `col2`" in sql
    # 用户没点名播放/互动，默认不展开过多列
    assert "AS play_count" not in sql


def test_customer_sql_adds_requested_metric():
    cols = entity_resolver.entity_columns(_table_row())
    resolution = entity_resolver._build_resolution(
        "3065291", _table_row(), cols, _rows(), "查询客户3065291 12/8 的播放量"
    )

    sql = entity_resolver.build_customer_sql(
        resolution, "2026-12-08", "2026-12-08", question="查询客户3065291 12/8 的播放量"
    )

    assert "AS play_count" in sql
    assert "AS interaction_count" not in sql


def test_customer_sql_multiday_aggregates_by_account():
    cols = entity_resolver.entity_columns(_table_row())
    resolution = entity_resolver._build_resolution(
        "3065291", _table_row(), cols, _rows(), "3065291的数据"
    )

    sql = entity_resolver.build_customer_sql(
        resolution, "2026-12-03", "2026-12-09", question="3065291的数据"
    )

    assert "GROUP BY `col3`, `col4`, `col1`, `col2`" in sql
    assert "SELECT `stat_date`" not in sql


def test_resolve_prefers_customer_when_id_is_not_account(monkeypatch):
    monkeypatch.setattr(
        entity_resolver, "load_imported_tables", lambda engine=None: [_table_row()]
    )
    monkeypatch.setattr(
        entity_resolver,
        "_query_matches",
        lambda table, columns, value, engine=None: _rows(),
    )

    resolution = entity_resolver.resolve("3065291这个账号12/8的数据")

    assert resolution is not None
    assert resolution.kind == "customer"
    assert resolution.customer_name == "芜湖黑白调科技有限公司镜湖分公司"
    assert len(resolution.accounts) == 3
