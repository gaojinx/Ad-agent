"""定时任务 AI 故障修复。

流程：读取任务配置、最近错误、运行历史和脚本 → 让模型给出诊断与修复动作 →
后端只执行白名单内的安全修复（启动本地模拟数据源 / 重写并校验脚本 / 重试任务）。
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.config import BASE_DIR, get_settings
from app.core import scheduler

logger = logging.getLogger("ad_agent.task_repair")

_MOCK_LOCK = threading.Lock()
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_PERMANENT_ERROR_HINTS = (
    "积分不足",
    "余额不足",
    "模型未配置",
    "未配置模型",
    "没有可用模型",
    "access_token invalid",
    "invalid token",
    "unauthorized",
    "forbidden",
    "权限不足",
    "无权限",
    "令牌无效或已过期",
    "刷新令牌不存在或已过期",
    "未配置哔哩哔哩",
    "任务不存在",
)
_TRANSIENT_ERROR_HINTS = (
    "timeout",
    "timed out",
    "超时",
    "connection",
    "连接",
    "refused",
    "reset",
    "temporar",
    "temporarily",
    "429",
    "502",
    "503",
    "504",
    "rate limit",
    "限流",
    "network",
    "网络",
    "winerror",
    "econn",
    "remote end closed",
)


class TaskRepairError(RuntimeError):
    """AI 修复的业务错误（直接展示给用户）。"""


def _parse_json_reply(raw: str) -> dict[str, Any]:
    from app.core.llm import extract_json_any

    text = (raw or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        import re

        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S)
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError:
            data = extract_json_any(raw)
    if not isinstance(data, dict):
        raise ValueError("模型没有返回 JSON 对象")
    return data


def _endpoint_reachable(base_url: str, timeout: float = 1.2) -> bool:
    raw = (base_url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    host = parsed.hostname
    if not host:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _run_context(task: dict[str, Any]) -> dict[str, Any]:
    error = str(task.get("last_error") or task.get("script_error") or "").strip()
    mode = str(task.get("execution_mode") or "smart")
    sync = task.get("sync") if isinstance(task.get("sync"), dict) else None
    facts: dict[str, Any] = {
        "mode": mode,
        "last_execution": str(task.get("last_execution") or ""),
        "script_status": str(task.get("script_status") or ""),
        "script_error": str(task.get("script_error") or ""),
        "script_present": bool(task.get("script")),
        "needs_script_repair": False,
    }
    script = task.get("script")
    if isinstance(script, dict) and script.get("code"):
        facts["needs_script_repair"] = bool(
            mode == "script"
            or task.get("script_status") == "failed"
            or task.get("last_execution") in {"script", "script_fallback"}
            or task.get("script_error")
        )
    if sync:
        source = str(sync.get("source") or "")
        facts["sync"] = {
            "source": source,
            "table_name": str(sync.get("table_name") or ""),
            "display_name": str(sync.get("display_name") or ""),
            "lookback_days": sync.get("lookback_days"),
        }
        settings = get_settings()
        if source == "mock_oceanengine":
            base_url = str(settings.mock_oe_base_url or "").rstrip("/")
            reachable = _endpoint_reachable(base_url)
            facts["mock"] = {
                "source": source,
                "base_url": base_url,
                "unreachable": not reachable,
            }
        elif source == "oceanengine":
            facts["oceanengine"] = {
                "base_url": str(settings.oceanengine_base_url or ""),
                "token_configured": bool(str(settings.oceanengine_access_token or "").strip()),
                "advertiser_configured": bool(str(settings.oceanengine_advertiser_id or "").strip()),
            }
        elif source == "bilibili":
            facts["bilibili"] = {
                "base_url": str(settings.bilibili_base_url or ""),
                "client_configured": bool(str(settings.bilibili_client_id or "").strip()),
                "token_configured": bool(
                    str(settings.bilibili_access_token or "").strip()
                    or str(settings.bilibili_refresh_token or "").strip()
                ),
                "refresh_token_configured": bool(
                    str(settings.bilibili_refresh_token or "").strip()
                ),
                "account_ids_configured": bool(
                    str(settings.bilibili_account_ids or "").strip()
                ),
                "subject_configured": bool(
                    str(settings.bilibili_subject_type or "").strip()
                    and str(settings.bilibili_subject_id or "").strip()
                ),
            }
    facts["error"] = error[:600]
    try:
        runs = scheduler.list_runs(str(task.get("id") or ""), limit=6)
    except Exception:  # noqa: BLE001 - 运行历史读取失败不阻塞诊断
        runs = []
    facts["recent_runs"] = [
        {
            "status": item.get("status"),
            "execution": item.get("execution"),
            "error": str(item.get("error") or "")[:300],
            "finished_at": item.get("finished_at"),
        }
        for item in runs[:4]
    ]
    return facts


def _looks_permanent(error: str) -> bool:
    text = (error or "").lower()
    return any(hint.lower() in text for hint in _PERMANENT_ERROR_HINTS)


def _looks_retryable(task: dict[str, Any], facts: dict[str, Any]) -> bool:
    error = str(facts.get("error") or "")
    if _looks_permanent(error):
        return False
    if facts.get("mock", {}).get("unreachable"):
        return True
    if not error:
        return str(task.get("last_status") or "") == "failed"
    return any(hint in error.lower() for hint in _TRANSIENT_ERROR_HINTS) or str(
        task.get("last_status") or ""
    ) == "failed"


def _fallback_analysis(
    task: dict[str, Any], facts: dict[str, Any], reason: str = ""
) -> dict[str, Any]:
    error = str(facts.get("error") or "未知错误")
    prefix = f"{reason}；" if reason else ""
    if facts.get("mock", {}).get("unreachable"):
        return {
            "diagnosis": f"{prefix}数据同步源 mock_oceanengine 无法连接（{error}），通常是本地巨量模拟数据源服务未启动。",
            "action": "start_mock_service",
            "fix_summary": "启动本地巨量模拟数据源服务，然后重新执行同步任务",
            "suggestion": "修复后会自动重试任务；若仍失败，请查看任务错误详情。",
            "script_code": "",
        }
    if _looks_permanent(error):
        return {
            "diagnosis": f"{prefix}任务失败原因需要人工处理：{error}",
            "action": "manual",
            "fix_summary": "",
            "suggestion": "请先处理积分、模型配置或凭证权限问题，再重新运行任务。",
            "script_code": "",
        }
    if facts.get("needs_script_repair"):
        return {
            "diagnosis": f"{prefix}任务脚本执行失败：{error}",
            "action": "manual",
            "fix_summary": "",
            "suggestion": "当前无法调用 AI 改写脚本，请检查模型配置后再次点击「AI 修复」，或到任务页重新生成脚本。",
            "script_code": "",
        }
    if _looks_retryable(task, facts):
        return {
            "diagnosis": f"{prefix}任务执行遇到临时性错误：{error}",
            "action": "retry_task",
            "fix_summary": "重新执行任务验证是否恢复",
            "suggestion": "若重复失败，请检查数据源、网络或模型服务状态。",
            "script_code": "",
        }
    return {
        "diagnosis": f"{prefix}任务执行失败：{error}",
        "action": "manual",
        "fix_summary": "",
        "suggestion": "请根据错误信息检查任务配置后重试。",
        "script_code": "",
    }


def _ask_ai_for_diagnosis(
    task: dict[str, Any],
    facts: dict[str, Any],
    owner: str,
) -> dict[str, Any]:
    from app.core.llm import llm_client

    if not llm_client.available:
        return _fallback_analysis(task, facts, "AI 模型未配置")

    if owner:
        try:
            from app.core import credits

            credits.ensure_can_use(owner)
        except Exception as exc:  # noqa: BLE001 - 余额不足/存储异常统一转成中文业务错误
            raise TaskRepairError(str(exc) or "积分不足，请联系超级管理员分配积分") from exc

    script = task.get("script") if isinstance(task.get("script"), dict) else {}
    script_code = str(script.get("code") or "")[:14000]
    columns = ", ".join(str(item) for item in (task.get("last_columns") or [])[:30])
    facts_text = json.dumps(facts, ensure_ascii=False, default=str)[:8000]
    system = (
        "你是 Ad-agent 的定时任务故障诊断与修复专家。"
        "请根据任务配置、最近错误、运行历史和环境事实判断根因，"
        "并从安全动作白名单中选择最合适的一项。只输出一个 JSON 对象，不要 Markdown 或解释。"
    )
    user = f"""任务名称：{task.get("name", "")}
