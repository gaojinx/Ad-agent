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


def test_select_examples_prefers_adopted_and_better(monkeypatch):
    """照做后变好的建议优先，照做后变差的直接剔除。"""
    entries = [
        {"question": "抖音投产比下滑", "suggestions": ["抖音预算减半，观察 3 天"],
         "reason": "", "advice_quality": "", "adopted": "yes", "outcome": "better"},
        {"question": "抖音投产比下滑", "suggestions": ["抖音全量停投"],
         "reason": "", "advice_quality": "", "adopted": "yes", "outcome": "worse"},
        {"question": "抖音", "suggestions": ["提高出价抢量"],
         "reason": "", "advice_quality": "vague", "adopted": "", "outcome": ""},
    ]
    monkeypatch.setattr(feedback, "_fetch", lambda rating, limit: entries)
    examples = feedback.select_examples("抖音投产比偏低怎么调")
    assert examples[0] == "抖音预算减半，观察 3 天"
    assert "抖音全量停投" not in examples


def test_prompt_sections_include_harmful_advice(monkeypatch):
    """照做后变差的建议要进负例段，防止同类方向被继续推荐。"""
    entries = [
        {"question": "线索成本高", "suggestions": ["直接全量关停"], "reason": "",
         "advice_quality": "", "adopted": "yes", "outcome": "worse"},
    ]
    monkeypatch.setattr(feedback, "_fetch", lambda rating, limit: entries)
    good, bad = feedback.prompt_sections("线索成本高怎么调")
    assert good == ""
    assert "直接全量关停" in bad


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


def test_update_feedback_record(monkeypatch):
    """逐条标注：建议质量 / 是否照做 / 效果，成功后回带最新统计。"""
    client = TestClient(app)
    captured: dict = {}

    def fake_update(record_id, **kwargs):
        captured["record_id"] = record_id
        captured.update(kwargs)
        return record_id == 7

    monkeypatch.setattr(feedback, "update_record", fake_update)
    monkeypatch.setattr(
        feedback,
        "stats",
        lambda: {"enabled": True, "good": 1, "bad": 0, "advice_total": 1, "actionable": 1,
                 "vague": 0, "irrelevant": 0, "actionable_rate": 1.0, "adopted": 0, "better": 0},
    )
    resp = client.patch("/feedback/records/7", json={"advice_quality": "actionable"})
    assert resp.status_code == 200
    assert resp.json()["actionable_rate"] == 1.0
    assert captured == {"record_id": 7, "advice_quality": "actionable", "adopted": None, "outcome": None}

    assert client.patch("/feedback/records/9", json={"advice_quality": "actionable"}).status_code == 404


def test_update_feedback_record_rejects_unknown_value(monkeypatch):
    client = TestClient(app)

    def fake_update(record_id, **kwargs):
        raise ValueError("advice_quality 取值非法：meh")

    monkeypatch.setattr(feedback, "update_record", fake_update)
    resp = client.patch("/feedback/records/7", json={"advice_quality": "meh"})
    assert resp.status_code == 400
    assert "取值非法" in resp.json()["detail"]


def test_update_record_validates_values(monkeypatch):
    monkeypatch.setattr(feedback, "_ensure_table", lambda: True)
    try:
        feedback.update_record(1, advice_quality="meh")
    except ValueError:
        pass
    else:  # pragma: no cover - 校验必须拦住非法标注
        raise AssertionError("非法标注应抛 ValueError")


def test_negatives_prefer_flagged_suggestions(monkeypatch):
    """被标注「太空泛」的点踩建议要排在负例前面，提示词才真正避开同类表述。"""
    entries = [
        {"question": "a", "suggestions": ["普通负例"], "reason": "", "advice_quality": ""},
        {"question": "b", "suggestions": ["太空泛的负例"], "reason": "", "advice_quality": "vague"},
    ]
    monkeypatch.setattr(feedback, "_fetch", lambda rating, limit: entries)
    negatives = feedback.recent_negatives()
    assert negatives[0] == "太空泛的负例"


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

def test_feedback_endpoint_accepts_long_report(monkeypatch):
    """长回答（>8000 字符）点踩/点赞不能被 422 拦掉，否则前端静默丢反馈。"""
    client = TestClient(app)
    captured: dict = {}

    def fake_save(**kwargs):
        captured.update(kwargs)
        return True

    monkeypatch.setattr(feedback, "save_feedback", fake_save)
    resp = client.post(
        "/feedback",
        json={"rating": "bad", "question": "测试" * 300, "report": "长回答" * 4000, "reason": "太长"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert captured["rating"] == "bad"


def test_list_records_includes_owner_info(monkeypatch):
    """设置页反馈记录要带上提交用户的用户名与角色，方便定位是谁点的踩。"""
    row = {
        "id": 1,
        "request_id": "req-owner",
        "owner_id": "u1",
        "question": "测试问题",
        "answer": "测试回答",
        "suggestions": "[]",
        "rating": "bad",
        "reason": "不准确",
        "advice_quality": "",
        "adopted": "",
        "outcome": "",
        "created_at": None,
    }

    class _Result:
        def mappings(self):
            return self

        def all(self):
            return [row]

    class _Conn:
        def execute(self, *args, **kwargs):
            return _Result()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Eng:
        def connect(self):
            return _Conn()

    monkeypatch.setattr(feedback, "_ensure_table", lambda: True)
    monkeypatch.setattr(feedback, "stats", lambda: {"enabled": True, "good": 0, "bad": 1})
    monkeypatch.setattr(feedback.db, "get_read_engine", lambda: _Eng())

    from app.core import auth

    class _User:
        id = "u1"
        username = "alice"
        role = "user"

    monkeypatch.setattr(auth, "list_users", lambda: [_User()])
    out = feedback.list_records("bad", 5, 0, "")
    assert out["items"][0]["owner_id"] == "u1"
    assert out["items"][0]["owner_name"] == "alice"
    assert out["items"][0]["owner_role"] == "user"
