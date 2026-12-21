import json
import math
from types import SimpleNamespace

from app.core import meta_store, nodes


def _fake_settings(**overrides):
    values = {
        "embedding_enabled": True,
        "embedding_model": "unused",
        "embedding_api_base_url": "",
        "embedding_api_key": "",
        "embedding_api_model": "",
        "embedding_api_timeout_sec": 5,
        "meta_top_k": 6,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class _FakeEmbeddings:
    def __init__(self, vectors=None, error=""):
        self.vectors = vectors or [[0.1, 0.2], [0.3, 0.4]]
        self.error = error

    def create(self, model, input):
        if self.error:
            raise RuntimeError(self.error)
        return SimpleNamespace(
            data=[
                SimpleNamespace(index=index, embedding=vector)
                for index, vector in enumerate(self.vectors[: len(input)])
            ]
        )


class _FakeClient:
    def __init__(self, embeddings):
        self.embeddings = embeddings


def test_search_meta_injects_all_tables(monkeypatch):
    monkeypatch.setattr(meta_store, "_rows_from_db", lambda engine=None: None)
    monkeypatch.setattr(meta_store.embedder, "encode", lambda texts: None)

    context, mode = meta_store.search_meta("最近7天各渠道的消耗和线索成本", top_k=6)

    joined = "\n".join(context)
    for table in ("ad_stat", "ad_plan", "ad_creative", "ad_metric_meta"):
        assert table in joined
    assert mode == "keyword"


def test_import_aliases_have_chinese_labels():
    columns = [
        "stat_date",
        "account_name",
        "customer_name",
        "impression",
        "click",
        "cost",
        "ctr",
        "cpm",
        "cpc",
        "revenue",
        "play_cnt",
        "interact_cnt",
        "interaction",
        "fans_cnt",
        "fans_add",
        "fans_gain",
        "app_cost",
        "play_cost",
        "play_interaction_count",
        "comment_click_rate",
        "live_reservation_cost",
    ]
    meta = {item["key"]: item for item in meta_store.build_column_meta(columns)}

    assert meta["account_name"]["label"] == "账号名称"
    assert meta["customer_name"]["label"] == "客户名称"
    assert meta["cpc"]["label"] == "单次点击成本"
    assert meta["cpc"]["type"] == "currency"
    assert meta["play_cnt"]["label"] == "播放量"
    assert meta["play_cnt"]["type"] == "number"
    assert meta["interact_cnt"]["label"] == "互动量"
    assert meta["interaction"]["label"] == "互动量"
    assert meta["fans_cnt"]["label"] == "涨粉数"
    assert meta["fans_add"]["label"] == "涨粉数"
    assert meta["fans_gain"]["label"] == "涨粉数"
    assert meta["app_cost"]["label"] == "应用唤起成本"
    assert meta["play_interaction_count"]["label"] == "播放互动量"
    assert meta["comment_click_rate"]["label"] == "评论点击率"
    assert meta["live_reservation_cost"]["label"] == "直播间预约成本"


def _overview_rows():
    return [
        {
            "meta_type": "table",
            "meta_key": "ad_stat",
            "display_name": "投放日统计事实表",
            "definition": "核心事实表",
            "table_name": "ad_stat",
            "embedding": None,
        },
        {
            "meta_type": "table",
            "meta_key": "imp_old",
            "display_name": "巨量引擎周报",
            "definition": "旧导入表",
            "table_name": "imp_old",
            "imported_at": "2026-12-10 14:21:46",
            "source_file": "old.csv",
            "imported_row_count": 21,
            "embedding": None,
        },
        {
            "meta_type": "table",
            "meta_key": "imp_new",
            "display_name": "仪表盘-三连历史投放数据_20261208~20261209",
            "definition": "最新导入表",
            "table_name": "imp_new",
            "imported_at": "2026-12-10 16:26:57",
            "source_file": "new.xlsx",
            "imported_row_count": 75,
            "embedding": None,
        },
    ]


def test_overview_matches_brand_table_not_latest(monkeypatch):
    monkeypatch.setattr(meta_store, "_rows_from_db", lambda engine=None: _overview_rows())
    monkeypatch.setattr(meta_store.embedder, "encode", lambda texts: None)

    context, _mode = meta_store.search_meta("查一下巨量的数据情况", top_k=6)

    joined = "\n".join(context)
    assert "名称匹配" in joined
    assert "[表] imp_old" in joined
    # 三连表虽然更新，但不能被当成“巨量”数据
    assert "[表] imp_new" not in joined


def test_overview_without_brand_uses_latest(monkeypatch):
    monkeypatch.setattr(meta_store, "_rows_from_db", lambda engine=None: _overview_rows())
    monkeypatch.setattr(meta_store.embedder, "encode", lambda texts: None)

    context, _mode = meta_store.search_meta("查一下数据情况", top_k=6)

    joined = "\n".join(context)
    assert "[表] imp_new" in joined
    assert "[表] imp_old" not in joined


def test_extract_brand_subject_and_overview():
    assert meta_store.extract_subject_terms("查一下鱼跃这个品牌的数据") == ["鱼跃"]
    assert meta_store.extract_subject_terms("给鱼跃品牌的账号分类") == ["鱼跃"]
    assert meta_store.extract_subject_terms("品牌鱼跃的数据") == ["鱼跃"]
    # 不写“品牌”二字、换任意名称也能抽出候选实体
    assert meta_store.extract_subject_terms("查一下鱼跃的数据") == ["鱼跃"]
    assert meta_store.extract_subject_terms("查一下鱼跃这个牌子的消耗") == ["鱼跃"]
    assert meta_store.extract_subject_terms("查一下小米这家公司的数据") == ["小米"]
    assert meta_store.extract_subject_terms("查一下华为的数据") == ["华为"]
    assert meta_store.extract_subject_terms("华为的投放数据怎么样") == ["华为"]
    assert meta_store.extract_subject_terms("帮我看看小米最近7天消耗") == ["小米"]
    assert meta_store.extract_subject_terms("鱼跃近7天消耗和成交") == ["鱼跃"]
    assert meta_store.extract_subject_terms("高途最近7天的消耗、成交和线索") == ["高途"]
    assert meta_store.extract_subject_terms("查一下2026年12月小米的数据") == ["小米"]
    assert meta_store.extract_subject_terms("查一下小米手机的数据") == ["小米手机"]
    assert meta_store.extract_subject_terms("小米怎么样") == ["小米"]
    assert meta_store.extract_subject_terms("那华为呢") == ["华为"]
    assert meta_store.extract_subject_terms("查一下华为和小米的数据") == ["华为", "小米"]
    # 泛数据问法/指标问法不能凭空造出品牌候选
    assert meta_store.extract_subject_terms("查一下最近7天的整体数据") == []
    assert meta_store.extract_subject_terms("查一下消耗最高的计划") == []
    assert meta_store.extract_subject_terms("最近7天各渠道消耗") == []
    assert meta_store.extract_subject_terms("查一下投放数据") == []
    assert meta_store.extract_subject_terms("查一下2026年12月的数据") == []
    assert meta_store.extract_subject_terms("分析一下这份数据") == []
    # 非投放域通用问题不能因为地名等片段出现在账号名里而误命中导入表
    assert meta_store.extract_subject_terms("今天杭州天气怎么样") == []
    assert meta_store.match_imported_table("今天杭州天气怎么样") is None
    assert meta_store.extract_subject_terms("查一下巨量的数据情况") == ["巨量"]
    assert meta_store._is_overview_question("查一下鱼跃这个品牌的数据") is True
    assert meta_store._is_overview_question("鱼跃品牌的消耗") is False


def test_subject_term_prefix_variants_and_like_escape():
    assert "小米" in meta_store._subject_term_variants("小米手机")
    assert meta_store._subject_term_variants("小米手机")[0] == "小米手机"
    assert meta_store._escape_like("50%_a!b") == "50!%!_a!!b"


def test_import_match_tokens_do_not_false_match_generic_question():
    args = (
        "哔哩哔哩投放数据",
        "imp_bilibili",
        "仪表盘-三连历史投放数据_20261208~20261209.xlsx",
    )
    assert meta_store.question_matches_table("查一下哔哩哔哩的数据", *args) is True
    assert meta_store.question_matches_table("三连最近7天消耗", *args) is True
    assert meta_store.question_matches_table("bilibili 的数据", *args) is True
    # “投放数据/年份数字/通用文件词”不能因为切片误命中任意导入表
    assert meta_store.question_matches_table("查一下投放数据", *args) is False
    assert meta_store.question_matches_table("查一下2026年12月的数据", *args) is False
    oe_args = (
        "巨量日报（模拟）",
        "imp_oe_daily2",
        "mock_oceanengine_2026-12-15_2026-12-20.csv",
    )
    assert meta_store.question_matches_table("巨量最近7天消耗", *oe_args) is True
    assert meta_store.question_matches_table("查一下投放数据", *oe_args) is False
    assert meta_store.question_matches_table("查一下mock的数据", *oe_args) is False


def test_imported_text_columns_skip_ids_and_numeric_columns():
    columns_json = json.dumps(
        [
            {"name": "stat_date", "original": "日期", "type": "DATE"},
            {"name": "account_id", "original": "账号id", "type": "BIGINT"},
            {"name": "city_id", "original": "城市编号", "type": "VARCHAR(16)"},
            {"name": "customer_name", "original": "客户名称", "type": "VARCHAR(37)"},
            {"name": "brand_name", "original": "品牌名称", "type": "VARCHAR(64)"},
            {"name": "col1", "original": "客户数", "type": "DOUBLE"},
            {"name": "col2", "original": "商品名称", "type": "VARCHAR(64)"},
        ],
        ensure_ascii=False,
    )
    columns = meta_store._imported_text_columns(columns_json)
    assert "customer_name" in columns
    assert "brand_name" in columns
    assert "col2" in columns
    assert "account_id" not in columns
    assert "city_id" not in columns
    assert "col1" not in columns
    assert "stat_date" not in columns


def test_match_imported_table_arbitrary_brand_and_brand_name_column(monkeypatch):
    rows = [
        {
            "table_name": "imp_other",
            "display_name": "其他投放数据",
            "source_file": "other.xlsx",
            "columns_json": json.dumps(
                [
                    {"name": "brand_name", "original": "品牌名称", "type": "VARCHAR(64)"},
                    {"name": "stat_date", "original": "日期", "type": "DATE"},
                ],
                ensure_ascii=False,
            ),
        }
    ]

    class _Result:
        def __init__(self, hit: bool):
            self.hit = hit

        def first(self):
            return ("x",) if self.hit else None

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params):
            sql = str(stmt)
            kw = str(params.get("kw") or "")
            return _Result("`imp_other`" in sql and "`brand_name`" in sql and "星云" in kw)

    class _Engine:
        def connect(self):
            return _Conn()

    monkeypatch.setattr(meta_store, "_imported_table_rows", lambda engine=None: rows)

    # 「星云手机」完整词未命中时，按前缀回退到「星云」并命中新表的 brand_name 列
    matched = meta_store.match_imported_table("查一下星云手机的数据", engine=_Engine())
    assert matched and matched["table_name"] == "imp_other"
    assert meta_store.should_use_imported_range("查一下星云手机的数据", engine=_Engine()) is True