任务问题：{task.get("question", "")}
执行模式：{task.get("execution_mode", "smart")}
最近错误：{facts.get("error", "")}
最近输出列：{columns or "（无）"}

环境事实（JSON）：
{facts_text}

当前 Python 脚本（仅当任务有脚本时提供）：
{script_code or "（无）"}

可选 action 及要求：
1. start_mock_service：仅当 sync.source 为 mock_oceanengine 且本地模拟服务不可达时使用；后端会启动服务并重试任务。
2. repair_script：仅当任务使用脚本通道、脚本校验失败或上次脚本执行失败时使用；必须返回完整可运行的 script_code。
3. retry_task：临时性网络/超时/服务波动，或其他可重试故障；后端会重新执行任务。
4. manual：积分不足、模型未配置、真实平台凭证错误等需要人工处理的场景；不要自动重试。

repair_script 的脚本硬性要求：
- 必须定义顶层函数 def run(ctx)，只输出完整 Python 代码。
- 脚本只负责取数并输出 rows / columns（不要写 report、不要拼 Markdown 报告或分析结论，分析由 AI 在运行时根据 rows 生成）。
- 不能 import；不能读写文件、访问网络、调用 eval/exec/open/getattr/type/globals/locals；不能使用 __ 开头的名称或属性；不要使用 .format() / .format_map()；不能使用 datetime/re/json/math 等未注入模块。
- 不能依赖当前时间或数据库当前日期，必须用 ctx["start"]/ctx["end"]，SQL 日期参数用 :start / :end。
- SQL 只能查 ad_plan / ad_creative / ad_stat 等白名单表，不要 SELECT *。
- return {{"columns": [...], "rows": [...], "truncated": False, "date_start": ctx["start"], "date_end": ctx["end"]}}。
- columns 必须和 rows 字段一致；rows 最多 200 行；最多 100 行代码。

