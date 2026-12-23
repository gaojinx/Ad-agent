"""素材投放效果分析测试：创意检索/单创意效果/总览四象限/高效特征/创意绑定。"""

from app.core import material_analysis, material_performance

ANCHOR = "2026-12-08"

# creative_id -> (cost, impression, click, leads, conversion, revenue) 当前窗口
STAT_ROWS = [
    {"creative_id": 101, "cost": 2000.0, "impression": 100000, "click": 3000,
     "leads": 40, "conversion": 60, "revenue": 6000.0},   # roi 3.0, cpl 50 → 高效
    {"creative_id": 102, "cost": 1500.0, "impression": 50000, "click": 400,
     "leads": 5, "conversion": 8, "revenue": 900.0},      # roi 0.6, cpl 300 → 低效+异常
    {"creative_id": 103, "cost": 50.0, "impression": 5000, "click": 100,
     "leads": 2, "conversion": 1, "revenue": 100.0},      # 消耗不足门槛，不进榜
]

CREATIVE_META = {
    101: {"creative_id": 101, "title": "口播-痛点开场", "video_type": "口播", "duration_sec": 18},
    102: {"creative_id": 102, "title": "剧情-反转结尾", "video_type": "剧情", "duration_sec": 32},
    103: {"creative_id": 103, "title": "图文-促销轮播", "video_type": "图文", "duration_sec": 15},
}

TREND_ROWS = [
    {"date": "2026-12-07", "cost": 1000.0, "impression": 50000, "click": 1500,
     "leads": 20, "conversion": 30, "revenue": 3000.0},
    {"date": "2026-12-08", "cost": 1000.0, "impression": 50000, "click": 1500,
     "leads": 20, "conversion": 30, "revenue": 3000.0},
]


def _fake_db(monkeypatch, previous_rows=None):
    """按 SQL 形状分发假数据，覆盖锚点/聚合/趋势/创意元信息四类查询。"""
    previous = previous_rows or []

    def fake_execute_select(sql, max_rows=None):
        text = sql.lower()
        if "max(stat_date)" in text:
            return ["anchor"], [{"anchor": ANCHOR}]
        if "date_format(stat_date" in text:
            return ["date"], list(TREND_ROWS)
        if "from ad_stat" in text and "group by creative_id" in text:
            rows = STAT_ROWS if "'2026-12-02'" in sql or "2026-12-02" in text else (previous or STAT_ROWS)
            return ["creative_id"], list(rows)
        if "from ad_creative c left join" in text:
            rows = [
                {**meta, "recent_cost": next(
                    (row["cost"] for row in STAT_ROWS if row["creative_id"] == meta["creative_id"]), 0
                )}
                for meta in CREATIVE_META.values()
                # 带关键词时按「标题出现在 SQL 里」近似匹配（测试只覆盖空关键词与全名检索）
                if " like " not in text or meta["title"] in sql
            ]
            return ["creative_id"], rows
        if "from ad_creative" in text and "where creative_id" in text:
            creative_id = int(text.split("where creative_id =")[1].strip().split()[0])
            return ["creative_id"], [CREATIVE_META[creative_id]]
        if "from ad_creative" in text:
            return ["creative_id"], list(CREATIVE_META.values())
        return [], []

    monkeypatch.setattr(material_performance.db, "execute_select", fake_execute_select)


def test_creative_options_ranks_by_recent_cost(monkeypatch):
    _fake_db(monkeypatch)
    items = material_performance.creative_options("", limit=10)
    assert [item["creative_id"] for item in items] == [101, 102, 103]
    assert items[0]["in_flight"] is True
    assert items[0]["recent_cost"] == 2000.0


def test_creative_performance_math_delta_and_anomaly(monkeypatch):
    previous = [
        {"creative_id": 102, "cost": 500.0, "impression": 20000, "click": 200,
         "leads": 10, "conversion": 4, "revenue": 1500.0},
    ]
    _fake_db(monkeypatch, previous_rows=previous)
    result = material_performance.creative_performance(102, days=7)
    assert result["ok"] is True
    assert result["creative"]["title"] == "剧情-反转结尾"
    current = result["current"]
    assert current["cost"] == 1500.0
    assert current["cpl"] == 300.0
    assert current["roi"] == 0.6
    assert current["ctr"] == 0.008
    assert current["cpm"] == 30.0
    # 环比：消耗 1500 vs 500 → +200%
    assert result["deltas"]["cost"] == 200.0
    # cpl 300 超过 yaml 阈值 120，应触发阈值异常
    assert any(item["metric"] == "cpl" for item in result["anomalies"])
    assert len(result["trend"]) == 2