def test_imported_range_triggered_for_entity_question_without_overview_word(monkeypatch):
    rows = [
        {
            "table_name": "imp_bilibili",
            "display_name": "哔哩哔哩投放数据",
            "source_file": "历史投放.xlsx",
        }
    ]
    monkeypatch.setattr(meta_store, "_imported_table_rows", lambda engine=None: rows)
    monkeypatch.setattr(
        meta_store,
        "_find_subject_matched_row",
        lambda q, c, engine=None: c[0] if meta_store.extract_subject_terms(q) else None,
    )

    assert meta_store.match_imported_table("查一下小米的数据")["table_name"] == "imp_bilibili"
    assert meta_store.should_use_imported_range("查一下小米的数据") is True
    assert meta_store.should_use_imported_range("最近7天各渠道消耗") is False


def test_overview_matches_brand_entity_table_not_latest(monkeypatch):
    columns_json = json.dumps(
        [
            {"name": "stat_date", "original": "日期", "type": "DATE"},
            {"name": "customer_name", "original": "客户名称", "type": "VARCHAR(37)"},
            {"name": "account_name", "original": "账号名称", "type": "VARCHAR(42)"},
            {"name": "cost", "original": "三连投放总消耗", "type": "DOUBLE"},
        ],
        ensure_ascii=False,
    )
    rows = [
        _overview_rows()[0],
        {
            "meta_type": "table",
            "meta_key": "imp_bilibili",
            "display_name": "哔哩哔哩投放数据",
            "definition": "哔哩哔哩投放数据",
            "description": "哔哩哔哩投放数据：共 240 行。",
            "table_name": "imp_bilibili",
            "columns_json": columns_json,
            "imported_at": "2026-12-11 15:51:54",
            "source_file": "仪表盘-三连历史投放数据_20261208~20261209.xlsx",
            "imported_row_count": 240,
            "embedding": None,
        },
        {
            "meta_type": "table",
            "meta_key": "imp_oe_daily2",
            "display_name": "巨量日报（模拟）",
            "definition": "最新导入表",
            "description": "巨量日报（模拟）：共 130 行。",
            "table_name": "imp_oe_daily2",
            "imported_at": "2026-12-15 15:38:53",
            "source_file": "mock.csv",
            "imported_row_count": 130,
            "embedding": None,
        },
    ]
    monkeypatch.setattr(meta_store, "_rows_from_db", lambda engine=None: rows)
    monkeypatch.setattr(meta_store.embedder, "encode", lambda texts: None)
    monkeypatch.setattr(
        meta_store,
        "_find_subject_matched_row",
        lambda question, candidates, engine=None: next(
            (row for row in candidates if row.get("table_name") == "imp_bilibili"), None
        ),
    )

    context, _mode = meta_store.search_meta("查一下鱼跃这个品牌的数据", top_k=6)

    joined = "\n".join(context)
    assert "[表] imp_bilibili" in joined
    assert "[表] imp_oe_daily2" not in joined
    assert "命中导入表 imp_bilibili" in joined
    assert "customer_name" in joined and "客户名称" in joined
    assert "「鱼跃」" in joined
    assert "customer_name/account_name" in joined or "customer_name" in joined

    # 没有“品牌/数据情况”等词、只问「查一下鱼跃的数据」也要命中同一张表
    context2, _mode2 = meta_store.search_meta("查一下鱼跃的数据", top_k=6)
    joined2 = "\n".join(context2)
    assert "[表] imp_bilibili" in joined2
    assert "[表] imp_oe_daily2" not in joined2
    assert "命中导入表 imp_bilibili" in joined2


