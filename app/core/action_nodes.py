"""对话动作执行节点（从 nodes.py 拆分）：创建任务 / 技能 / 目标 / 巡检规则 / 流程等。

所有动作都是 state -> partial state 的纯函数式实现；节点内按需惰性导入 core 模块，
避免与 nodes.py 产生循环依赖。``action_node`` 由 nodes.py 再导出，对外接口不变。
"""

from __future__ import annotations

import logging
import sys
import time
from typing import Any

from app.config import get_settings
from app.core import stream_bus
from app.core.state import AgentState

logger = logging.getLogger(__name__)


def _nodes_module():
    """惰性取 nodes 模块：复用其 _append_trace / _answer_model_patch，并兼容测试 monkeypatch。"""
    return sys.modules.get("app.core.nodes")


def _append_trace(*args: Any, **kwargs: Any) -> Any:
    nodes_mod = _nodes_module()
    if nodes_mod is not None:
        return nodes_mod._append_trace(*args, **kwargs)
    raise RuntimeError("nodes 模块尚未加载")


def _answer_model_patch() -> dict[str, dict]:
    nodes_mod = _nodes_module()
    if nodes_mod is not None:
        return nodes_mod._answer_model_patch()
    return {}


def _settings():
    """取配置：优先使用 nodes.get_settings（兼容测试 monkeypatch）。"""
    nodes_mod = _nodes_module()
    if nodes_mod is not None:
        getter = getattr(nodes_mod, "get_settings", None)
        if getter is not None and getter is not get_settings:
            return getter()
    return get_settings()


def _last_turn_compat(session_id: str | None, require_sql: bool = True) -> dict[str, Any] | None:
    nodes_mod = _nodes_module()
    if nodes_mod is not None:
        fn = getattr(nodes_mod, "_last_turn", None)
        if fn is not None and fn is not _last_turn_impl:
            return fn(session_id, require_sql=require_sql)
    return _last_turn_impl(session_id, require_sql=require_sql)


_FREQ_LABELS = {"daily": "每天", "weekdays": "工作日", "weekly": "每周"}
_WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _last_turn_impl(session_id: str | None, require_sql: bool = True) -> dict[str, Any] | None:
    if not session_id:
        return None
    try:
        from app.core import context

        turns = context.load_turns(session_id, limit=10) or []
    except Exception:
        return None
    for turn in reversed(turns):
        if not require_sql or turn.get("sql"):
            return turn
    return None


def _action_result(
    state: AgentState,
    started: float,
    report: str,
    *,
    name: str = "",
    ok: bool = True,
    summary: str,
) -> dict:
    return {
        "report": report,
        "action_name": name,
        "sql": "",
        "time_matched": True,
        "trace": _append_trace(
            state, "action", started, summary, status="success" if ok else "failed"
        ),
    }


def _action_create_task(state: AgentState, started: float) -> dict:
    from app.core import scheduler
    from app.core.actions import task_name

    target = str(state.get("action_question") or "").strip()
    if not target:
        last = _last_turn_compat(state.get("session_id"))
        target = str(last.get("question") or "").strip() if last else ""
    if not target:
        return _action_result(
            state,
            started,
            "要创建定时任务，还得知道查什么问题。比如「每天 9 点生成昨日投放日报」。",
            ok=False,
            summary="缺少任务问题",
        )

    frequency = str(state.get("action_frequency") or "daily")
    time_text = str(state.get("action_time") or "09:00")
    try:
        weekday = int(state.get("action_weekday") or 0)
    except (TypeError, ValueError):
        weekday = 0

    try:
        task = scheduler.upsert_task(
            {
                "name": task_name(target),
                "question": target,
                "frequency": frequency,
                "time": time_text,
                "weekday": weekday,
                "enabled": True,
                # 登录后任务必须归属当前账号，否则会变成所有人可见/可操作的“无主任务”
                "owner_id": str(state.get("user_id") or "").strip(),
            }
        )
    except Exception as exc:
        return _action_result(
            state, started, f"定时任务创建失败：{exc}", ok=False, summary="创建失败"
        )

    schedule = " ".join(
        item
        for item in (
            _FREQ_LABELS.get(frequency, "每天"),
            _WEEKDAY_LABELS[weekday] if frequency == "weekly" else "",
            task.get("time", time_text),
        )
        if item
    )
    report = (
        f"已创建定时任务「{task['name']}」。\n\n"
        f"- 执行时间：{schedule}\n"
        f"- 查询问题：{target}\n"
        f"- 下次运行：{task.get('next_run_at') or '待计算'}\n\n"
        "可在「定时任务」页修改、停用或删除。"
    )
    return _action_result(
        state, started, report, name=str(task.get("name") or ""), summary="定时任务已创建"
    )


