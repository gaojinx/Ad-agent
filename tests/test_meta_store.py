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