def test_imported_definition_adds_column_labels_and_brand_hint():
    definition = meta_store._imported_definition(
        {
            "description": "哔哩哔哩投放数据：共 240 行。",
            "columns_json": json.dumps(
                [
                    {"name": "customer_name", "original": "客户名称"},
                    {"name": "account_name", "original": "账号名称"},
                ],
                ensure_ascii=False,
            ),
        }
    )
    assert "customer_name（客户名称）" in definition
    assert "account_name（账号名称）" in definition
    assert "LIKE 模糊过滤" in definition


def test_english_metric_variants_are_canonicalized():
    assert nodes._canonical_column("fans_added") == "follower_gain"
    assert nodes._canonical_column("fans_gained") == "follower_gain"
    assert nodes._canonical_column("followers_count") == "follower_gain"
    assert nodes._canonical_column("play_cnt") == "play_count"
    assert nodes._canonical_column("interactions") == "interaction_count"

    meta = {
        item["key"]: item
        for item in meta_store.build_column_meta(["follower_gain", "play_count", "interaction_count"])
    }
    assert meta["follower_gain"]["label"] == "涨粉数"
    assert meta["play_count"]["label"] == "播放量"
    assert meta["interaction_count"]["label"] == "互动量"


def test_hash_vector_is_deterministic_and_normalized():
    first = meta_store._hash_text_vector("各计划消耗与线索成本")
    second = meta_store._hash_text_vector("各计划消耗与线索成本")

    assert first == second
    assert len(first) == meta_store._HASH_DIM
    assert math.isclose(math.sqrt(sum(item * item for item in first)), 1.0, rel_tol=1e-6)


