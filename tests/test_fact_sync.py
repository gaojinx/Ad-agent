"""导入数据并入分析主表：平台映射、模拟源照常并入、计划ID稳定。"""

from app.core import fact_sync


def test_channel_mapping_covers_import_platforms():
    assert fact_sync.channel_for("哔哩哔哩") == "bilibili"
    assert fact_sync.channel_for("巨量引擎") == "douyin"
    assert fact_sync.channel_for("小红书") == "xiaohongshu"
    # 映射不到的平台要给一个可落库的短码，不能留空
    assert fact_sync.channel_for("知乎") == "unknown"


def test_simulated_platform_is_no_longer_skipped():
    # 内置 mock 数据源同步后必须进入 ad_stat，不能再被平台名里的「模拟」拦掉
    assert not hasattr(fact_sync, "should_skip")


def test_invalidate_analysis_caches_clears_date_caches(monkeypatch):
    from app.core import coverage, freshness

    coverage._cache["douyin"] = (9e18, None, None)
    freshness._cache["at"] = 9e18
    freshness._cache["value"] = None
    fact_sync.invalidate_analysis_caches()
    assert "douyin" not in coverage._cache
    assert freshness._cache["at"] == 0.0


def test_plan_id_is_stable_for_same_plan_name():
    # 每日重复导入同一计划必须落到同一个 plan_id，否则会越导越多计划
    first = fact_sync._stable_plan_id("douyin", "春季新品爆量计划")
    second = fact_sync._stable_plan_id("douyin", "春季新品爆量计划")
    other = fact_sync._stable_plan_id("douyin", "本地生活探店")
    assert first == second
    assert first != other
    assert first >= 900_000_000
