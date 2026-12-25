"""网关 facade：进程内统一调用入口（站内 Agent / IM 机器人等受信会话）。

外部 AI 会话经 HTTP（router.py）进来，站内会话直接调本模块——两条路共用
同一套策略链，保证「每个会话/角色只看到被允许的工具」不因进程内外而漂移：

    角色/Key 解析 → 工具白名单 → 语义层版本校验 → 限流 → 瘦工具执行 → 审计

受信会话（站内 Agent）的角色由服务端代码写死传入（默认 agent），不经过 Key；
这也意味着 AI 无法自报角色提权。
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from app.config import get_settings
from app.core import ratelimit
from app.gateway import audit, policy
from app.mcp import data_tools, report_tools


class GatewayError(Exception):
    """网关拒绝（鉴权 / 白名单 / 限流 / 版本），message 面向 AI 可读可修正。"""


_RATE_KEY_PREFIX = "mcp_gateway:"


def _safe_limit(value: Any) -> int:
    try:
        return max(1, min(int(value or 100), 500))
    except (TypeError, ValueError):
        return 100


def _dispatch(tool: str, args: dict[str, Any], role: str) -> Any:
    if tool in data_tools.TOOL_NAMES:
        return data_tools.call_data_tool(tool, args, role=role)
    if tool == "list_reports_tool":
        return report_tools.list_reports_impl(role=role)
    if tool == "get_report_schema_tool":
        return report_tools.get_report_schema_impl(str(args.get("report") or ""), role=role)
    if tool == "query_report_tool":
        return report_tools.query_report_impl(
            str(args.get("report") or ""),
            metrics=args.get("metrics") or [],
            dimensions=args.get("dimensions") or [],
            filters=[item for item in (args.get("filters") or []) if isinstance(item, dict)],
            date_start=str(args.get("date_start") or ""),
            date_end=str(args.get("date_end") or ""),
            order_by=str(args.get("order_by") or ""),
            limit=_safe_limit(args.get("limit")),
            role=role,
            dry_run=bool(args.get("dry_run")),
        )
    if tool == "get_semantic_version_tool":
        return report_tools.get_semantic_version_impl()
    raise GatewayError(f"未知工具：{tool}，可用：{policy.ALL_TOOLS}")


def _args_digest(tool: str, args: dict[str, Any]) -> str:
    material = json.dumps({k: v for k, v in args.items() if k != "dry_run"}, ensure_ascii=False, sort_keys=True)
    return f"{tool}|{hashlib.sha256(material.encode('utf-8')).hexdigest()[:16]}"


def call_tool(
    tool: str,
    args: dict[str, Any] | None = None,
    *,
    role: str = "agent",
    session: str = "in-process",
    api_key: str = "",
    required_version: int | None = None,
) -> Any:
    """经过完整策略链调用一个瘦工具；被拒绝时抛 GatewayError / SemanticError。

    限流范围说明：只对「网关 Key 会话」按会话限流——外部 AI 会话的用量治理点。
    进程内受信调用（站内 Agent / 业务直查，无 Key）不占用网关限流配额：
    - 站内 Agent 有全局 agent_max_concurrency 并发闸与单轮超时兜底；
    - 业务直查（HTTP）入口有全局 IP 级写限流兜底；
    - 若不限流跳过，站内所有用户共享一个 "agent" 桶，语义通道一题消耗多次
      工具调用（目录+校验+执行），会把全站问答压到个位数题/分钟。
    审计对全部会话生效（含进程内）。
    """
    args = dict(args or {})
    started = time.perf_counter()
    version: int | None = None
    ok = False
    error = ""
    row_count: int | None = None
    try:
        # 1) 鉴权：外部会话必须持有效 Key（角色来自 Key 登记，不接受请求自报）；
        #    站内受信会话（未带 Key）直接使用服务端指定的 role。
        if api_key:
            from app.gateway import keys

            record = keys.find_key(api_key)
            if record is None:
                raise GatewayError("网关 Key 无效或已停用")
            role = record["role"]
            session = record["name"]
        # 2) 工具白名单
        policy.check_tool(role, tool)
        # 3) 版本管理
        version = policy.check_version(required_version)
        # 4) 限流：仅 Key 会话（见 docstring）
        if api_key:
            limit_per_min = int(get_settings().mcp_gateway_rate_per_min or 0)
            if limit_per_min > 0:
                allowed, _remaining = ratelimit.rate_limiter.hit(
                    f"{_RATE_KEY_PREFIX}{session}", limit_per_min, 60
                )
                if not allowed:
                    raise GatewayError(f"触发网关限流：每会话每分钟最多 {limit_per_min} 次工具调用")
        # 5) 执行 + 6) 审计
        result = _dispatch(tool, args, role)
        if isinstance(result, dict) and isinstance(result.get("rows"), list):
            row_count = len(result["rows"])
        ok = True
        return result
    except GatewayError as exc:
        error = str(exc)
        raise
    except policy.PolicyError as exc:
        error = str(exc)
        raise GatewayError(str(exc)) from exc
    finally:
        audit.log_tool_call(
            session=session,
            role=role,
            tool=tool,
            ok=ok,
            latency_ms=int((time.perf_counter() - started) * 1000),
            error=error,
            semantic_version=version,
            args_digest=_args_digest(tool, args),
            row_count=row_count,
        )


def tool_catalog(role: str = "agent", *, include_disabled: bool = False) -> list[dict[str, Any]]:
    """该角色可见的工具目录（AI 会话初始化时注入，只看到被允许且启用的工具）。

    include_disabled=True 仅供设置页管理接口读取完整目录（含停用状态与分组）。
    """
    disabled = policy.disabled_tools()
    candidates = set(policy.role_tools(role) if include_disabled else policy.allowed_tools(role))
    descriptions = {**report_tools.TOOL_DESCRIPTIONS, **data_tools.TOOL_DESCRIPTIONS}
    items: list[dict[str, Any]] = []
    for name in policy.ALL_TOOLS:
        if name not in candidates:
            continue
        category, category_label = policy.tool_group(name)
        items.append(
            {
                "name": name,
                "description": descriptions.get(name, ""),
                "category": category,
                "category_label": category_label,
                "enabled": name not in disabled,
            }
        )
    return items