def test_hash_vector_similar_text_scores_higher():
    left = meta_store._hash_text_vector("各计划消耗与线索成本")
    similar = meta_store._hash_text_vector("计划消耗和线索成本")
    unrelated = meta_store._hash_text_vector("今天杭州天气怎么样")

    assert meta_store._cosine(left, similar) > meta_store._cosine(left, unrelated)


def test_embedder_falls_back_to_hash_without_model(monkeypatch):
    monkeypatch.setattr(meta_store, "get_settings", lambda: _fake_settings())
    fake = meta_store.Embedder()
    fake._local_missing = True

    vectors = fake.encode(["线索成本", "点击率"])

    assert vectors is not None
    assert len(vectors) == 2
    assert vectors[0] != vectors[1]
    assert fake.status == "hashing"


def test_embedder_uses_api_when_configured(monkeypatch):
    monkeypatch.setattr(
        meta_store,
        "get_settings",
        lambda: _fake_settings(
            embedding_api_base_url="http://example.test/v1",
            embedding_api_key="key",
            embedding_api_model="bge-m3",
        ),
    )
    fake = meta_store.Embedder()
    fake._client = _FakeClient(_FakeEmbeddings())

    vectors = fake.encode(["消耗", "线索"])

    assert fake.status == "api"
    assert vectors == [[0.1, 0.2], [0.3, 0.4]]


