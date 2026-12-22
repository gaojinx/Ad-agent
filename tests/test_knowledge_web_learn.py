"""AI 外部学习：AI 凭自身知识推荐 GitHub 项目/文章链接，读取正文后沉淀知识并受周/月点击额度限制。"""

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app.core import knowledge, web_search
from app.core import knowledge_web_learn as kwl


def _state(monkeypatch, tmp_path: Path, name: str = "state.json") -> Path:
    path = tmp_path / name
    monkeypatch.setattr(kwl, "STATE_FILE", path)
    return path


@pytest.fixture(autouse=True)
def _model_available(monkeypatch):
    """默认模型可用；验证前置失败时再单独覆盖为不可用。"""
    monkeypatch.setattr(type(kwl.llm_client), "available", property(lambda self: True))
    yield
    knowledge.reload_knowledge()


def test_weekly_and_monthly_click_limits(tmp_path: Path, monkeypatch):
    state_path = _state(monkeypatch, tmp_path)
    t0 = datetime(2026, 12, 1, 10, 0)

    initial = kwl.status(t0)
    assert initial["can_learn"] is True
    assert initial["weekly_remaining"] == 1
    assert initial["monthly_remaining"] == 3

    kwl._consume_click(t0)

    blocked_week = kwl.status(t0 + timedelta(days=2))
    assert blocked_week["can_learn"] is False
    assert blocked_week["weekly_remaining"] == 0
    assert blocked_week["monthly_remaining"] == 2
    assert "每 7 天最多使用 1 次" in blocked_week["reason"]
    assert blocked_week["next_available_text"] == "2026-12-08 10:00"

    # 满 7 天后可再次点击（12/8、12/15 用掉本月第 2、3 次）
    t1 = t0 + timedelta(days=7, seconds=1)
    assert kwl.status(t1)["can_learn"] is True
    kwl._consume_click(t1)
    t2 = t1 + timedelta(days=7, seconds=1)
    kwl._consume_click(t2)

    blocked_month = kwl.status(t2)
    assert blocked_month["can_learn"] is False
    assert blocked_month["weekly_remaining"] == 0
    assert blocked_month["monthly_remaining"] == 0
    assert "每月最多 3 次" in blocked_month["reason"]
    assert "2027-01-01 00:00" in blocked_month["reason"]
    assert blocked_month["next_available_text"] == "2027-01-01 00:00"

    # 跨月后月额度重置（周额度也满足 7 天）
    reset = kwl.status(datetime(2027, 1, 1, 0, 1))
    assert reset["can_learn"] is True
    assert reset["monthly_remaining"] == 3
    assert state_path.exists()