def _actor_can_manage(state: AgentState) -> bool:
    """对话动作里的管理类操作（目标/巡检规则/全局技能）仅管理员可用。

    单机模式（未启用账号体系）视为本机管理员；开启账号体系后按 user_id 查角色。
    """
    if not _settings().auth_enabled:
        return True
    owner = str(state.get("user_id") or "").strip()
    if not owner:
        return False
    try:
        from app.core import auth as auth_store

        actor = auth_store.get_user(owner)
    except Exception:  # noqa: BLE001 - 查询失败按无权限处理
        return False
    return bool(actor is not None and auth_store.is_admin_role(actor.role))


def _action_create_skill(state: AgentState, started: float) -> dict:
    if not _actor_can_manage(state):
        return _action_result(
            state,
            started,
            "技能库是全局共享配置，仅管理员可用。",
            ok=False,
            summary="无权限创建技能",
        )
    from app.skills.creator import SkillCreateError, create_skill_from_turn

    question = str(state.get("action_question") or "").strip()
    sql = ""
    answer = ""
    last = _last_turn_compat(state.get("session_id"))
    if last:
        question = question or str(last.get("question") or "")
        sql = str(last.get("sql") or "")
        answer = str(last.get("answer") or "")

    if not sql and question:
        # 用户直接点名一个问题：先跑一遍取到 SQL 与结论，再沉淀
        try:
            from app.core.graph import run_agent

            executed = run_agent(question, user_id=str(state.get("user_id") or ""))
            sql = str(executed.get("sql") or "")
            answer = str(executed.get("report") or "")
        except Exception:
            sql = ""

    if not sql:
        return _action_result(
            state,
            started,
            "这个问题还没生成可执行的 SQL。先正常问一次（比如「上周各渠道消耗」），再让我做成技能。",
            ok=False,
            summary="缺少可沉淀的 SQL",
        )

    try:
        owner = str(state.get("user_id") or "")
        created = (
            create_skill_from_turn(question, sql, answer, user_id=owner)
            if owner
            else create_skill_from_turn(question, sql, answer)
        )
    except SkillCreateError as exc:
        return _action_result(
            state, started, f"没有生成技能：{exc}", ok=False, summary="技能生成失败"
        )

    report = (
        f"已生成技能「{created['title']}」（{created['name']}）。\n\n"
        f"- 触发关键词：{'、'.join(created['keywords'])}\n"
        f"- 用途：{created['description']}\n\n"
        "以后问到类似问题会自动套用这套口径，可在「技能」页查看、停用或删除。"
    )
    return _action_result(
        state, started, report, name=str(created["name"]), summary="技能已生成"
    )


def _task_schedule_label(task: dict) -> str:
    frequency = str(task.get("frequency") or "daily")
    weekday = int(task.get("weekday") or 0)
    if frequency == "weekly":
        return f"每{_WEEKDAY_LABELS[weekday % 7]} {task.get('time', '09:00')}"
    if frequency == "weekdays":
        return f"工作日 {task.get('time', '09:00')}"
    return f"每天 {task.get('time', '09:00')}"


def _task_state_label(task: dict) -> str:
    status = str(task.get("last_status") or "")
    return {"success": "成功", "failed": "失败", "running": "运行中"}.get(status, "未运行")


def _task_for_state(state: AgentState, scheduler) -> dict | None:
    """对话动作里按账号归属解析任务：带 user_id 时只允许操作自己的任务。"""
    user_id = str(state.get("user_id") or "").strip()
    task_id = str(state.get("action_task_id") or "").strip()
    task_code = str(state.get("action_task_code") or "").strip()
    task = scheduler.get_task(task_id, owner_id=user_id or None) if task_id else None
    if task is None and task_code:
        task = scheduler.find_task_by_code(task_code, owner_id=user_id or None)
    if task is not None and user_id and scheduler.task_owner(task) != user_id:
        # 未归属的历史任务也不能通过对话动作被任意账号操作
        return None
    return task