def test_embedder_falls_back_when_api_fails(monkeypatch):
    monkeypatch.setattr(
        meta_store,
        "get_settings",
        lambda: _fake_settings(
            embedding_api_base_url="http://example.test/v1",
            embedding_api_key="key",
            embedding_api_model="bge-m3",
        ),
    )
    fake = meta_store.Embedder()
    fake._local_missing = True
    fake._client = _FakeClient(_FakeEmbeddings(error="boom"))

    vectors = fake.encode(["线索成本"])

    assert vectors is not None
    assert len(vectors[0]) == meta_store._HASH_DIM
    assert fake.status == "hashing"


def test_subject_extraction_strips_time_metric_and_question_noise():
    assert meta_store.extract_subject_terms("鱼跃这个品牌昨天消耗") == ["鱼跃"]
    assert meta_store.extract_subject_terms("鱼跃前几天消耗") == ["鱼跃"]
    assert meta_store.extract_subject_terms("鱼跃每天消耗趋势") == ["鱼跃"]
    assert meta_store.extract_subject_terms("鱼跃12/8-12/10消耗") == ["鱼跃"]
    assert meta_store.extract_subject_terms("鱼跃利润是多少") == ["鱼跃"]
    assert meta_store.extract_subject_terms("最近7天各品牌消耗") == []


