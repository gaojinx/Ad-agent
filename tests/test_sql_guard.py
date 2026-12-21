import pytest

from app.core.sql_guard import validate_sql

KNOWN = {
    "ad_stat": {
        "stat_date", "plan_id", "creative_id", "cost", "impression",
        "click", "leads", "conversion", "revenue",
    },
    "ad_plan": {
        "plan_id", "plan_name", "channel", "budget", "status",
        "start_date", "end_date", "created_at",
    },
    "ad_creative": {"creative_id", "plan_id", "title", "video_type", "duration_sec", "created_at"},
    "ad_metric_meta": {
        "meta_id", "meta_type", "meta_key", "display_name", "definition",
        "formula", "threshold", "threshold_op", "table_name", "embedding",
    },
}


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM ad_stat",
        "/*x*/ delete from ad_stat",
        "UPDATE ad_plan SET budget = 1",
        "INSERT INTO ad_stat (cost) VALUES (1)",
        "DROP TABLE ad_stat",
        "TRUNCATE TABLE ad_stat",
        "SELECT * FROM ad_stat; DROP TABLE ad_plan",
        "SELECT * FROM mysql.user",
        "SELECT * FROM eval_case",
        "SELECT embedding FROM ad_metric_meta",
        "SELECT load_file('/etc/passwd')",
    ],
)
def test_dangerous_sql_blocked(sql):
    result = validate_sql(sql, known_columns=KNOWN)
    assert not result.ok
    assert result.sql == ""


def test_select_passes_and_auto_limit():
    result = validate_sql("SELECT plan_id, cost FROM ad_stat", max_rows=500, known_columns=KNOWN)
    assert result.ok
    assert "LIMIT 500" in result.sql.upper()


def test_limit_is_tightened():
    result = validate_sql("SELECT plan_id FROM ad_stat LIMIT 9999", max_rows=500, known_columns=KNOWN)
    assert result.ok
    assert "LIMIT 500" in result.sql.upper()


def test_cte_and_join_pass():
    sql = (
        "WITH recent AS (SELECT plan_id, SUM(cost) AS cost FROM ad_stat "
        "WHERE stat_date >= '2026-01-01' GROUP BY plan_id) "
        "SELECT p.plan_name, r.cost FROM recent r JOIN ad_plan p ON p.plan_id = r.plan_id"
    )
    result = validate_sql(sql, known_columns=KNOWN)
    assert result.ok, result.message


def test_unknown_column_rejected():
    result = validate_sql("SELECT plan_nam FROM ad_plan", known_columns=KNOWN)
    assert not result.ok
    assert "字段不存在" in result.message


def test_column_from_wrong_table_rejected():
    result = validate_sql("SELECT channel FROM ad_stat", known_columns=KNOWN)
    assert not result.ok
    assert "ad_stat.channel" in result.message


def test_qualified_join_column_passes():
    sql = (
        "SELECT p.channel, SUM(s.cost) AS cost FROM ad_stat s "
        "JOIN ad_plan p ON p.plan_id = s.plan_id GROUP BY p.channel"
    )
    result = validate_sql(sql, known_columns=KNOWN)
    assert result.ok, result.message


def test_alias_is_allowed():
    sql = "SELECT SUM(cost) AS total_cost FROM ad_stat GROUP BY plan_id ORDER BY total_cost DESC"
    result = validate_sql(sql, known_columns=KNOWN)
    assert result.ok, result.message


def test_alias_does_not_mask_unknown_aggregate_column():
    """`SUM(conversion) AS conversion` 同名别名不能让不存在的字段绕过校验。"""
    sql = "SELECT SUM(cost) AS cost, SUM(conversion) AS conversion FROM ad_plan GROUP BY plan_id"
    result = validate_sql(sql, known_columns=KNOWN)
    assert not result.ok
    assert "ad_plan.conversion" in result.message


def test_replace_function_not_blocked():
    result = validate_sql("SELECT REPLACE(plan_name, 'a', 'b') AS x FROM ad_plan", known_columns=KNOWN)
    assert result.ok, result.message


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM ad_metric_meta",
        "SELECT @@version, USER() FROM ad_plan",
        "SELECT SLEEP(1) FROM ad_plan",
        "SELECT BENCHMARK(1000000, MD5('x')) FROM ad_plan",
        "SELECT GET_LOCK('x', 60) FROM ad_plan",
        "SELECT * FROM information_schema.columns",
        "SELECT * FROM other_db.ad_stat",
        "SELECT plan_id FROM ad_stat LIMIT 500 OFFSET 999999999999",
    ],
)
def test_guard_bypasses_blocked(sql):
    result = validate_sql(sql, known_columns=KNOWN)
    assert not result.ok, f"应当拦截：{sql}"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT @@version FROM ad_plan",
        "SELECT @@hostname, @@datadir FROM ad_plan",
        "SELECT CONNECTION_ID() FROM ad_plan",
        "SELECT CURRENT_USER FROM ad_plan",
    ],
)
def test_system_variables_blocked(sql):
    """@@version 会被 sqlglot 解析成 SessionParameter，必须单独拦截。"""
    result = validate_sql(sql, known_columns=KNOWN)
    assert not result.ok, f"应当拦截：{sql}"


def test_literal_dangerous_words_allowed():
    for sql in (
        "SELECT plan_name FROM ad_plan WHERE plan_name LIKE '%delete from%'",
        "SELECT plan_name FROM ad_plan WHERE plan_name LIKE '%create table%'",
    ):
        result = validate_sql(sql, known_columns=KNOWN)
        assert result.ok, result.message


def test_literal_comment_chars_preserved():
    result = validate_sql(
        "SELECT plan_name FROM ad_plan WHERE plan_name = 'a#b'", known_columns=KNOWN
    )
    assert result.ok, result.message
    assert "'a#b'" in result.sql
    result = validate_sql(
        "SELECT plan_name FROM ad_plan WHERE plan_name = 'x--y'", known_columns=KNOWN
    )
    assert result.ok, result.message
    assert "'x--y'" in result.sql


def test_count_star_on_sensitive_table_allowed():
    result = validate_sql("SELECT COUNT(*) FROM ad_metric_meta", known_columns=KNOWN)
    assert result.ok, result.message