def _action_task_command(state: AgentState, started: float) -> dict:
    """对话里通过任务标识执行运行 / 启停 / 查看 / 改期。"""
    from app.core import scheduler

    action_type = str(state.get("action_type") or "")
    task_id = str(state.get("action_task_id") or "").strip()
    task_code = str(state.get("action_task_code") or "").strip()
    task = _task_for_state(state, scheduler)
    if task is None:
        hint = task_code or task_id or "该任务"
        return _action_result(
            state,
            started,
            f"没找到任务「{hint}」。请确认标识是否正确，或到「定时任务」页复制任务标识。",
            ok=False,
            summary="任务不存在",
        )

    code = scheduler.task_code(task)
    name = str(task.get("name") or "未命名任务")
    title = f"{code}「{name}」"

    if action_type == "run_task":
        updated = scheduler.execute_task(str(task["id"]), "chat")
        if updated is None:
            return _action_result(
                state, started, f"{title}运行失败：任务不存在或已被删除。", ok=False, summary="运行失败"
            )
        if updated.get("last_status") == "running":
            return _action_result(
                state, started, f"{title}正在运行中，请稍后查看结果。", summary="任务运行中"
            )
        if updated.get("last_status") == "success":
            report = str(updated.get("last_report") or "任务已完成，但没有返回报告内容。")
            return _action_result(
                state,
                started,
                f"{title}已运行完成。\n\n---\n\n{report}",
                name=code,
                summary="任务已运行",
            )
        error = str(updated.get("last_error") or "执行失败")
        return _action_result(
            state,
            started,
            f"{title}运行失败：{error}",
            name=code,
            ok=False,
            summary="任务运行失败",
        )

    if action_type in {"enable_task", "disable_task"}:
        enabled = action_type == "enable_task"
        updated = scheduler.upsert_task({"enabled": enabled}, task_id=str(task["id"]))
        if enabled:
            report = (
                f"{title}已启用。\n\n"
                f"- 执行时间：{_task_schedule_label(updated)}\n"
                f"- 下次运行：{updated.get('next_run_at') or '待计算'}"
            )
        else:
            report = f"{title}已停用，之后不会再按计划自动运行。"
        return _action_result(
            state,
            started,
            report,
            name=code,
            summary="任务已启用" if enabled else "任务已停用",
        )

    if action_type == "update_task":
        frequency = str(state.get("action_frequency") or "daily")
        time_text = str(state.get("action_time") or "09:00")
        try:
            weekday = int(state.get("action_weekday") or 0)
        except (TypeError, ValueError):
            weekday = 0
        updated = scheduler.upsert_task(
            {"frequency": frequency, "time": time_text, "weekday": weekday},
            task_id=str(task["id"]),
        )
        report = (
            f"{title}的执行计划已更新。\n\n"
            f"- 执行时间：{_task_schedule_label(updated)}\n"
            f"- 下次运行：{updated.get('next_run_at') or '待计算'}"
        )
        return _action_result(state, started, report, name=code, summary="任务计划已更新")

    report_lines = [
        f"### {title}",
        "",
        f"- 状态：{'启用' if task.get('enabled') else '停用'} · 上次{_task_state_label(task)}",
        f"- 执行通道：{'脚本' if task.get('execution_mode') == 'script' else '智能'}",
        f"- 执行时间：{_task_schedule_label(task)}",
        f"- 上次运行：{task.get('last_run_at') or '暂无'}",
        f"- 下次运行：{task.get('next_run_at') or '暂无'}",
        f"- 查询问题：{task.get('question') or '暂无'}",
    ]
    if task.get("last_status") == "failed" and task.get("last_error"):
        report_lines += ["", f"> 最近一次失败原因：{task['last_error']}"]
    if task.get("last_report"):
        report_lines += ["", "#### 最近一次报告", "", str(task["last_report"])]
    else:
        report_lines += ["", "最近还没有运行报告，可以直接说「运行这个任务」。"]
    return _action_result(
        state,
        started,
        "\n".join(report_lines),
        name=code,
        summary="查看任务详情",
    )


def _action_scriptize_task(state: AgentState, started: float) -> dict:
    """把任务最近一次成功 SQL 固化成脚本草稿，等待人工在任务页确认启用。"""
    from app.core import scheduler

    owner = str(state.get("user_id") or "").strip()
    if _settings().auth_enabled:
        from app.core import auth as auth_store

        actor = auth_store.get_user(owner) if owner else None
        if actor is None or not auth_store.is_super_admin(actor.role):
            return _action_result(
                state,
                started,
                "任务脚本通道仅超级管理员可用，当前账号无权生成脚本草稿。",
                ok=False,
                summary="无权限脚本化",
            )

    task_id = str(state.get("action_task_id") or "").strip()
    task_code = str(state.get("action_task_code") or "").strip()
    task = _task_for_state(state, scheduler)
    if task is None:
        hint = task_code or task_id or "该任务"
        return _action_result(
            state,
            started,
            f"没找到任务「{hint}」。请到「定时任务」页复制任务标识后再试。",
            ok=False,
            summary="任务不存在",
        )

    try:
        updated = (
            scheduler.build_task_script(str(task["id"]), user_id=owner)
            if owner
            else scheduler.build_task_script(str(task["id"]))
        )
    except Exception as exc:  # noqa: BLE001 - 脚本化失败要回显原因
        return _action_result(
            state,
            started,
            f"脚本生成失败：{exc}\n\n"
            "可以先手动运行一次任务，确认能正常取数后再脚本化。",
            ok=False,
            summary="脚本生成失败",
        )

    script = updated.get("script") or {}
    code = scheduler.task_code(updated)
    columns = "、".join(str(item) for item in (script.get("columns") or [])[:8]) or "未记录"
    report = (
        f"已生成任务 {code}「{updated.get('name', '')}」的 Python 脚本草稿，并通过当前周期实跑校验。\n\n"
        f"- 脚本类型：Python `run(ctx)`\n"
        f"- 输出列：{columns}\n"
        f"- 本次验证行数：{script.get('sample_rows', 0)}\n"
        f"- 当前通道：智能模式（脚本尚未启用）\n\n"
        "**Python 脚本预览**\n\n"
        f"```python\n{script.get('code', '')}\n```\n\n"
        "确认脚本取数口径无误后，到「定时任务」页点击「脚本」查看详情，再点"
        "「切换为脚本通道」。启用后每次运行只执行脚本文件取数输出结果，AI 只根据脚本输出"
        "做分析判断生成报告；启用后才会执行这份 Python 脚本。"
    )
    return _action_result(
        state,
        started,
        report,
        name=code,
        summary="脚本草稿已生成",
    )


