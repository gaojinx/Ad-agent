import math
from types import SimpleNamespace

from app.core import meta_store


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
