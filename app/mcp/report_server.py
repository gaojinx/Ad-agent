"""MCP Server：把语义层瘦工具暴露为 MCP 协议（stdio / streamable-http）。

两种运行形态：
1. 本地 stdio（外部 AI 会话（如 Claude Code）直接拉起）：
   command: <项目 .venv 的 python>  args: -m app.mcp.report_server
2. 由网关托管 streamable-http（app/gateway/router.py 挂载）：
   网关中间件完成 Key 鉴权后，把「角色 + 会话名」经 contextvar 注入本 server，
   GovernedServer 在协议层执行白名单过滤 / 限流 / 审计。

角色与治理上下文经 contextvar 传递：
- current_role     网关按 Key 解析的角色；stdio 本地直连默认 analyst
- current_session  会话名；默认 "stdio:local"（本地受信进程，跳过限流但保留审计）
"""

from __future__ import annotations

import contextvars
import json
import time
from typing import Any

from mcp.server.mcpserver import MCPServer

from app.mcp import data_tools, report_tools

current_role: contextvars.ContextVar[str] = contextvars.ContextVar(
    "mcp_report_role", default=report_tools.DEFAULT_ROLE
)
current_session: contextvars.ContextVar[str] = contextvars.ContextVar(
    "mcp_session", default="stdio:local"
)


class GovernedServer(MCPServer):
    """在 MCP 协议层执行网关策略：tools/list 按角色收敛，tools/call 过策略链。

    策略实现复用 app.gateway.policy / ratelimit / audit，与进程内 facade 完全同源，
    保证「每个会话/角色只看到被允许的工具」在 stdio / HTTP / 进程内三条路一致。
    """

    def _policy(self):
        # 延迟导入避免「语义层/网关 ↔ server」的模块级循环
        from app.gateway import policy as gateway_policy

        return gateway_policy

    async def list_tools(self):  # noqa: D102 - 覆盖 SDK 方法（按角色收敛可见工具）
        policy = self._policy()
        allowed = set(policy.allowed_tools(current_role.get()))
        tools = await super().list_tools()
        if not allowed:
            return []
        return [tool for tool in tools if tool.name in allowed]

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None):
        from app.config import get_settings
        from app.core import ratelimit
        from app.gateway import audit, policy

        role = current_role.get()
        session = current_session.get()
        started = time.perf_counter()
        ok = False
        error = ""
        version: int | None = None
        try:
            policy.check_tool(role, name)
            version = policy.semantic_version_safe()
            # 本地 stdio 直连（受信进程）不限流；网关会话按 Key 限流
            if session != "stdio:local":
                limit_per_min = int(get_settings().mcp_gateway_rate_per_min or 0)
                if limit_per_min > 0:
                    allowed, _remaining = ratelimit.rate_limiter.hit(
                        f"mcp_gateway:{session}", limit_per_min, 60
                    )
                    if not allowed:
                        raise policy.PolicyError(
                            f"触发网关限流：每会话每分钟最多 {limit_per_min} 次工具调用"
                        )
            result = await super().call_tool(name, arguments, context)
            ok = not getattr(result, "is_error", False)
            return result
        except policy.PolicyError as exc:
            error = str(exc)
            from mcp.types import CallToolResult, TextContent

            return CallToolResult(
                content=[TextContent(type="text", text=f"网关拒绝：{exc}")], isError=True
            )
        except Exception as exc:  # 工具内部异常交给 SDK 语义，但审计必须记录
            error = str(exc)[:300]
            raise
        finally:
            audit.log_tool_call(
                session=session,
                role=role,
                tool=name,
                ok=ok,
                latency_ms=int((time.perf_counter() - started) * 1000),
                error=error,
                semantic_version=version,
                args_digest=f"{name}|{json.dumps(arguments, ensure_ascii=False, default=str)[:160]}",
            )