def _action_set_target(state: AgentState, started: float) -> dict:
    """对话设置 / 修改投放目标：同一指标 + 范围（+ 周期）已有目标时直接更新，避免重复。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "投放目标为全局配置，仅管理员可用。", ok=False, summary="无权限设置目标"
        )
    from app.core import targets

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    op = str(params.get("op") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    period_type = str(params.get("period_type") or "").strip().lower()
    try:
        value = float(params.get("value") or 0)
    except (TypeError, ValueError):
        value = 0.0
    if metric not in targets.METRICS or op not in targets.OPS or value <= 0:
        return _action_result(
            state,
            started,
            "没太听明白要设置什么目标。可以这样说：「本月线索成本目标不超过 80」"
            "或「本周抖音 ROI 目标不低于 2」。",
            ok=False,
            summary="目标参数不完整",
        )

    payload: dict[str, Any] = {
        "metric": metric,
        "op": op,
        "target_value": value,
        "scope_type": scope_type,
        "scope_value": scope_value,
    }
    if period_type:
        payload["period_type"] = period_type
        if period_type == "custom":
            payload["start_date"] = params.get("start_date") or None
            payload["end_date"] = params.get("end_date") or None

    try:
        existing_rows = targets.list_targets()
    except Exception as exc:  # noqa: BLE001 - 存储不可用时仍让 create/update 给出明确失败原因
        logger.warning("读取目标列表失败：%s", exc)
        existing_rows = []
    candidates = [
        item
        for item in existing_rows
        if item.get("metric") == metric
        and item.get("scope_type") == scope_type
        and (item.get("scope_value") or "") == scope_value
    ]
    if period_type:
        candidates = [item for item in candidates if item.get("period_type") == period_type]
    existing = candidates[0] if candidates else None

    try:
        if existing is not None:
            auto = targets._auto_name(
                existing["metric"],
                existing["op"],
                float(existing["target_value"]),
                existing["scope_type"],
                existing["scope_value"],
            )
            if existing.get("name") == auto:
                payload["name"] = ""  # 原名是自动生成的，随新阈值刷新
            saved = targets.update_target(existing["id"], payload)
            verb = "已更新目标"
        else:
            saved = targets.create_target(payload, created_by=str(state.get("user_id") or ""))
            verb = "已设定目标"
    except targets.TargetError as exc:
        return _action_result(
            state, started, f"目标没有保存成功：{exc}", ok=False, summary="目标校验失败"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("对话保存目标失败：%s", exc)
        return _action_result(
            state, started, f"目标保存失败：{exc}", ok=False, summary="目标保存失败"
        )

    report = (
        f"{verb}「{saved['name']}」。\n\n"
        f"- 目标条件：{targets.describe_target(saved)}\n"
        "- 状态：已启用，数据看板「目标达成」与问答会自动对照这个目标\n\n"
        "数据看板右上角「目标」里可以修改或停用，也可以直接问我「这个目标完成得怎么样」。"
    )
    return _action_result(
        state, started, report, name=str(saved.get("name") or ""), summary=f"{verb}：{saved.get('name')}"
    )


def _action_create_alert_rule(state: AgentState, started: float) -> dict:
    """对话添加指标巡检规则；完全相同的规则不重复创建。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "指标巡检规则为全局配置，仅管理员可用。", ok=False, summary="无权限添加巡检规则"
        )
    from app.core import metric_alerts

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    op = str(params.get("op") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    try:
        threshold = float(params.get("value") or 0)
    except (TypeError, ValueError):
        threshold = 0.0
    try:
        consecutive = int(params.get("consecutive") or 1)
    except (TypeError, ValueError):
        consecutive = 1
    consecutive = max(1, min(consecutive, 14))
    if metric not in metric_alerts.METRICS or op not in metric_alerts.OPS or threshold <= 0:
        return _action_result(
            state,
            started,
            "没太听明白要设置什么预警。可以这样说：「加一条预警：线索成本连续 3 天超过 120」"
            "或「抖音 ROI 低于 1.2 连续 2 天提醒我」。",
            ok=False,
            summary="巡检规则参数不完整",
        )
    payload = {
        "metric": metric,
        "op": op,
        "threshold": threshold,
        "scope_type": scope_type,
        "scope_value": scope_value,
        "consecutive_days": consecutive,
    }
    try:
        existing_rows = metric_alerts.list_rules()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取巡检规则失败：%s", exc)
        existing_rows = []
    duplicate = next(
        (
            rule
            for rule in existing_rows
            if rule.get("metric") == metric
            and rule.get("op") == op
            and abs(float(rule.get("threshold") or 0) - threshold) < 1e-9
            and rule.get("scope_type") == scope_type
            and (rule.get("scope_value") or "") == scope_value
            and int(rule.get("consecutive_days") or 1) == consecutive
        ),
        None,
    )
    if duplicate is not None:
        report = (
            f"已经有相同的巡检规则「{duplicate['name']}」，无需重复添加。\n\n"
            f"- 触发条件：{metric_alerts.describe_rule(duplicate)}\n"
            "- 命中后会在通知中心提醒管理员，并按通知推送配置外发。"
        )
        return _action_result(
            state, started, report, name=str(duplicate.get("name") or ""), summary="巡检规则已存在"
        )
    try:
        rule = metric_alerts.create_rule(payload)
    except metric_alerts.MetricAlertError as exc:
        return _action_result(
            state, started, f"巡检规则没有保存成功：{exc}", ok=False, summary="巡检规则校验失败"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("对话保存巡检规则失败：%s", exc)
        return _action_result(
            state, started, f"巡检规则保存失败：{exc}", ok=False, summary="巡检规则保存失败"
        )
    report = (
        f"已添加巡检规则「{rule['name']}」。\n\n"
        f"- 触发条件：{metric_alerts.describe_rule(rule)}\n"
        "- 命中后：写入通知中心并推送给管理员，每日调度会自动检查\n\n"
        "在数据源页「指标异常巡检」里可以修改、停用或立即巡检。"
    )
    return _action_result(
        state,
        started,
        report,
        name=str(rule.get("name") or ""),
        summary=f"添加巡检规则：{rule.get('name')}",
    )


def _action_delete_target(state: AgentState, started: float) -> dict:
    """对话删除投放目标：按指标 + 指定范围/周期匹配，未指定范围时匹配该指标的所有范围。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "投放目标为全局配置，仅管理员可用。", ok=False, summary="无权限删除目标"
        )
    from app.core import targets

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    period_type = str(params.get("period_type") or "").strip().lower()
    start_date = str(params.get("start_date") or "").strip()
    end_date = str(params.get("end_date") or "").strip()
    if metric not in targets.METRICS:
        return _action_result(
            state,
            started,
            "没太听明白要删除哪个目标。可以这样说：「删除本月线索成本目标」或「取消抖音 ROI 目标」。",
            ok=False,
            summary="目标参数不完整",
        )
    try:
        rows = targets.list_targets()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取目标列表失败：%s", exc)
        return _action_result(state, started, f"读取目标失败：{exc}", ok=False, summary="读取目标失败")
    matches = []
    for item in rows:
        if item.get("metric") != metric:
            continue
        if scope_type in {"channel", "plan"} and (
            item.get("scope_type") != scope_type or (item.get("scope_value") or "") != scope_value
        ):
            continue
        if period_type and item.get("period_type") != period_type:
            continue
        if period_type == "custom" and start_date and end_date and (
            item.get("start_date") != start_date or item.get("end_date") != end_date
        ):
            continue
        matches.append(item)
    if not matches:
        existing = "；".join(
            f"{item.get('name')}（{targets.describe_target(item)}）" for item in rows[:5]
        ) or "当前还没有设定任何目标"
        return _action_result(
            state,
            started,
            f"没有找到匹配的{targets.METRICS[metric]['label']}目标，未删除任何内容。\n\n当前目标：{existing}",
            ok=False,
            summary="未找到匹配目标",
        )
    deleted: list[dict[str, Any]] = []
    failed = 0
    for item in matches:
        try:
            if targets.delete_target(str(item["id"])):
                deleted.append(item)
            else:
                failed += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("删除目标失败 %s：%s", item.get("id"), exc)
            failed += 1
    if not deleted:
        return _action_result(state, started, "目标删除失败，请稍后重试或到数据看板「目标」里删除。", ok=False, summary="删除目标失败")
    lines = "\n".join(
        f"- {item.get('name')}：{targets.describe_target(item)}" for item in deleted
    )
    report = f"已删除 {len(deleted)} 个目标：\n\n{lines}\n\n如需重新设置，直接说「本月线索成本目标不超过 80」即可。"
    if failed:
        report += f"\n\n另有 {failed} 个目标删除失败，请稍后重试或到数据看板「目标」里处理。"
    return _action_result(
        state,
        started,
        report,
        name=str(deleted[0].get("name") or ""),
        summary=f"删除 {len(deleted)} 个目标",
    )


def _action_delete_alert_rule(state: AgentState, started: float) -> dict:
    """对话删除指标巡检规则：按指标 + 可选范围/比较符/阈值/连续天数匹配。"""
    if not _actor_can_manage(state):
        return _action_result(
            state, started, "指标巡检规则为全局配置，仅管理员可用。", ok=False, summary="无权限删除巡检规则"
        )
    from app.core import metric_alerts

    params = state.get("action_params") or {}
    metric = str(params.get("metric") or "").strip().lower()
    scope_type = str(params.get("scope_type") or "all").strip().lower()
    scope_value = str(params.get("scope_value") or "").strip()
    op = str(params.get("op") or "").strip().lower()
    try:
        value = float(params.get("value") or 0)
    except (TypeError, ValueError):
        value = 0.0
    try:
        consecutive = int(params.get("consecutive") or 0)
    except (TypeError, ValueError):
        consecutive = 0
    if metric not in metric_alerts.METRICS:
        return _action_result(
            state,
            started,
            "没太听明白要删除哪条预警。可以这样说：「删除线索成本连续 3 天超过 120 的预警」或「取消抖音 ROI 预警」。",
            ok=False,
            summary="巡检规则参数不完整",
        )
    try:
        rows = metric_alerts.list_rules()
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取巡检规则失败：%s", exc)
        return _action_result(state, started, f"读取巡检规则失败：{exc}", ok=False, summary="读取巡检规则失败")
    matches = []
    for rule in rows:
        if rule.get("metric") != metric:
            continue
        if scope_type in {"channel", "plan"} and (
            rule.get("scope_type") != scope_type or (rule.get("scope_value") or "") != scope_value
        ):
            continue
        if op and rule.get("op") != op:
            continue
        if value > 0 and abs(float(rule.get("threshold") or 0) - value) > 1e-6:
            continue
        if consecutive > 0 and int(rule.get("consecutive_days") or 1) != consecutive:
            continue
        matches.append(rule)
    if not matches:
        existing = "\n".join(
            f"- {rule.get('name')}：{metric_alerts.describe_rule(rule)}（{'启用' if rule.get('enabled', True) else '停用'}）"
            for rule in rows[:6]
        ) or "当前还没有任何巡检规则"
        return _action_result(
            state,
            started,
            f"没有找到匹配的{metric_alerts.METRICS[metric]['label']}预警规则，未删除任何内容。\n\n当前规则：\n{existing}",
            ok=False,
            summary="未找到匹配巡检规则",
        )
    deleted: list[dict[str, Any]] = []
    failed = 0
    for rule in matches:
        try:
            if metric_alerts.delete_rule(str(rule["id"])):
                deleted.append(rule)
            else:
                failed += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("删除巡检规则失败 %s：%s", rule.get("id"), exc)
            failed += 1
    if not deleted:
        return _action_result(state, started, "巡检规则删除失败，请稍后重试或到数据源页「指标异常巡检」里删除。", ok=False, summary="删除巡检规则失败")
    lines = "\n".join(
        f"- {rule.get('name')}：{metric_alerts.describe_rule(rule)}" for rule in deleted
    )
    report = f"已删除 {len(deleted)} 条巡检规则：\n\n{lines}\n\n需要时可以直接说「加一条预警：线索成本连续 3 天超过 120」重新添加。"
    if failed:
        report += f"\n\n另有 {failed} 条规则删除失败，请稍后重试或到数据源页「指标异常巡检」里处理。"
    return _action_result(
        state,
        started,
        report,
        name=str(deleted[0].get("name") or ""),
        summary=f"删除 {len(deleted)} 条巡检规则",
    )


def action_node(state: AgentState) -> dict:
    """对话动作：创建技能 / 创建定时任务 / 通过任务标识操作任务 / 设置与删除目标 / 添加与删除巡检规则 / 预算建议。"""
    started = time.perf_counter()
    action_type = str(state.get("action_type") or "")
    if action_type == "create_task":
        return _action_create_task(state, started)
    if action_type == "create_skill":
        return _action_create_skill(state, started)
    if action_type == "budget_review":
        return _action_budget_review(state, started)
    if action_type == "scriptize_task":
        return _action_scriptize_task(state, started)
    if action_type == "set_target":
        return _action_set_target(state, started)
    if action_type == "delete_target":
        return _action_delete_target(state, started)
    if action_type == "create_alert_rule":
        return _action_create_alert_rule(state, started)
    if action_type == "delete_alert_rule":
        return _action_delete_alert_rule(state, started)
    if action_type == "create_playbook":
        return _action_create_playbook(state, started)
    if action_type == "run_playbook":
        return _action_run_playbook(state, started)
    if action_type == "list_playbooks":
        return _action_list_playbooks(state, started)
    if action_type == "delete_playbook":
        return _action_delete_playbook(state, started)
    if action_type == "save_playbook_from_session":
        return _action_save_playbook_from_session(state, started)
    if action_type in {"run_task", "enable_task", "disable_task", "view_task", "update_task"}:
        return _action_task_command(state, started)
    return _action_result(state, started, "暂不支持这个操作。", ok=False, summary="未知动作")


# ---------------------------------------------------------------- 预算建议
def _fmt_metric_text(value: Any) -> str:
    """报告里的指标文本：数值按 :g 展示，None 显示为 —。"""
    return f"{float(value):g}" if isinstance(value, (int, float)) else "—"


def _action_budget_review(state: AgentState, started: float) -> dict:
    """对话里的预算建议：计划级降/观察/稳/加四档（确定性规则，只读）。"""
    from app.core import budget_advice

    try:
        result = budget_advice.build_suggestions(days=7)
    except Exception as exc:  # noqa: BLE001 - 数据库不可用等
        return _action_result(
            state, started, f"预算建议生成失败：{exc}", ok=False, summary="预算建议失败"
        )
    items = [item for item in result.get("items") or []]
    summary = result.get("summary") or {}
    if not items:
        return _action_result(
            state,
            started,
            "近 7 天没有窗口内消耗的计划，暂时给不出预算建议。",
            summary="暂无预算数据",
        )

    def _entry(item: dict) -> str:
        metrics = item.get("metrics") or {}
        reasons = "；".join(item.get("reasons") or [])
        impact = "；".join(item.get("impact") or [])
        return (
            f"- **{item.get('action_label')}** · {item.get('channel_label')} · {item.get('plan_name')}："
            f"ROI {_fmt_metric_text(metrics.get('roi'))}、CPL ¥{_fmt_metric_text(metrics.get('cpl'))}"
            f"——{reasons}（建议：{impact}）"
        )

    reduce_items = [item for item in items if item.get("action") == "reduce"]
    scale_items = [item for item in items if item.get("action") == "scale"]
    watch_count = int(summary.get("watch") or 0)
    hold_count = int(summary.get("hold") or 0)

    lines = ["近 7 天计划级预算建议（只读，调整需在投放平台人工执行）："]
    if reduce_items:
        lines.append(f"\n**降预算 {len(reduce_items)} 条**")
        lines.extend(_entry(item) for item in reduce_items[:5])
    if scale_items:
        lines.append(f"\n**加预算 {len(scale_items)} 条**")
        lines.extend(_entry(item) for item in scale_items[:5])
    if watch_count or hold_count:
        lines.append(
            f"\n其余：观察 {watch_count} 条（信号矛盾或样本太小，先别动）、保持 {hold_count} 条（指标正常区间）。"
        )
    lines.append("\n完整理由与预期影响见数据看板「今日预算建议」。")

    return _action_result(
        state, started, "\n".join(lines), name="预算建议", summary="预算建议已生成"
    )


# ---------------------------------------------------------------- 自定义流程
def _resolve_playbook(state: AgentState, playbooks) -> dict[str, Any] | None:
    """按 state 里的 id / 名称 / 最近使用解析流程（限本人归属）。"""
    owner = str(state.get("user_id") or "").strip()
    playbook_id = str(state.get("action_playbook_id") or "").strip()
    if playbook_id:
        found = playbooks.get_playbook(playbook_id, owner_id=owner)
        if found is not None:
            return found
    name = str(state.get("action_playbook_name") or state.get("action_question") or "").strip()
    if name:
        found = playbooks.find_by_name(name, owner_id=owner)
        if found is not None:
            return found
    # 「按上次的流程」：本人最近使用的流程
    mine = playbooks.list_playbooks(owner_id=owner)
    for item in mine:
        if item.get("last_used_at"):
            return item
    return (mine or [None])[0] if mine else None


def _action_create_playbook(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    name = str(state.get("action_playbook_name") or state.get("action_question") or "").strip()
    steps = [str(step) for step in (state.get("action_playbook_steps") or []) if str(step).strip()]
    if len(steps) < 2:
        return _action_result(
            state,
            started,
            "我在记流程，但没拆出至少两个步骤。可以这样告诉我："
            "「记住流程：名字，第一步……，第二步……，第三步……」，"
            "或者「先把刚才的问答保存为流程」直接沉淀当前会话。",
            ok=False,
            summary="流程步骤不足",
        )
    try:
        created = playbooks.create_playbook(
            name or steps[0][:16],
            steps,
            owner_id=str(state.get("user_id") or ""),
            source="chat",
        )
    except playbooks.PlaybookError as exc:
        return _action_result(state, started, str(exc), ok=False, summary="流程创建失败")

    lines = "\n".join(
        f"{index + 1}. {step}" for index, step in enumerate(created["steps"])
    )
    report = (
        f"已记住流程「{created['name']}」，共 {len(created['steps'])} 步：\n\n{lines}\n\n"
        f"以后说「执行{created['name']}流程」，或直接提到「{created['name']}」，"
        "我就按这套步骤逐步执行并汇总成一份报告。"
    )
    return _action_result(
        state, started, report, name=created["name"], summary="流程已记住"
    )


def _action_run_playbook(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    playbook = _resolve_playbook(state, playbooks)
    if playbook is None:
        available = playbooks.list_playbooks(owner_id=str(state.get("user_id") or ""))
        hint = (
            "、".join(item["name"] for item in available[:5]) or "还没有保存过流程"
        )
        return _action_result(
            state,
            started,
            f"没找到要执行的流程。当前可用的流程：{hint}。"
            "也可以先说「记住流程：名字，第一步……第二步……」教我一个。",
            ok=False,
            summary="流程不存在",
        )
    if not playbook.get("enabled", True):
        return _action_result(
            state,
            started,
            f"流程「{playbook['name']}」当前已停用，请到流程管理启用后再执行。",
            ok=False,
            summary="流程已停用",
        )

    def _progress(index: int, total: int, step: str, done: bool) -> None:
        # 流式入口：把每步的开始/结束作为思考增量推给前端，非流式调用是空操作
        stream_bus.thinking(
            f"{'✔' if done else '▶'} 步骤 {index + 1}/{total}：{step[:40]}"
        )

    result = playbooks.run_playbook(
        playbook,
        user_id=str(state.get("user_id") or ""),
        playbook_depth=int(state.get("playbook_depth") or 0),
        on_step=_progress,
    )
    info = result.get("playbook") or {}
    return {
        **_answer_model_patch(),
        "report": result.get("report") or "",
        "intent": "in_scope",
        "intent_title": result.get("intent_title") or f"流程「{playbook['name']}」执行完成",
        "intent_reason": result.get("intent_reason") or f"按自定义流程「{playbook['name']}」执行",
        "sql": "",
        "sql_valid": True,
        "time_matched": True,
        "playbook": info,
        "trace": _append_trace(
            state,
            "action",
            started,
            f"流程「{playbook['name']}」{len(info.get('steps') or [])} 步"
            f"（失败 {info.get('failed') or 0} 步）",
        ),
    }


def _action_list_playbooks(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    items = playbooks.list_playbooks(owner_id=str(state.get("user_id") or ""))
    if not items:
        return _action_result(
            state,
            started,
            "你还没有保存任何流程。可以说「记住流程：名字，第一步……第二步……」教我一个，"
            "或者说「把刚才的问答保存为流程」沉淀当前会话。",
            summary="暂无流程",
        )
    lines = "\n".join(
        f"- {item['name']}（{len(item['steps'])} 步，已用 {item['use_count']} 次，"
        f"{'启用' if item.get('enabled', True) else '停用'}）"
        for item in items[:10]
    )
    return _action_result(state, started, f"当前保存了 {len(items)} 个流程：\n\n{lines}", summary="流程列表")


def _action_delete_playbook(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    name = str(state.get("action_playbook_name") or state.get("action_question") or "").strip()
    owner = str(state.get("user_id") or "")
    target = None
    if name:
        target = playbooks.find_by_name(name, owner_id=owner)
    if target is None:
        mine = playbooks.list_playbooks(owner_id=owner)
        if len(mine) == 1:
            target = mine[0]
    if target is None:
        return _action_result(
            state,
            started,
            "没找到要删除的流程。可以先说「流程列表」看看已保存的流程名。",
            ok=False,
            summary="流程不存在",
        )
    playbooks.delete_playbook(target["id"], owner_id=owner)
    return _action_result(
        state, started, f"已删除流程「{target['name']}」。", summary="流程已删除"
    )


def _action_save_playbook_from_session(state: AgentState, started: float) -> dict:
    from app.core import playbooks

    session_id = str(state.get("session_id") or "").strip()
    if not session_id:
        return _action_result(
            state,
            started,
            "当前对话还没有会话记录，无法沉淀流程。先正常问几轮问题后再保存。",
            ok=False,
            summary="缺少会话记录",
        )
    try:
        created = playbooks.save_recent_as_playbook(
            session_id,
            str(state.get("user_id") or ""),
            name=str(state.get("action_question") or "").strip(),
        )
    except playbooks.PlaybookError as exc:
        return _action_result(state, started, str(exc), ok=False, summary="沉淀失败")

    lines = "\n".join(
        f"{index + 1}. {step}" for index, step in enumerate(created["steps"])
    )
    return _action_result(
        state,
        started,
        f"已把刚才的问答沉淀为流程「{created['name']}」：\n\n{lines}\n\n"
        f"以后说「执行{created['name']}流程」即可一键重跑这套步骤。",
        name=created["name"],
        summary="流程已沉淀",
    )


# 对外别名：nodes.py 再导出为 _last_turn，兼容测试 monkeypatch nodes._last_turn
_last_turn = _last_turn_impl
