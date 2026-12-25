"""语义层单测：加载 / 编译 / 执行 / 权限 / root 守卫。

不依赖真实 MySQL：执行类用例把 db.get_read_engine 指到内存 sqlite，
编译类用例纯函数断言（SQL 形态与参数绑定）。
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from app.config import get_settings
from app.core import db
from app.semantic.compiler import SemanticError, compile_query
from app.semantic.loader import SemanticConfigError, load_manifest
from app.semantic.models import QueryRequest


@pytest.fixture(autouse=True)
def _default_ro_user(monkeypatch):
    """隔离各机器 .env 里可能的只读账号差异。"""
    monkeypatch.setattr(get_settings(), "mysql_user_ro", "ad_ro")


@pytest.fixture()
def sqlite_engine(monkeypatch):
    """内存 sqlite 上建 ad_plan/ad_creative/ad_stat 三表并播种样例数据。"""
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
        conn.execute(sa.text("INSERT INTO ad_creative VALUES (10,'口播A','口播'),(11,'剧情B','剧情')"))
        conn.execute(sa.text(
            "INSERT INTO ad_stat VALUES"
            " ('2026-12-01',1,10,1000.0,50000,1200,20,5,3000.0),"
            " ('2026-12-01',2,11,800.0,30000,600,10,2,1600.0),"
            " ('2026-12-02',1,10,1200.0,60000,1500,30,8,4200.0)"
        ))
    monkeypatch.setattr(db, "get_read_engine", lambda: engine)
    return engine


# ---------------------------------------------------------------- loader
def test_manifest_loads_with_version():
    manifest = load_manifest(refresh=True)
    assert manifest.version >= 1
    assert {"channel_summary", "plan_performance", "creative_performance"} <= set(manifest.reports)
    # 报表交叉引用已通过校验：指标/维度都存在
    report = manifest.reports["channel_summary"]
    assert "cpl" in report.metrics and "channel" in report.dimensions


def test_metric_parity_with_nl2sql_metrics_yaml():
    """守护双份口径定义：NL2SQL 的 metrics.yaml 与语义层 manifest.yaml 不允许漂移。

    两份文件各自服务一条取数通道（NL2SQL 提示词注入 / 语义层编译），
    阈值或方向不一致意味着同一问题在两条通道给出不同异常判断。
    """

    import yaml

    from app.config import BASE_DIR

    legacy = yaml.safe_load((BASE_DIR / "config" / "metrics.yaml").read_text(encoding="utf-8"))["metrics"]
    manifest = load_manifest(refresh=True)
    for name, item in legacy.items():
        metric = manifest.metrics.get(name)
        assert metric is not None, f"metrics.yaml 的指标 {name} 未同步进语义层 manifest.yaml"
        if item.get("threshold") is not None:
            assert metric.threshold == pytest.approx(float(item["threshold"])), (
                f"指标 {name} 阈值不一致：metrics.yaml={item['threshold']} vs 语义层={metric.threshold}"
            )
            assert metric.threshold_op == item.get("threshold_op"), f"指标 {name} 阈值方向不一致"


def test_manifest_missing_dir_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "semantic_manifest_dir", str(tmp_path / "nowhere"))
    with pytest.raises(SemanticConfigError):
        load_manifest(refresh=True)


def test_report_tables_parsed_for_freshness():
    """FROM 骨架能解析出物理表名（供数据新鲜度提醒等下游消费）。"""
    manifest = load_manifest(refresh=True)
    assert manifest.reports["daily_trend"].tables == ["ad_stat"]
    assert manifest.reports["channel_summary"].tables == ["ad_stat", "ad_plan"]
    assert set(manifest.reports["creative_performance"].tables) == {"ad_stat", "ad_plan", "ad_creative"}


# ---------------------------------------------------------------- compiler
def test_compile_happy_path_binds_all_values():
    sql, params = compile_query(
        QueryRequest(
            report="channel_summary",
            metrics=["cost", "cpl"],
            dimensions=["channel"],
            date_start="2026-12-01",
            date_end="2026-12-07",
            filters=[{"dimension": "channel", "op": "in", "value": ["douyin"]}],
            order_by="cpl desc",
            limit=10,
        )
    )
    assert "GROUP BY p.channel" in sql
    assert "NULLIF(SUM(s.leads), 0)" in sql  # 比率指标防除零
    assert "LIMIT 10" in sql
    # 值全部参数绑定：SQL 里不出现字面量日期/渠道
    assert "2026-12-01" not in sql and "douyin" not in sql
    assert params["date_start"] == "2026-12-01"
    assert params["f2_0"] == "douyin"


def test_compile_rejects_unknown_references():
    with pytest.raises(SemanticError, match="未知报表"):
        compile_query(QueryRequest(report="nope"))
    with pytest.raises(SemanticError, match="不支持指标"):
        compile_query(QueryRequest(report="channel_summary", metrics=["profit"]))
    with pytest.raises(SemanticError, match="不支持维度"):
        compile_query(QueryRequest(report="channel_summary", dimensions=["plan_name"]))


def test_compile_rejects_bad_enum_and_date():
    with pytest.raises(SemanticError, match="枚举"):
        compile_query(
            QueryRequest(
                report="channel_summary",
                filters=[{"dimension": "channel", "op": "eq", "value": "抖音"}],
            )
        )
    with pytest.raises(SemanticError, match="日期非法"):
        compile_query(QueryRequest(report="channel_summary", date_start="2026/12/01"))


def test_compile_limit_clamped_to_settings(monkeypatch):
    monkeypatch.setattr(get_settings(), "sql_max_rows", 50)
    sql, _ = compile_query(QueryRequest(report="channel_summary", limit=10000))
    assert sql.rstrip().endswith("LIMIT 50")


def test_compile_order_field_must_be_selected():
    with pytest.raises(SemanticError, match="排序字段"):
        compile_query(
            QueryRequest(
                report="channel_summary",
                metrics=["cost"],
                order_by="roi desc",  # 未选 roi 不可排序
            )
        )


def test_compile_role_row_filters_forced(monkeypatch):
    """行级权限：角色过滤强制注入，且请求方不允许再过滤同一维度。"""
    data = load_manifest(refresh=True).model_dump()
    data["role_filters"] = {"douyin_ops": [{"dimension": "channel", "op": "in", "values": ["douyin"]}]}
    manifest = type(load_manifest()).model_validate(data)
    sql, params = compile_query(
        QueryRequest(report="channel_summary"), manifest, role="douyin_ops"
    )
    assert "p.channel IN" in sql and params["f0_0"] == "douyin"
    with pytest.raises(SemanticError, match="行级权限管控"):
        compile_query(
            QueryRequest(
                report="channel_summary",
                filters=[{"dimension": "channel", "op": "eq", "value": "kuaishou"}],
            ),
            manifest,
            role="douyin_ops",
        )


def test_compile_report_role_visibility():
    data = load_manifest(refresh=True).model_dump()
    data["reports"]["channel_summary"]["roles"] = ["analyst"]
    manifest = type(load_manifest()).model_validate(data)
    with pytest.raises(SemanticError, match="无权访问"):
        compile_query(QueryRequest(report="channel_summary"), manifest, role="viewer")


# ---------------------------------------------------------------- executor
def test_execute_query_on_sqlite(sqlite_engine):
    from app.semantic.executor import execute_query

    result = execute_query(
        QueryRequest(
            report="channel_summary",
            metrics=["cost", "leads", "cpl"],
            dimensions=["channel"],
            order_by="cost desc",
        ),
        role="analyst",
    )
    rows = result["rows"]
    assert [row["channel"] for row in rows] == ["douyin", "kuaishou"]
    douyin = rows[0]
    assert douyin["cost"] == 2200.0 and douyin["leads"] == 50
    assert round(douyin["cpl"], 2) == 44.0


def test_execute_query_date_filter(sqlite_engine):
    from app.semantic.executor import execute_query

    result = execute_query(
        QueryRequest(
            report="daily_trend",
            dimensions=["stat_date"],
            metrics=["cost"],
            date_start="2026-12-02",
            date_end="2026-12-02",
        )
    )
    assert len(result["rows"]) == 1 and result["rows"][0]["cost"] == 1200.0


def test_executor_refuses_root_account(sqlite_engine, monkeypatch):
    """数仓收口：只读账号配成 root 时，执行前直接拒绝。"""
    monkeypatch.setattr(get_settings(), "mysql_user_ro", "root")
    db.reset_engines()
    from app.semantic.executor import execute_query

    with pytest.raises(RuntimeError, match="绝不允许使用 root"):
        execute_query(QueryRequest(report="channel_summary", metrics=["cost"]))


def test_get_read_engine_guard(monkeypatch):
    monkeypatch.setattr(get_settings(), "mysql_user_ro", "root")
    db.reset_engines()
    with pytest.raises(RuntimeError, match="最小权限"):
        db.get_read_engine()
    db.reset_engines()