def build_server() -> MCPServer:
    """构建并注册瘦工具的 MCP server（网关托管与 stdio 共用）。"""
    instance = GovernedServer(
        name="ad-reports",
        title="投放数仓报表与数据服务",
        description=(
            "短视频投放数仓 MCP 服务：语义层报表工具（list_reports_tool / get_report_schema_tool / query_report_tool / "
            "get_semantic_version_tool）与数据库工具（list_data_sources_tool / get_data_schema_tool / query_ad_stat_tool / "
            "query_ad_plan_tool / query_ad_creative_tool / query_imported_data_tool / get_metric_definitions_tool）。"
            "指标口径与权限由语义层声明式定义，所有查询走只读引擎。"
        ),
    )

    @instance.tool(name="list_reports_tool", description=report_tools.TOOL_DESCRIPTIONS["list_reports_tool"])
    def list_reports_tool() -> str:
        reports = report_tools.list_reports_impl(role=current_role.get())
        return json.dumps(reports, ensure_ascii=False)

    @instance.tool(
        name="get_report_schema_tool",
        description=report_tools.TOOL_DESCRIPTIONS["get_report_schema_tool"],
    )
    def get_report_schema_tool(report: str) -> str:
        schema = report_tools.get_report_schema_impl(report, role=current_role.get())
        return json.dumps(schema, ensure_ascii=False)

    @instance.tool(name="query_report_tool", description=report_tools.TOOL_DESCRIPTIONS["query_report_tool"])
    def query_report_tool(
        report: str,
        metrics: list[str] | None = None,
        dimensions: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        date_start: str = "",
        date_end: str = "",
        order_by: str = "",
        limit: int = 100,
    ) -> str:
        from app.semantic import SemanticError

        try:
            result = report_tools.query_report_impl(
                report,
                metrics=metrics,
                dimensions=dimensions,
                filters=[item for item in (filters or []) if isinstance(item, dict)],
                date_start=date_start,
                date_end=date_end,
                order_by=order_by,
                limit=limit,
                role=current_role.get(),
            )
            return json.dumps(result, ensure_ascii=False)
        except SemanticError as exc:
            # 语义层拒绝（未知引用/越权/日期非法）作为错误结果返回，AI 可读后修正重试
            raise RuntimeError(f"query_report_tool 被语义层拒绝：{exc}") from exc

    @instance.tool(
        name="get_semantic_version_tool",
        description=report_tools.TOOL_DESCRIPTIONS["get_semantic_version_tool"],
    )
    def get_semantic_version_tool() -> str:
        return json.dumps(report_tools.get_semantic_version_impl(), ensure_ascii=False)

    # ------------------------------------------------------------ 数据库工具（按数据域拆分）
    def _data_call(tool: str, args: dict[str, Any]) -> str:
        try:
            result = data_tools.call_data_tool(tool, args, role=current_role.get())
        except data_tools.DataToolError as exc:
            raise RuntimeError(f"{tool} 被拒绝：{exc}") from exc
        return json.dumps(result, ensure_ascii=False)

    @instance.tool(
        name="list_data_sources_tool",
        description=data_tools.TOOL_DESCRIPTIONS["list_data_sources_tool"],
    )
    def list_data_sources_tool() -> str:
        return _data_call("list_data_sources_tool", {})

    @instance.tool(
        name="get_data_schema_tool",
        description=data_tools.TOOL_DESCRIPTIONS["get_data_schema_tool"],
    )
    def get_data_schema_tool(data_type: str = "", table_name: str = "") -> str:
        return _data_call("get_data_schema_tool", {"data_type": data_type, "table_name": table_name})

    @instance.tool(
        name="query_ad_stat_tool",
        description=data_tools.TOOL_DESCRIPTIONS["query_ad_stat_tool"],
    )
    def query_ad_stat_tool(
        metrics: list[str] | None = None,
        dimensions: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        date_start: str = "",
        date_end: str = "",
        order_by: str = "",
        limit: int = 100,
        dry_run: bool = False,
    ) -> str:
        return _data_call(
            "query_ad_stat_tool",
            {
                "metrics": metrics or [],
                "dimensions": dimensions or [],
                "filters": [item for item in (filters or []) if isinstance(item, dict)],
                "date_start": date_start,
                "date_end": date_end,
                "order_by": order_by,
                "limit": limit,
                "dry_run": dry_run,
            },
        )

    @instance.tool(
        name="query_ad_plan_tool",
        description=data_tools.TOOL_DESCRIPTIONS["query_ad_plan_tool"],
    )
    def query_ad_plan_tool(
        fields: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        order_by: str = "",
        limit: int = 100,
        dry_run: bool = False,
    ) -> str:
        return _data_call(
            "query_ad_plan_tool",
            {
                "fields": fields or [],
                "filters": [item for item in (filters or []) if isinstance(item, dict)],
                "order_by": order_by,
                "limit": limit,
                "dry_run": dry_run,
            },
        )

    @instance.tool(
        name="query_ad_creative_tool",
        description=data_tools.TOOL_DESCRIPTIONS["query_ad_creative_tool"],
    )
    def query_ad_creative_tool(
        fields: list[str] | None = None,
        filters: list[dict[str, Any]] | None = None,
        order_by: str = "",
        limit: int = 100,
        dry_run: bool = False,
    ) -> str:
        return _data_call(
            "query_ad_creative_tool",
            {
                "fields": fields or [],
                "filters": [item for item in (filters or []) if isinstance(item, dict)],
                "order_by": order_by,
                "limit": limit,
                "dry_run": dry_run,
            },
        )

    @instance.tool(
        name="query_imported_data_tool",
        description=data_tools.TOOL_DESCRIPTIONS["query_imported_data_tool"],
    )
    def query_imported_data_tool(
        table_name: str,
        columns: list[str] | None = None,
        group_by: list[str] | None = None,
        aggregations: list[dict[str, Any]] | None = None,
        filters: list[dict[str, Any]] | None = None,
        date_column: str = "",
        date_start: str = "",
        date_end: str = "",
        order_by: str = "",
        limit: int = 100,
        dry_run: bool = False,
    ) -> str:
        return _data_call(
            "query_imported_data_tool",
            {
                "table_name": table_name,
                "columns": columns or [],
                "group_by": group_by or [],
                "aggregations": [item for item in (aggregations or []) if isinstance(item, dict)],
                "filters": [item for item in (filters or []) if isinstance(item, dict)],
                "date_column": date_column,
                "date_start": date_start,
                "date_end": date_end,
                "order_by": order_by,
                "limit": limit,
                "dry_run": dry_run,
            },
        )

    @instance.tool(
        name="get_metric_definitions_tool",
        description=data_tools.TOOL_DESCRIPTIONS["get_metric_definitions_tool"],
    )
    def get_metric_definitions_tool(metrics: list[str] | None = None) -> str:
        return _data_call("get_metric_definitions_tool", {"metrics": metrics or []})

    return instance


# 模块级单例：网关托管 / stdio 入口共用
server = build_server()


def main() -> None:
    """stdio 入口：python -m app.mcp.report_server"""
    server.run("stdio")


if __name__ == "__main__":
    main()