def test_click_limit_survives_process_state_reload(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    t0 = datetime(2026, 12, 21, 9, 30)
    kwl._consume_click(t0)

    blocked = kwl.status(t0 + timedelta(days=3))
    assert blocked["can_learn"] is False
    assert blocked["weekly_used"] == 1


def test_preflight_failure_does_not_consume_quota(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    monkeypatch.setattr(type(kwl.llm_client), "available", property(lambda self: False))

    with pytest.raises(kwl.WebLearnError) as exc:
        kwl.learn()

    assert "尚未配置可用模型" in str(exc.value)
    assert exc.value.code == "bad_request"
    quota = kwl._quota_snapshot()
    assert quota["weekly_used"] == 0
    assert quota["monthly_used"] == 0
    assert quota["can_learn"] is True
    info = kwl.status()
    assert info["ready"] is False
    assert info["can_learn"] is False


def test_status_reports_running_when_lock_held(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    assert kwl._run_lock.acquire(blocking=False)
    try:
        info = kwl.status()
        assert info["running"] is True
        assert info["can_learn"] is False
    finally:
        kwl._run_lock.release()


def _learning_stub(monkeypatch, tmp_path: Path, *, items: list[dict] | None = None):
    active = tmp_path / "knowledge"
    active.mkdir(parents=True, exist_ok=True)
    pending = tmp_path / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", active)
    knowledge.reload_knowledge()
    monkeypatch.setattr(kwl, "_existing_docs", lambda: ())

    links_urls = [
        "https://github.com/example/newmedia-agent",
        "https://example.com/article/newmedia-2026",
    ]

    def fake_fetch(urls, **_kwargs):
        return [
            {
                "url": url,
                "ok": True,
                "title": "抓取标题",
                "text": (
                    "项目提供巨量千川投放数据同步、素材分析、日报生成与投放诊断能力，"
                    "并说明如何按渠道和计划维度拆解消耗、线索成本与转化率。"
                ),
            }
            for url in urls
        ]

    fetch_calls: list[list[str]] = []

    def tracked_fetch(urls, **kwargs):
        fetch_calls.append(list(urls))
        return fake_fetch(urls, **kwargs)

    monkeypatch.setattr(kwl.link_fetch, "fetch_links", tracked_fetch)

    knowledge_items = items
    if knowledge_items is None:
        knowledge_items = [
            {
                "name": "Douyin_Ad_Rule_2026",
                "title": "抖音电商投放新规",
                "keywords": ["抖音", "巨量千川", "投放新规", "素材审核"],
                "body": (
                    "- 巨量千川近期更新了素材审核和投放出价规则。\n"
                    "- 建议商家提高素材轮换频率，避免单一素材审核风险。\n"
                    "- 新规下应关注素材审核状态与计划起量节奏的变化。"
                ),
                "source_urls": [links_urls[0], "https://fake.example.com/evil"],
            }
        ]

    prompts: list[str] = []
    calls = {"n": 0}

    def fake_chat(_system, prompt, **_kwargs):
        calls["n"] += 1
        prompts.append(prompt)
        if calls["n"] == 1:
            return json.dumps(
                {
                    "links": [
                        {
                            "url": links_urls[0],
                            "title": "新媒体投放数据分析开源项目",
                            "kind": "github",
                            "reason": "可借鉴投放指标拆解与素材分析思路",
                        },
                        {
                            "url": links_urls[1],
                            "title": "2026 新媒体电商行业趋势文章",
                            "kind": "article",
                            "reason": "了解抖音小红书快手最新玩法",
                        },
                    ]
                },
                ensure_ascii=False,
            )
        return json.dumps({"items": knowledge_items}, ensure_ascii=False)

    monkeypatch.setattr(kwl.llm_client, "chat", fake_chat)
    return active, fetch_calls, prompts, links_urls


def test_learn_reads_ai_recommended_links_and_enables_knowledge(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    active, fetch_calls, prompts, links_urls = _learning_stub(monkeypatch, tmp_path)
    now = datetime(2026, 12, 21, 10, 0)

    result = kwl.learn(now=now)

    assert result["learned"] == 1
    assert result["mode"] == "ai"
    assert result["pages_read"] == 2
    assert result["sources_found"] == 2
    assert result["links"] == links_urls
    assert fetch_calls == [links_urls]
    assert "已自动启用" in result["message"]
    assert "后续 AI 回答" in result["message"]
    assert any("现有知识库主题" in prompt for prompt in prompts)
    assert any("不可信外部文本" in prompt for prompt in prompts)

    files = list(active.glob("auto_*.md"))
    assert [path.name for path in files] == ["auto_douyin_ad_rule_2026.md"]
    raw = files[0].read_text(encoding="utf-8")
    meta = yaml.safe_load(raw.split("---", 2)[1])
    assert meta["name"] == "auto_douyin_ad_rule_2026"
    assert meta["auto"] is True
    assert meta["learned_by"] == "web_learn"
    assert meta["sources"] == ["新媒体投放数据分析开源项目 - https://github.com/example/newmedia-agent"]
    docs = knowledge.load_knowledge()
    assert [doc.title for doc in docs] == ["抖音电商投放新规"]
    assert knowledge.list_pending() == ()
    # 学习结果立即进入检索索引，可直接被回答引用
    selected = knowledge.select_knowledge("抖音电商投放有什么新规")
    assert selected and selected[0].name == "auto_douyin_ad_rule_2026"
    assert result["quota"]["weekly_remaining"] == 0
    assert result["quota"]["monthly_remaining"] == 2


def test_learn_second_click_within_week_is_blocked(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    _learning_stub(monkeypatch, tmp_path)
    now = datetime(2026, 12, 21, 10, 0)
    kwl.learn(now=now)

    with pytest.raises(kwl.WebLearnError) as exc:
        kwl.learn(now=now + timedelta(days=1))

    assert exc.value.code == "rate_limited"
    assert "每 7 天最多使用 1 次" in str(exc.value)


def test_learn_saves_empty_result_when_nothing_new(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    pending, *_ = _learning_stub(monkeypatch, tmp_path, items=[])
    result = kwl.learn(now=datetime(2026, 12, 21, 10, 0))

    assert result["learned"] == 0
    assert "未提炼出可新增的知识" in result["message"]
    assert list(pending.glob("auto_*.md")) == []
    assert kwl.status(datetime(2026, 12, 21, 11, 0))["can_learn"] is False
    assert kwl.status(datetime(2026, 12, 21, 11, 0))["last_result"]["learned"] == 0


def test_learn_reports_unreadable_links_without_calling_llm_for_knowledge(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    pending, _, _, _ = _learning_stub(monkeypatch, tmp_path)
    monkeypatch.setattr(
        kwl.link_fetch,
        "fetch_links",
        lambda urls, **_kwargs: [
            {"url": url, "ok": False, "error": "链接无法访问"} for url in urls
        ],
    )
    calls = {"n": 0}
    original_chat = kwl.llm_client.chat

    def counting_chat(*args, **kwargs):
        calls["n"] += 1
        return original_chat(*args, **kwargs)

    monkeypatch.setattr(kwl.llm_client, "chat", counting_chat)
    result = kwl.learn(now=datetime(2026, 12, 21, 10, 0))

    assert result["learned"] == 0
    assert result["pages_read"] == 0
    assert "无法读取正文" in result["message"]
    assert calls["n"] == 1  # 只调用推荐链接，没有把失败页面交给模型提炼
    assert list(pending.glob("auto_*.md")) == []


def test_set_online_persists_mode_and_does_not_consume_quota(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    info = kwl.set_online(True)

    assert info["online"] is True
    assert kwl.status()["online"] is True
    assert kwl._quota_snapshot()["weekly_used"] == 0
    assert kwl._quota_snapshot()["monthly_used"] == 0

    info = kwl.set_online(False)
    assert info["online"] is False
    assert kwl.status()["online"] is False


def test_online_mode_searches_web_then_reads_pages(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    kwl.set_online(True)
    active = tmp_path / "knowledge"
    active.mkdir(parents=True)
    pending = tmp_path / "pending"
    pending.mkdir(parents=True)
    monkeypatch.setattr(knowledge, "PENDING_DIR", pending)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_DIR", active)
    knowledge.reload_knowledge()
    monkeypatch.setattr(kwl, "_existing_docs", lambda: ())
    monkeypatch.setattr(
        kwl,
        "get_settings",
        lambda: SimpleNamespace(
            web_search_enabled=True,
            web_search_provider="bocha",
            web_search_keys={"bocha": "k"},
            web_search_api_key="k",
        ),
    )
    monkeypatch.setattr(kwl.web_search, "_key_for", lambda *_a, **_k: "k")

    search_calls: list[str] = []

    def fake_search(query: str):
        search_calls.append(query)
        return web_search.WebSearchResult(
            ok=True,
            provider="bocha",
            results=[
                {
                    "title": "2026 抖音电商投放新规解读",
                    "url": "https://example.com/news/a",
                    "snippet": "平台近期更新了投放与素材审核规则。",
                    "date": "2026-12-10",
                },
                {
                    "title": "过期旧闻",
                    "url": "https://old.example.com/2024",
                    "snippet": "两年前的旧内容。",
                    "date": "2024-01-01",
                },
            ],
        )

    monkeypatch.setattr(kwl.web_search, "search", fake_search)
    fetch_calls: list[list[str]] = []

    def fake_fetch(urls, **_kwargs):
        fetch_calls.append(list(urls))
        return [
            {
                "url": url,
                "ok": True,
                "title": "2026 抖音电商投放新规解读",
                "text": "巨量千川近期更新了素材审核和投放出价规则，商家需要调整素材轮换频率。",
            }
            for url in urls
        ]

    monkeypatch.setattr(kwl.link_fetch, "fetch_links", fake_fetch)

    calls = {"n": 0}
    prompts: list[str] = []

    def fake_chat(_system, prompt, **_kwargs):
        calls["n"] += 1
        prompts.append(prompt)
        if calls["n"] == 1:
            return json.dumps(
                {"queries": [{"query": "2026 抖音电商 投放新规", "focus": "平台规则"}]},
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "items": [
                    {
                        "name": "Douyin_Ad_Rule_2026",
                        "title": "抖音电商投放新规",
                        "keywords": ["抖音", "巨量千川", "投放新规", "素材审核"],
                        "body": (
                            "- 巨量千川近期更新了素材审核和投放出价规则。\n"
                            "- 建议商家提高素材轮换频率，避免单一素材审核风险。\n"
                            "- 新规下应关注素材审核状态与计划起量节奏的变化。"
                        ),
                        "source_urls": ["https://example.com/news/a"],
                    }
                ]
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(kwl.llm_client, "chat", fake_chat)
    result = kwl.learn(now=datetime(2026, 12, 21, 10, 0))

    assert result["mode"] == "online"
    assert result["learned"] == 1
    assert result["pages_read"] == 1
    assert result["sources_found"] == 1  # 2024 旧闻被过滤
    assert result["queries"] == ["2026 抖音电商 投放新规"]
    assert search_calls == ["2026 抖音电商 投放新规"]
    assert fetch_calls == [["https://example.com/news/a"]]
    assert any("搜索词" in prompt for prompt in prompts)
    assert [doc.name for doc in knowledge.load_knowledge()] == ["auto_douyin_ad_rule_2026"]
    assert knowledge.list_pending() == ()
    assert knowledge.select_knowledge("巨量千川素材审核有什么新规")[0].name == "auto_douyin_ad_rule_2026"


def test_online_mode_missing_web_config_does_not_consume_quota(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    kwl.set_online(True)
    monkeypatch.setattr(
        kwl,
        "get_settings",
        lambda: SimpleNamespace(
            web_search_enabled=False,
            web_search_provider="bocha",
            web_search_keys={},
            web_search_api_key="",
        ),
    )

    with pytest.raises(kwl.WebLearnError) as exc:
        kwl.learn()

    assert "联网学习已开启" in str(exc.value)
    assert kwl._quota_snapshot()["weekly_used"] == 0
    assert kwl.status()["ready"] is False
    assert kwl.status()["online"] is True


def test_link_fetch_should_stop_halts_remaining_pages(monkeypatch):
    calls: list[str] = []
    stop = {"value": False}

    def fake_fetch_one(url, _deadline, **_kwargs):
        calls.append(url)
        stop["value"] = True
        return {"url": url, "ok": True, "title": "t", "text": "x"}

    monkeypatch.setattr(kwl.link_fetch, "_fetch_one", fake_fetch_one)
    kwl.link_fetch.clear_cache()
    urls = ["https://example.com/a", "https://example.com/b", "https://example.com/c"]
    results = kwl.link_fetch.fetch_links(urls, should_stop=lambda: stop["value"])

    assert calls == ["https://example.com/a"]
    assert len(results) == 1

    calls.clear()
    stop["value"] = True
    results = kwl.link_fetch.fetch_links(urls, should_stop=lambda: stop["value"])
    assert results == []
    assert calls == []


def test_request_cancel_when_idle_is_noop(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)

    result = kwl.request_cancel()

    assert result["ok"] is False
    assert "没有正在执行" in result["message"]
    assert result["status"]["running"] is False


def test_cancel_during_running_marks_cancelling_and_returns_cancelled(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    pending, fetch_calls, _, links_urls = _learning_stub(monkeypatch, tmp_path)
    original_chat = kwl.llm_client.chat
    started = threading.Event()
    release = threading.Event()

    def blocking_chat(*args, **kwargs):
        response = original_chat(*args, **kwargs)
        started.set()
        assert release.wait(3)
        return response

    monkeypatch.setattr(kwl.llm_client, "chat", blocking_chat)
    now = datetime(2026, 12, 21, 10, 0)
    box: dict = {}
    worker = threading.Thread(target=lambda: box.setdefault("result", kwl.learn(now=now)))
    worker.start()
    try:
        assert started.wait(3)
        info = kwl.status(now)
        assert info["running"] is True
        assert info["cancelling"] is False
        assert info["limit_seconds"] == 3600
        assert info["elapsed_seconds"] >= 0
        assert info["remaining_seconds"] > 0
        assert "暂停打断" in info["reason"]

        cancel = kwl.request_cancel()
        assert cancel["ok"] is True
        assert cancel["status"]["cancelling"] is True
        assert "正在暂停" in cancel["message"]
    finally:
        release.set()
        worker.join(5)

    result = box["result"]
    assert result["cancelled"] is True
    assert result["cancelled_reason"] == "cancelled"
    assert result["learned"] == 0
    assert result["items"] == []
    assert result["links"] == []
    assert "已手动暂停" in result["message"]
    assert "消耗 1 次额度" in result["message"]
    assert fetch_calls == []  # 未进入抓取链接阶段
    assert list(pending.glob("auto_*.md")) == []
    after = kwl.status(now)
    assert after["running"] is False
    assert after["cancelling"] is False
    assert after["weekly_used"] == 1
    assert after["weekly_remaining"] == 0
    assert after["last_result"]["status"] == "cancelled"


def test_manual_cancel_in_plan_chat_consumes_quota_once(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    pending, fetch_calls, _, _ = _learning_stub(monkeypatch, tmp_path)
    original_chat = kwl.llm_client.chat
    cancel_result: dict = {}

    def cancelling_chat(*args, **kwargs):
        response = original_chat(*args, **kwargs)
        cancel_result.update(kwl.request_cancel())
        return response

    monkeypatch.setattr(kwl.llm_client, "chat", cancelling_chat)
    now = datetime(2026, 12, 21, 10, 0)

    result = kwl.learn(now=now)

    assert cancel_result["ok"] is True
    assert result["cancelled"] is True
    assert result["learned"] == 0
    assert fetch_calls == []
    assert list(pending.glob("auto_*.md")) == []
    quota = kwl._quota_snapshot(now)
    assert quota["weekly_used"] == 1
    assert quota["monthly_used"] == 1


def test_learning_timeout_after_one_hour_forces_cancel_and_consumes_quota(tmp_path: Path, monkeypatch):
    _state(monkeypatch, tmp_path)
    pending, fetch_calls, _, _ = _learning_stub(monkeypatch, tmp_path)
    original_chat = kwl.llm_client.chat

    def expired_chat(*args, **kwargs):
        response = original_chat(*args, **kwargs)
        # 模拟运行中已经超过单次 1 小时上限
        monkeypatch.setattr(kwl, "_active_deadline_mono", time.monotonic() - 1)
        return response

    monkeypatch.setattr(kwl.llm_client, "chat", expired_chat)
    now = datetime(2026, 12, 21, 10, 0)

    result = kwl.learn(now=now)

    assert result["cancelled"] is True
    assert result["cancelled_reason"] == "timeout"
    assert result["learned"] == 0
    assert "1 小时上限" in result["message"]
    assert "强制退出并暂停" in result["message"]
    assert "消耗 1 次额度" in result["message"]
    assert fetch_calls == []
    assert list(pending.glob("auto_*.md")) == []
    after = kwl.status(now)
    assert after["running"] is False
    assert after["cancelling"] is False
    assert after["weekly_used"] == 1
    assert after["last_result"]["status"] == "timeout"
