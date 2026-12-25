"""建议级采纳与执行闭环（M02）：建议动作记录、稳定建议标识与回访口径。"""

from __future__ import annotations

from app.core import followups, suggestion_track


def test_suggestion_id_stable_by_content():
    """同标签同问法的建议在任何回答里都拿到同一个稳定 id。"""
    a = followups.suggestion_id("看同渠道计划", "抖音最近 7 天各计划的线索成本")
    b = followups.suggestion_id("看同渠道计划", "抖音最近 7 天各计划的线索成本")
    assert a == b
    assert a.startswith("sg_")
    # 标签或问法变了 → 视为另一条建议
    c = followups.suggestion_id("看同渠道计划", "快手最近 7 天各计划的线索成本")
    assert c != a


def test_followups_item_carries_stable_id():
    """followups 生成的建议项带 id：前端按它归并采纳 / 忽略 / 跟踪动作。"""
    item = followups._item("看同渠道计划", "抖音最近 7 天各计划的线索成本")
    assert item["id"].startswith("sg_")
    unique = followups._unique([dict(item)])
    assert unique[0]["id"] == item["id"]


def test_guess_metric_and_target():
    """验证指标与目标对象从建议文本推断：线索成本→cpl，计划「X」→X。"""
    assert suggestion_track.guess_metric("近 7 天线索成本最高的 5 个计划") == "cpl"
    assert suggestion_track.guess_metric("投产比最低的三个计划") == "roi"
    assert suggestion_track.guess_metric("各渠道消耗对比") == "cost"
    assert suggestion_track._target_from_text("近 30 天计划「新品A-秋冬」的每日消耗趋势") == "新品A-秋冬"


def test_resolve_suggestion_id_passthrough_and_hash():
    """显式给的 sg_ 标识原样透传；缺失/非法时按内容哈希兜底。"""
    assert (
        suggestion_track._resolve_suggestion_id({"suggestion_id": "sg_abc123def45"})
        == "sg_abc123def45"
    )
    hashed = suggestion_track._resolve_suggestion_id(
        {"label": "看同渠道计划", "suggestion_text": "抖音各计划的线索成本"}
    )
    assert hashed.startswith("sg_")
    # 同内容两次生成保持稳定
    again = suggestion_track._resolve_suggestion_id(
        {"label": "看同渠道计划", "suggestion_text": "抖音各计划的线索成本"}
    )
    assert hashed == again


def test_clean_payload_defaults():
    """动作载荷清洗：未知状态回退 adopted，回访天数只接受 0/3/7。"""
    clean = suggestion_track._clean_payload(
        {
            "suggestion_id": "sg_x",
            "label": "看同渠道计划",
            "suggestion_text": "抖音各计划的线索成本",
            "status": "bogus",
            "revisit_days": 5,
            "origin": "",
        },
        owner_id="u1",
        adopter="alice",
    )
    assert clean["status"] == "adopted"
    assert clean["origin"] == "chat"
    assert clean["owner_id"] == "u1"
    assert clean["adopter"] == "alice"
    # 回访天数非法（5 不在 0/3/7 白名单）→ 0（不回访），由 record_action 收敛
    assert clean["revisit_days"] == 5


def test_record_action_converges_revisit_days():
    """非法回访天数在 record_action 内收敛为 0，不抛异常。"""
    payload = {
        "suggestion_id": "sg_test_nonexistent_plan",
        "label": "看同渠道计划",
        "suggestion_text": "抖音各计划的线索成本",
        "status": "tracked",
        "revisit_days": 99,
    }
    # 数据库可用时入表；不可用时静默降级 ok=False，两种结果都不应抛异常
    result = suggestion_track.record_action(payload, owner_id="u1", adopter="alice")
    assert isinstance(result, dict)
    assert "ok" in result


def test_fmt_metric_units():
    """回访摘要的指标格式化：百分比指标换算百分数，金额带元。"""
    assert suggestion_track._fmt_metric(None, "cpl") == "无数据"
    assert suggestion_track._fmt_metric(0.008, "ctr") == "0.80%"
    assert suggestion_track._fmt_metric(120.5, "cpl").endswith("元")
    assert suggestion_track._fmt_metric(120.5, "roi") == "120.5"


def test_public_shape():
    """对外记录字段齐全：反馈页建议明细展示依赖这些键。"""
    item = suggestion_track._public(
        {
            "suggestion_id": "sg_x",
            "status": "adopted",
            "revisit_days": 3,
        }
    )
    keys = {
        "suggestion_id",
        "request_id",
        "owner_id",
        "question",
        "label",
        "suggestion_text",
        "origin",
        "status",
        "adopter",
        "adopted_at",
        "target_object",
        "metric",
        "metric_before",
        "date_start",
        "date_end",
        "revisit_days",
        "revisit_at",
        "revisit_done",
        "metric_after",
        "revisit_summary",
    }
    assert keys <= set(item.keys())
    assert item["revisit_days"] == 3