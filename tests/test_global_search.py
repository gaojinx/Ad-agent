"""M12 全局对象搜索：定时任务 / 知识条目 / 计划名。"""

from __future__ import annotations

from app.core import global_search, scheduler, targets


def test_global_search_tasks(monkeypatch):
    monkeypatch.setattr(
        scheduler,
        "list_tasks",
        lambda owner_id=None: [{"id": "t1", "name": "新品日报", "question": "生成昨日投放日报", "enabled": True}],
    )
    monkeypatch.setattr(scheduler, "task_code", lambda task: "#1")
    monkeypatch.setattr(targets, "search_plans", lambda q, limit=20: [])
    monkeypatch.setattr("app.core.knowledge.load_knowledge", lambda: ())
    monkeypatch.setattr("app.core.knowledge.list_pending", lambda: ())

    result = global_search.search("新品", owner_id=None)
    types = {item["type"]: item for item in result["items"]}
    assert types["task"]["route"] == "/tasks?report=t1"


def test_global_search_knowledge_and_plans(monkeypatch):
    monkeypatch.setattr(scheduler, "list_tasks", lambda owner_id=None: [])
    monkeypatch.setattr(
        targets,
        "search_plans",
        lambda q, limit=20: [
            {
                "plan_id": 9,
                "plan_name": "抖音-冬季保暖",
                "channel_label": "抖音",
                "status_label": "投放中",
            }
        ],
    )

    class _Doc:
        name = "auto_demo"
        title = "冬季投放知识"
        keywords = ("冬季", "保暖")
        body = "正文内容"
        auto = True

    monkeypatch.setattr("app.core.knowledge.load_knowledge", lambda: (_Doc(),))
    monkeypatch.setattr("app.core.knowledge.list_pending", lambda: ())

    result = global_search.search("冬季", owner_id="u1", include_knowledge=True)
    types = {item["type"]: item for item in result["items"]}
    assert types["knowledge"]["route"] == "/knowledge?name=auto_demo"
    assert types["plan"]["route"] == "/dashboard?plan=抖音-冬季保暖"

    # 非管理员不返回知识条目
    limited = global_search.search("冬季", owner_id="u1", include_knowledge=False)
    assert "knowledge" not in {item["type"] for item in limited["items"]}