def test_import_table_matching_prefers_full_name_and_handles_stopword_only_names(monkeypatch):
    rows = [
        {"table_name": "imp_data", "display_name": "手工周报", "source_file": "手工周报.csv"},
        {
            "table_name": "imp_oe_daily2",
            "display_name": "巨量日报（模拟）",
            "source_file": "mock_oceanengine_2026-12-15_2026-12-20.csv",
        },
        {"table_name": "imp_oceanengine_week", "display_name": "巨量引擎周报", "source_file": "oceanengine_week.csv"},
    ]
    monkeypatch.setattr(meta_store, "_imported_table_rows", lambda engine=None: rows)
    monkeypatch.setattr(meta_store, "_find_subject_matched_row", lambda question, candidates, engine=None: None)
    assert meta_store.match_imported_table("查一下巨量引擎周报的数据")["table_name"] == "imp_oceanengine_week"
    assert meta_store.match_imported_table("巨量日报今天消耗")["table_name"] == "imp_oe_daily2"
    assert meta_store.match_imported_table("查一下手工周报的数据")["table_name"] == "imp_data"
    assert meta_store.question_matches_table("手工周报的数据", "手工周报", "imp_data", "手工周报.csv") is True
    assert meta_store.question_matches_table("帮我写周报", "手工周报", "imp_data", "手工周报.csv") is False


def test_brand_dimension_question_picks_newest_table_with_brand_columns():
    brand_columns = json.dumps(
        [
            {"name": "stat_date", "original": "日期", "type": "DATE"},
            {"name": "customer_name", "original": "客户名称", "type": "VARCHAR(37)"},
            {"name": "cost", "original": "消耗", "type": "DOUBLE"},
        ],
        ensure_ascii=False,
    )
    plain_columns = json.dumps(
        [
            {"name": "stat_date", "original": "日期", "type": "DATE"},
            {"name": "plan_name", "original": "计划名称", "type": "VARCHAR(32)"},
            {"name": "cost", "original": "消耗", "type": "DOUBLE"},
        ],
        ensure_ascii=False,
    )
    rows = [
        {"table_name": "imp_new", "display_name": "最新计划表", "source_file": "new.csv", "columns_json": plain_columns},
        {"table_name": "imp_brand", "display_name": "品牌投放表", "source_file": "brand.xlsx", "columns_json": brand_columns},
    ]
    # 实体候选为空，不会触发数据库 LIKE；直接走泛品牌维度选表
    assert meta_store._dimension_matched_row("最近7天各品牌消耗", rows)["table_name"] == "imp_brand"
    assert meta_store._dimension_matched_row("品牌是什么意思", rows) is None
    assert meta_store._dimension_matched_row("最近7天各渠道消耗", rows) is None


def test_generic_question_context_defaults_to_ad_stat_not_latest_import(monkeypatch):
    rows = [
        {
            "table_name": "imp_data",
            "display_name": "手工周报",
            "imported_at": "2026-12-15 15:39:51",
            "imported_row_count": 21,
            "source_file": "手工周报.csv",
        },
        {
            "table_name": "imp_oe_daily2",
            "display_name": "巨量日报（模拟）",
            "imported_at": "2026-12-15 15:38:53",
            "imported_row_count": 130,
            "source_file": "mock.csv",
        },
    ]
    monkeypatch.setattr(meta_store, "_best_named_import_row", lambda question, imported: None)
    monkeypatch.setattr(meta_store, "_find_subject_matched_row", lambda question, imported, engine=None: None)
    monkeypatch.setattr(meta_store, "_dimension_matched_row", lambda question, imported: None)

    context = meta_store._imported_table_context(rows, "最近7天消耗是多少")

    assert "默认使用核心分析主表 ad_stat" in context
    assert "不要因为某张导入表是最新导入就默认改用它" in context
    assert "没有匹配时再使用最新导入表" not in context

    overview = meta_store._imported_table_context(rows, "帮我看下数据概况")
    assert "优先查询最新导入表 imp_data" in overview
