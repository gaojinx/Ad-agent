"""全局搜索对象（M12）：定时任务、知识条目、投放计划。

在页面 / 会话搜索之外补充业务对象检索，每项直接带跳转路由定位到具体对象详情：
- 定时任务 → /tasks?report=<task_id>
- 知识条目 → /knowledge?name=<name>
- 投放计划 → /dashboard?plan=<plan_name>
"""

from __future__ import annotations

from typing import Any


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _hit(query: str, *fields: Any) -> bool:
    return any(query in _norm(field) for field in fields if field)


def _tasks(query: str, owner_id: str | None, limit: int) -> list[dict[str, Any]]:
    try:
        from app.core import scheduler

        tasks = scheduler.list_tasks(owner_id)
    except Exception:  # noqa: BLE001
        return []
    items: list[dict[str, Any]] = []
    for task in tasks:
        if not _hit(query, task.get("name"), task.get("question"), task.get("code")):
            continue
        task_id = str(task.get("id") or "")
        items.append(
            {
                "type": "task",
                "id": task_id,
                "title": str(task.get("name") or "未命名任务"),
                "subtitle": str(task.get("question") or "")[:80],
                "meta": f"{scheduler.task_code(task)} · {'启用' if task.get('enabled') else '停用'}",
                "route": f"/tasks?report={task_id}",
            }
        )
        if len(items) >= limit:
            break
    return items


def _knowledge(query: str, limit: int) -> list[dict[str, Any]]:
    try:
        from app.core import knowledge

        docs = [*knowledge.load_knowledge(), *knowledge.list_pending()]
    except Exception:  # noqa: BLE001
        return []
    items: list[dict[str, Any]] = []
    for doc in docs:
        if not _hit(query, doc.title, doc.name, *doc.keywords):
            continue
        items.append(
            {
                "type": "knowledge",
                "id": doc.name,
                "title": doc.title,
                "subtitle": " ".join(doc.body.split())[:80],
                "meta": "自动学习" if doc.auto else "内置知识",
                "route": f"/knowledge?name={doc.name}",
            }
        )
        if len(items) >= limit:
            break
    return items


def _plans(query: str, limit: int) -> list[dict[str, Any]]:
    try:
        from app.core import targets

        plans = targets.search_plans(query, limit=limit)
    except Exception:  # noqa: BLE001
        return []
    items: list[dict[str, Any]] = []
    for plan in plans:
        name = str(plan.get("plan_name") or "")
        if not name:
            continue
        items.append(
            {
                "type": "plan",
                "id": name,
                "title": name,
                "subtitle": f"{plan.get('channel_label') or '—'} · {plan.get('status_label') or '—'}",
                "meta": f"计划 #{plan.get('plan_id')}",
                "route": f"/dashboard?plan={name}",
            }
        )
    return items


def search(
    query: str,
    *,
    owner_id: str | None = None,
    limit: int = 5,
    include_knowledge: bool = True,
) -> dict[str, Any]:
    """按关键词检索业务对象；每类最多 limit 条。"""
    q = _norm(query)
    if not q:
        return {"items": []}
    per_type = max(1, min(int(limit or 5), 10))
    items: list[dict[str, Any]] = []
    items.extend(_tasks(q, owner_id, per_type))
    if include_knowledge:
        items.extend(_knowledge(q, per_type))
    items.extend(_plans(q, per_type))
    return {"items": items[: per_type * 3]}
