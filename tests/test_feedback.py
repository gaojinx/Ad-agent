"""建议反馈闭环测试：建议抽取、正/负例回流、接口落库。"""

from fastapi.testclient import TestClient

from app.core import feedback
from app.main import app


def test_extract_suggestions_from_report():
    report = "**回答**\n某结论。\n\n**建议**\n- 收缩预算并分散时段\n- 排查落地页链路\n\n**环比**\n无关行"
    assert feedback.extract_suggestions(report) == [
        "收缩预算并分散时段",
        "排查落地页链路",
    ]


def test_extract_suggestions_empty_report():
    assert feedback.extract_suggestions("") == []
    assert feedback.extract_suggestions("**回答**\n没有建议段") == []


def test_prompt_sections_build_good_and_bad(monkeypatch):
    monkeypatch.setattr(
        feedback,
        "_fetch",
        lambda rating, limit: [
            {
                "question": "上周线索成本异常怎么处理",
                "suggestions": ["收缩预算，观察 3 天"]
                if rating == "good"
                else ["建议保持观察即可"],
                "reason": "",
            }
        ],
    )
    good, bad = feedback.prompt_sections("最近线索成本异常的计划")
    assert "收缩预算，观察 3 天" in good
    assert "不要照抄" in good
    assert "建议保持观察即可" in bad
    assert "雷同" in bad


def test_prompt_sections_empty_when_no_feedback(monkeypatch):
    monkeypatch.setattr(feedback, "_fetch", lambda rating, limit: [])
    good, bad = feedback.prompt_sections("任意问题")
    assert good == "" and bad == ""


def test_select_examples_prefers_relevant_question(monkeypatch):
    monkeypatch.setattr(
        feedback,
        "_fetch",
        lambda rating, limit: [
            {"question": "快手点击率偏低", "suggestions": ["更换快手素材封面"], "reason": ""},
            {"question": "抖音投产比下滑", "suggestions": ["收缩抖音预算"], "reason": ""},
        ],
    )
    examples = feedback.select_examples("快手点击率怎么提升")
    assert examples and "快手" in examples[0]


def test_feedback_endpoint(monkeypatch):
    client = TestClient(app)
    captured: dict = {}

    def fake_save(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(feedback, "save_feedback", fake_save)
    resp = client.post(
        "/feedback",
        json={
            "request_id": "req-1",
            "question": "上周各计划消耗",
            "report": "**建议**\n- 保持投放节奏",
            "rating": "good",
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "recorded_suggestions": 1}
    assert captured["rating"] == "good"
    assert captured["suggestions"] == ["保持投放节奏"]


def test_feedback_endpoint_rejects_bad_rating():
    client = TestClient(app)
    resp = client.post("/feedback", json={"rating": "meh"})
    assert resp.status_code == 422


def test_clean_preview_strips_markdown_noise():
    answer = "**回答**\n\n---\n报表整体 ROI 1.12。\n\n**建议**\n- 收缩预算"
    preview = feedback._clean_preview(answer)
    assert preview.startswith("报表整体 ROI 1.12。")
    assert "**" not in preview and "---" not in preview
    assert len(feedback._clean_preview("长" * 400)) == 120


def test_feedback_records_endpoint(monkeypatch):
    client = TestClient(app)
    payload = {
        "enabled": True,
        "total": 2,
        "good": 1,
        "bad": 1,
        "items": [],
        "has_more": False,
    }
    captured: dict = {}

    def fake_list(**kwargs):
        captured.update(kwargs)
        return payload

    monkeypatch.setattr(feedback, "list_records", fake_list)
    resp = client.get("/feedback/records", params={"rating": "bad", "limit": 5, "offset": 0})
    assert resp.status_code == 200
    assert resp.json() == payload
    assert captured == {"rating": "bad", "limit": 5, "offset": 0, "keyword": ""}


def test_feedback_records_supports_trace_search(monkeypatch):
    """追踪码检索参数要透传到 list_records，方便开发按追踪码定位反馈。"""
    client = TestClient(app)
    captured: dict = {}

    def fake_list(**kwargs):
        captured.update(kwargs)
        return {"enabled": True, "total": 1, "good": 0, "bad": 1, "items": [], "has_more": False}

    monkeypatch.setattr(feedback, "list_records", fake_list)
    resp = client.get("/feedback/records", params={"q": "ab12cd34ef56", "limit": 20, "offset": 0})
    assert resp.status_code == 200
    assert captured["keyword"] == "ab12cd34ef56"


def test_feedback_records_rejects_bad_limit():
    client = TestClient(app)
    assert client.get("/feedback/records", params={"limit": 0}).status_code == 422
    assert client.get("/feedback/records", params={"limit": 101}).status_code == 422


def test_delete_feedback_record(monkeypatch):
    client = TestClient(app)
    monkeypatch.setattr(feedback, "delete_record", lambda record_id: record_id == 7)
    ok = client.delete("/feedback/records/7")
    assert ok.status_code == 200
    assert ok.json() == {"ok": True, "id": 7}
    assert client.delete("/feedback/records/9").status_code == 404


def test_clear_feedback_records(monkeypatch):
    client = TestClient(app)
    captured: dict = {}

    def fake_clear(rating):
        captured["rating"] = rating
        return 3

    monkeypatch.setattr(feedback, "clear_records", fake_clear)
    resp = client.delete("/feedback/records", params={"rating": "bad"})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "deleted": 3}
    assert captured["rating"] == "bad"
    assert client.delete("/feedback/records", params={"rating": "meh"}).status_code == 400
    assert client.delete("/feedback/records").status_code == 422