只输出 JSON：
{{"diagnosis": "中文根因判断", "action": "start_mock_service|repair_script|retry_task|manual", "fix_summary": "中文修复动作说明", "suggestion": "中文下一步建议", "script_code": "仅 repair_script 时返回完整脚本，否则为空字符串"}}"""
    try:
        raw = llm_client.chat(
            system,
            user,
            json_mode=True,
            temperature=0.1,
            max_tokens=6000,
        )
    except Exception as exc:  # noqa: BLE001 - AI 异常时降级到内置诊断
        logger.warning("task %s ai fix chat failed: %s", task.get("id", ""), exc)
        return _fallback_analysis(task, facts, "AI 模型调用失败")

    if owner:
        try:
            from app.core import credits

            credits.bill_ai_usage(
                owner,
                getattr(llm_client, "last_usage", None),
                model_info=getattr(llm_client, "last_call_model", None),
                note="定时任务 AI 故障修复",
            )
        except Exception as exc:  # noqa: BLE001 - 计费失败不打断修复
            logger.warning(
                "定时任务 AI 修复计费失败 user=%s task=%s：%s",
                owner,
                task.get("id", ""),
                exc,
            )
    try:
        data = _parse_json_reply(raw)
    except Exception as exc:  # noqa: BLE001 - 模型输出异常时降级
        logger.warning("task %s ai fix parse failed: %s", task.get("id", ""), exc)
        return _fallback_analysis(task, facts, "AI 返回内容无法解析")
    diagnosis = str(data.get("diagnosis") or "").strip()[:1200]
    if not diagnosis:
        fallback = _fallback_analysis(task, facts)
        diagnosis = fallback["diagnosis"]
    return {
        "diagnosis": diagnosis,
        "action": str(data.get("action") or "").strip().lower(),
        "fix_summary": str(data.get("fix_summary") or "").strip()[:600],
        "suggestion": str(data.get("suggestion") or "").strip()[:600],
        "script_code": str(data.get("script_code") or "").strip(),
        "ai_used": True,
    }


def _choose_action(
    task: dict[str, Any],
    facts: dict[str, Any],
    analysis: dict[str, Any],
    allow_script_fix: bool,
) -> str:
    error = str(facts.get("error") or "")
    allowed: list[str] = []
    if facts.get("mock", {}).get("unreachable"):
        allowed.append("start_mock_service")
    if (
        facts.get("needs_script_repair")
        and allow_script_fix
        and str(analysis.get("script_code") or "").strip()
    ):
        allowed.append("repair_script")
    if _looks_retryable(task, facts):
        allowed.append("retry_task")
    raw = str(analysis.get("action") or "").strip().lower()
    if raw in allowed:
        return raw
    # AI 不可用或选择不合适时，用确定性诊断兜底（仅选择安全动作）
    fallback = _fallback_analysis(task, facts)
    fallback_action = str(fallback.get("action") or "manual")
    if fallback_action in allowed:
        return fallback_action
    if "start_mock_service" in allowed:
        return "start_mock_service"
    if "repair_script" in allowed:
        return "repair_script"
    if "retry_task" in allowed and not _looks_permanent(error):
        return "retry_task"
    return "manual"


def _ensure_mock_service(base_url: str) -> tuple[bool, str]:
    """确保本地巨量模拟数据源在运行；仅在 127.0.0.1/localhost 且未运行时拉起。"""
    with _MOCK_LOCK:
        if _endpoint_reachable(base_url):
            return True, "本地巨量模拟数据源服务已在运行"
        parsed = urlparse(base_url if "://" in base_url else f"http://{base_url}")
        host = parsed.hostname or ""
        if host not in _LOCAL_HOSTS:
            return False, "模拟数据源地址不是本机地址，无法自动启动服务"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        script_path = Path(BASE_DIR) / "scripts" / "mock_oceanengine_api.py"
        if not script_path.exists():
            return False, "找不到 scripts/mock_oceanengine_api.py，无法自动启动模拟数据源"
        settings = get_settings()
        env = os.environ.copy()
        env["MOCK_OE_PORT"] = str(port)
        env["MOCK_OE_TOKEN"] = str(settings.mock_oe_token or "demo-token")
        env["PYTHONIOENCODING"] = "utf-8"
        logs_dir = Path(BASE_DIR) / "logs"
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return False, f"创建日志目录失败：{exc}"
        log_path = logs_dir / "mock_oceanengine_service.log"
        creationflags = 0
        start_new_session = False
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            start_new_session = True
        try:
            with log_path.open("a", encoding="utf-8") as log_file:
                proc = subprocess.Popen(  # noqa: S603 - 固定脚本路径，非用户输入命令
                    [sys.executable, str(script_path)],
                    cwd=str(BASE_DIR),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    close_fds=True,
                    creationflags=creationflags,
                    start_new_session=start_new_session,
                )
        except OSError as exc:
            return False, f"启动模拟数据源服务失败：{exc}"
        deadline = time.time() + 8.0
        while time.time() < deadline:
            if _endpoint_reachable(base_url, timeout=0.6):
                logger.info("mock_oceanengine service started pid=%s port=%s", proc.pid, port)
                return True, "已启动本地巨量模拟数据源服务"
            if proc.poll() is not None:
                break
            time.sleep(0.25)
        return False, "启动模拟数据源服务超时，请查看 logs/mock_oceanengine_service.log"


def _apply_repaired_script(
    task: dict[str, Any], code: str
) -> dict[str, Any]:
    task_id = str(task.get("id") or "")
    scheduler._validate_python_code(code)
    existing = scheduler._normalize_script(task.get("script") or {}, task_id=task_id) or {}
    script = {
        **existing,
        "version": scheduler.SCRIPT_VERSION,
        "language": "python",
        "code": code,
        "file": scheduler._script_rel_path(task_id),
        "date_rule": existing.get("date_rule") or "question",
        "date_start": existing.get("date_start") or "",
        "date_end": existing.get("date_end") or "",
        "columns": list(existing.get("columns") or []),
        "source_question": str(task.get("question") or "")[:500],
        "created_at": scheduler._now().isoformat(timespec="seconds"),
        "validated_at": "",
        "sample_rows": 0,
        "sample_report": "",
    }
    # 先落盘再实跑：脚本通道以 config/task_scripts/{task_id}.py 文件为准
    scheduler._write_script_file(task_id, code)
    report, columns, rows, _truncated, start, end = scheduler._execute_script(task, script)
    sample_report = (
        report
        or scheduler._fallback_script_report(task, columns, rows, start, end)
    )
    script.update(
        {
            "columns": columns or script.get("columns") or [],
            "validated_at": scheduler._now().isoformat(timespec="seconds"),
            "sample_rows": len(rows),
            "sample_report": sample_report[:1600],
            "date_start": start.isoformat(),
            "date_end": end.isoformat(),
        }
    )
    updated = scheduler._update_task(
        task_id,
        script=script,
        script_status="ready",
        script_error="",
        last_columns=[str(item) for item in (columns or [])][:60],
    )
    if updated is None:
        raise TaskRepairError("脚本保存失败")
    return updated


def repair_task(
    task_id: str,
    user_id: str = "",
    allow_script_fix: bool = True,
) -> dict[str, Any]:
    """读取任务报错，调用 AI 诊断并执行安全修复；返回诊断与最新任务。"""
    task = scheduler.get_task(task_id)
    if task is None:
        raise TaskRepairError("定时任务不存在")
    error = str(task.get("last_error") or task.get("script_error") or "").strip()
    failed = str(task.get("last_status") or "") == "failed" or str(
        task.get("script_status") or ""
    ) == "failed"
    if not failed and not error:
        return {
            "fixed": False,
            "action": "none",
            "diagnosis": "任务当前没有失败记录，无需修复。",
            "fix_summary": "",
            "suggestion": "任务状态正常，可直接运行或等待下次调度。",
            "actions": [],
            "retried": False,
            "ai_used": False,
            "task": task,
        }

    owner = (user_id or scheduler.task_owner(task) or "").strip()
    facts = _run_context(task)
    analysis = _ask_ai_for_diagnosis(task, facts, owner)
    action = _choose_action(task, facts, analysis, allow_script_fix)
    diagnosis = str(analysis.get("diagnosis") or "").strip()
    fix_summary = str(analysis.get("fix_summary") or "").strip()
    suggestion = str(analysis.get("suggestion") or "").strip()
    actions: list[str] = []
    retried = False
    fixed = False
    updated = task

    if action == "start_mock_service":
        base_url = str(facts.get("mock", {}).get("base_url") or "")
        ok, message = _ensure_mock_service(base_url)
        actions.append(message)
        if not ok:
            action = "manual"
            if not suggestion:
                suggestion = message
        else:
            updated = scheduler.execute_task(task_id, trigger="ai_fix") or updated
            retried = True
            if updated.get("last_status") == "success":
                fixed = True
                actions.append("已重新执行任务，数据同步成功")
            else:
                actions.append(f"已重新执行任务，但仍失败：{updated.get('last_error') or '未知错误'}")
    elif action == "repair_script":
        code = str(analysis.get("script_code") or "").strip()
        if not code:
            action = "manual"
            actions.append("AI 未返回可用的修复脚本代码")
        else:
            try:
                updated = _apply_repaired_script(task, code)
                actions.append("已重写 Python 脚本并通过语法与静态安全校验")
            except Exception as exc:  # noqa: BLE001 - 校验/执行失败要反馈给用户
                logger.warning("task %s ai repaired script invalid: %s", task_id, exc)
                action = "manual"
                actions.append(f"AI 生成的脚本校验失败：{str(exc)[:300]}")
                if not suggestion:
                    suggestion = "请再次点击「AI 修复」或到任务页重新脚本化。"
            else:
                mode = str(updated.get("execution_mode") or task.get("execution_mode") or "smart")
                if mode == "script" or task.get("script_status") == "failed":
                    updated = scheduler.execute_task(task_id, trigger="ai_fix") or updated
                    retried = True
                    if updated.get("last_status") == "success":
                        fixed = True
                        actions.append("已重新执行脚本任务，验证通过")
                    else:
                        actions.append(
                            f"脚本已修复，但任务重新执行仍失败：{updated.get('last_error') or '未知错误'}"
                        )
    elif action == "retry_task":
        updated = scheduler.execute_task(task_id, trigger="ai_fix") or updated
        retried = True
        if updated.get("last_status") == "success":
            fixed = True
            actions.append("已重新执行任务，执行成功")
        else:
            actions.append(f"已重新执行任务，但仍失败：{updated.get('last_error') or '未知错误'}")
    else:
        action = "manual"
        actions.append("未自动改动任务，等待人工处理")
        if not suggestion and not allow_script_fix and facts.get("needs_script_repair"):
            suggestion = "脚本任务修复仅超级管理员可用，请联系超级管理员处理。"

    return {
        "fixed": fixed,
        "action": action,
        "diagnosis": diagnosis,
        "fix_summary": fix_summary,
        "suggestion": suggestion,
        "actions": actions,
        "retried": retried,
        "ai_used": bool(analysis.get("ai_used", False)),
        "task": updated,
    }