def test_overview_ranking_and_quadrants(monkeypatch):
    _fake_db(monkeypatch)
    fake_linked = {
        101: {"id": "u_aaa", "name": "口播成片.mp4", "score": 82, "grade": "A",
              "thumbnail_url": "/materials/u_aaa/frames/thumb"},
        102: {"id": "u_bbb", "name": "剧情成片.mp4", "score": 45, "grade": "C",
              "thumbnail_url": ""},
    }
    monkeypatch.setattr(material_performance, "_linked_materials", lambda: fake_linked)
    result = material_performance.overview(days=7)
    # 门槛过滤：103（消耗 50 < 100）不进 ranked
    ranked_ids = {item["creative_id"] for item in result["top"] + result["bottom"]}
    assert 103 not in ranked_ids
    assert result["top"][0]["creative_id"] == 101
    assert result["top"][0]["score"] == 82
    # 四象限：101 高质高效；102 低质低效
    assert result["quadrants"]["high_quality_high_roi"]["count"] == 1
    assert result["quadrants"]["low_quality_low_roi"]["count"] == 1
    assert result["quadrants"]["high_quality_high_roi"]["items"][0]["creative_id"] == 101
    assert result["summary"]["linked"] == 2


def test_winning_patterns_brief(monkeypatch):
    _fake_db(monkeypatch)
    monkeypatch.setattr(material_performance, "_linked_materials", lambda: {})
    monkeypatch.setattr(material_analysis, "_resolve_material", lambda _mid: None)
    result = material_performance.winning_patterns(days=7, top_n=2)
    assert result["ok"] is True
    assert result["tops"][0]["creative_id"] == 101
    patterns = result["patterns"]
    assert patterns["video_types"]["口播"] == 1
    assert patterns["creative_duration_median"] == 25.0
    assert "口播" in result["brief"]
    assert "分镜" in result["brief"]


def test_winning_patterns_empty_window(monkeypatch):
    def empty(sql, max_rows=None):
        if "max(stat_date)" in sql.lower():
            return ["anchor"], [{"anchor": ANCHOR}]
        if "from ad_stat" in sql.lower():
            return ["creative_id"], []
        if "from ad_creative" in sql.lower():
            return ["creative_id"], list(CREATIVE_META.values())
        return [], []

    monkeypatch.setattr(material_performance.db, "execute_select", empty)
    result = material_performance.winning_patterns(days=7)
    assert result["ok"] is False
    assert result["brief"] == ""


def test_creative_binding_roundtrip(tmp_path, monkeypatch):
    root = tmp_path / "materials"
    root.mkdir()
    monkeypatch.setattr(material_analysis, "MATERIAL_ROOT", root)
    monkeypatch.setattr(material_analysis, "BINDINGS_FILE", root / "creative_bindings.json")
    assert material_analysis.get_creative_binding("u_x1") is None
    binding = material_analysis.set_creative_binding("u_x1", 101, title="口播-痛点开场")
    assert binding["creative_id"] == 101
    assert material_analysis.get_creative_binding("u_x1")["title"] == "口播-痛点开场"
    # 解绑
    assert material_analysis.set_creative_binding("u_x1", None) is None
    assert material_analysis.get_creative_binding("u_x1") is None


def test_save_winning_patterns_knowledge_overwrites(tmp_path, monkeypatch):
    """高效素材共性沉淀：写入知识库、关键词可路由、重复沉淀覆盖更新。"""
    from app.core import knowledge

    _fake_db(monkeypatch)
    monkeypatch.setattr(material_performance, "_linked_materials", lambda: {})
    monkeypatch.setattr(material_analysis, "_resolve_material", lambda _mid: None)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", tmp_path / "knowledge")
    monkeypatch.setattr(knowledge, "PENDING_DIR", tmp_path / "knowledge" / "_pending")
    knowledge.reload_knowledge()

    result = material_performance.save_winning_patterns_knowledge(days=7, top_n=2)
    assert result["ok"] is True
    assert result["name"] == "auto_material_winning_patterns"
    docs = knowledge.load_knowledge()
    doc = next(d for d in docs if d.name == "auto_material_winning_patterns")
    assert "高效素材共性" in doc.title
    assert "投流素材共性" in doc.keywords
    # 注入需求（brief）与 TOP 明细都进了正文
    assert "按以上节奏生成" in doc.body
    assert "| 1 | 口播-痛点开场 |" in doc.body

    # 重复沉淀：覆盖更新同一条目，不堆积历史版本
    again = material_performance.save_winning_patterns_knowledge(days=7, top_n=2)
    assert again["ok"] is True
    names = [d.name for d in knowledge.load_knowledge()]
    assert names.count("auto_material_winning_patterns") == 1


def test_save_winning_patterns_knowledge_without_data(monkeypatch):
    """窗口内无满足门槛的创意时沉淀失败并给出原因，不写知识。"""

    def empty(sql, max_rows=None):
        if "max(stat_date)" in sql.lower():
            return ["anchor"], [{"anchor": ANCHOR}]
        if "from ad_stat" in sql.lower():
            return ["creative_id"], []
        if "from ad_creative" in sql.lower():
            return ["creative_id"], list(CREATIVE_META.values())
        return [], []

    monkeypatch.setattr(material_performance.db, "execute_select", empty)
    result = material_performance.save_winning_patterns_knowledge(days=7, top_n=8)
    assert result["ok"] is False
    assert result["reason"]
