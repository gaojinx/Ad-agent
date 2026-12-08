from app.core import meta_store


def test_search_meta_injects_all_tables(monkeypatch):
    monkeypatch.setattr(meta_store, "_rows_from_db", lambda engine=None: None)
    monkeypatch.setattr(meta_store.embedder, "encode", lambda texts: None)

    context, mode = meta_store.search_meta("最近7天各渠道的消耗和线索成本", top_k=6)

    joined = "\n".join(context)
    for table in ("ad_stat", "ad_plan", "ad_creative", "ad_metric_meta"):
        assert table in joined
    assert mode == "keyword"
