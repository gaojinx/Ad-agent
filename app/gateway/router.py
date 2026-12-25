"""网关 HTTP 面：MCP 协议托管 + Key/审计管理接口。

路径规划（与既有 /mcp/servers 的「MCP 客户端配置」接口互不冲突）：
- POST /mcp/report/mcp   MCP streamable-http 端点（外部 AI 会话接入，
                          Authorization: Bearer <网关Key> 或 X-MCP-Key 头）
- GET  /mcp/gateway/info      网关状态：角色/白名单/语义层版本/Key 摘要（设置令牌）
- GET/POST/PATCH/DELETE /mcp/gateway/keys...   Key 管理（设置令牌）
- GET  /mcp/gateway/audit     最近审计记录（设置令牌）
- GET/PUT /mcp/gateway/tools  内置工具目录与启停管理（超级管理员）
- GET  /mcp/gateway/catalog   角色可见工具目录（业务令牌）
- POST /mcp/gateway/query     进程内直查（业务令牌；站内前端/插件复用 facade 链路）

鉴权模型：MCP 协议端点按网关 Key 解析角色并在 ASGI 层注入（AI 无法自报角色）；
管理接口沿用全局设置令牌；catalog/query 沿用业务令牌（服务端固定 agent 角色）。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import get_settings
from app.core.api_auth import require_api_token, require_settings_super_admin, require_settings_token
from app.gateway import audit, keys
from app.gateway.facade import GatewayError, call_tool, tool_catalog
from app.gateway.policy import PolicyError, known_roles, set_disabled_tools
from app.mcp import report_server

router = APIRouter(prefix="/mcp/gateway", tags=["mcp-gateway"])


# ---------------------------------------------------------------- MCP 协议托管
def _extract_token(scope: dict[str, Any]) -> str:
    """从 ASGI scope 提取网关 Key：X-MCP-Key 头优先，其次 Authorization: Bearer。"""
    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in scope.get("headers") or []
    }
    direct = headers.get("x-mcp-key", "").strip()
    if direct:
        return direct
    authorization = headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


async def _send_json(send, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json; charset=utf-8")],
        }
    )
    await send({"type": "http.response.body", "body": body})


class _GatewayAuthMiddleware:
    """纯 ASGI 鉴权中间件：校验网关 Key → 注入角色/会话上下文 → 放行到 MCP 应用。"""

    def __init__(self, wrapped: Any) -> None:
        self.wrapped = wrapped

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.wrapped(scope, receive, send)
            return
        if not get_settings().mcp_gateway_enabled:
            await _send_json(send, 503, {"detail": "MCP 网关未启用（MCP_GATEWAY_ENABLED=false）"})
            return
        record = keys.find_key(_extract_token(scope))
        if record is None:
            await _send_json(
                send,
                401,
                {"detail": "网关 Key 缺失或无效：请携带 Authorization: Bearer <Key> 或 X-MCP-Key 头"},
            )
            return
        # 角色由网关按 Key 注入，MCP 会话内所有工具调用据此收敛
        report_server.current_role.set(record["role"])
        report_server.current_session.set(record["name"])
        await self.wrapped(scope, receive, send)


_MCP_STATE: dict[str, Any] | None = None
_MCP_STATE_LOCK = threading.Lock()


def _build_endpoint() -> dict[str, Any]:
    """构建一套「MCP server 实例 + 鉴权中间件包装的 ASGI 应用」。

    SDK 的 StreamableHTTPSessionManager 每实例只能 run() 一次；进程内需要再次
    启动（如测试里多个 TestClient 各自跑 lifespan）时整体重建实例，工具实现与
    角色 contextvar 都是模块级的，重建不改变行为。
    """
    from mcp.server.transport_security import TransportSecuritySettings

    server = report_server.build_server()
    raw_hosts = str(get_settings().mcp_gateway_allowed_hosts or "*").strip()
    if not raw_hosts or raw_hosts == "*":
        # 放行全部 Host：关闭 SDK 的 DNS 重绑定防护（网关自身有 Key 鉴权兜底）
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        hosts = [item.strip() for item in raw_hosts.split(",") if item.strip()]
        security = TransportSecuritySettings(allowed_hosts=hosts)
    inner = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )
    return {"app": _GatewayAuthMiddleware(inner), "server": server}


def mcp_endpoint_app() -> Any:
    """带鉴权中间件的 MCP streamable-http 应用（缓存；会话管理器已 run 过则重建）。

    使用无状态 JSON 模式：每个 POST 独立处理，天然匹配「每请求都带 Key」的网关模型，
    不依赖长连接 GET 流。挂载点由 main.py 负责：app.mount("/mcp/report", mcp_endpoint_app())。
    """
    global _MCP_STATE
    with _MCP_STATE_LOCK:
        if _MCP_STATE is None:
            _MCP_STATE = _build_endpoint()
            return _MCP_STATE["app"]
        try:
            manager = _MCP_STATE["server"].session_manager
            already_run = bool(getattr(manager, "_has_started", False))
        except Exception:
            already_run = False
        if already_run:
            _MCP_STATE = _build_endpoint()
        return _MCP_STATE["app"]


def session_manager() -> Any:
    """MCP 会话管理器（挂载进 FastAPI 时需在 lifespan 中启动）。"""
    mcp_endpoint_app()  # 确保已构建
    with _MCP_STATE_LOCK:
        return _MCP_STATE["server"].session_manager


# ---------------------------------------------------------------- 管理接口
def _gateway_disabled() -> None:
    if not get_settings().mcp_gateway_enabled:
        raise HTTPException(status_code=503, detail="MCP 网关未启用")


@router.get("/info", dependencies=[Depends(require_settings_token)])
def gateway_info() -> dict[str, Any]:
    _gateway_disabled()
    from app.gateway.policy import allowed_tools
    from app.semantic.loader import semantic_version

    return {
        "enabled": True,
        "endpoint": "/mcp/report/mcp",
        "auth": "Authorization: Bearer <网关Key> 或 X-MCP-Key 头",
        "roles": [
            {"role": role, "tools": allowed_tools(role)}
            for role in known_roles()
        ],
        "semantic_version": semantic_version(),
        "rate_per_min": get_settings().mcp_gateway_rate_per_min,
        "keys": keys.list_keys(),
    }


@router.get("/keys", dependencies=[Depends(require_settings_token)])
def list_keys() -> dict[str, Any]:
    _gateway_disabled()
    return {"keys": keys.list_keys()}


@router.post("/keys", status_code=201, dependencies=[Depends(require_settings_token)])
def create_key(payload: dict[str, Any]) -> dict[str, Any]:
    _gateway_disabled()
    try:
        expires_days = payload.get("expires_days")
        record = keys.create_key(
            str(payload.get("name") or ""),
            str(payload.get("role") or "analyst"),
            int(expires_days) if expires_days not in (None, "") else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # 完整 Key 只在创建时返回一次
    return {
        "key": record["key"],
        "name": record["name"],
        "role": record["role"],
        "created_at": record["created_at"],
        "expires_at": record["expires_at"],
    }


@router.patch("/keys/{name}", dependencies=[Depends(require_settings_token)])
def update_key(name: str, payload: dict[str, Any]) -> dict[str, Any]:
    _gateway_disabled()
    if not keys.set_key_enabled(name, bool(payload.get("enabled", True))):
        raise HTTPException(status_code=404, detail=f"Key 不存在：{name}")
    return {"ok": True}


@router.delete("/keys/{name}", dependencies=[Depends(require_settings_token)])
def remove_key(name: str) -> dict[str, Any]:
    _gateway_disabled()
    if not keys.delete_key(name):
        raise HTTPException(status_code=404, detail=f"Key 不存在：{name}")
    return {"ok": True}


@router.get("/audit", dependencies=[Depends(require_settings_token)])
def recent_audit(limit: int = 50) -> dict[str, Any]:
    _gateway_disabled()
    return {"entries": audit.read_recent(max(1, min(int(limit), 500)))}


# ---------------------------------------------------------------- 业务侧直查
@router.get("/tools", dependencies=[Depends(require_settings_super_admin)])
def list_builtin_tools() -> dict[str, Any]:
    """设置页工具管理：返回全部内置工具（含停用状态与分组）。"""
    _gateway_disabled()
    tools = tool_catalog(role="agent", include_disabled=True)
    return {
        "tools": tools,
        "total": len(tools),
        "enabled": sum(1 for item in tools if item["enabled"]),
    }


@router.put("/tools", dependencies=[Depends(require_settings_super_admin)])
def update_builtin_tools(payload: dict[str, Any]) -> dict[str, Any]:
    """设置页工具管理：更新停用工具清单并持久化，热生效。"""
    _gateway_disabled()
    raw = payload.get("disabled_tools")
    if not isinstance(raw, list):
        raise HTTPException(status_code=422, detail="请求体需要 {disabled_tools: [...]}")
    try:
        disabled = set_disabled_tools(raw)
    except PolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    tools = tool_catalog(role="agent", include_disabled=True)
    return {
        "tools": tools,
        "total": len(tools),
        "enabled": sum(1 for item in tools if item["enabled"]),
        "disabled_tools": disabled,
    }


@router.get("/catalog", dependencies=[Depends(require_api_token)])
def catalog() -> dict[str, Any]:
    """站内会话（角色 agent）可见的工具目录。"""
    _gateway_disabled()
    return {"tools": tool_catalog(role="agent")}


@router.post("/query", dependencies=[Depends(require_api_token)])
def query(payload: dict[str, Any]) -> dict[str, Any]:
    """经网关 facade 的进程内直查（与 MCP 协议同一条策略链，角色固定 agent）。"""
    _gateway_disabled()
    try:
        result = call_tool(
            "query_report_tool",
            {
                "report": payload.get("report"),
                "metrics": payload.get("metrics") or [],
                "dimensions": payload.get("dimensions") or [],
                "filters": payload.get("filters") or [],
                "date_start": payload.get("date_start") or "",
                "date_end": payload.get("date_end") or "",
                "order_by": payload.get("order_by") or "",
                "limit": payload.get("limit") or 100,
            },
            role="agent",
            session="http-direct",
        )
    except (GatewayError, PolicyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # 语义层拒绝等业务错误统一 422 便于调用方修正
        raise HTTPException(status_code=422, detail=str(exc)[:300]) from exc
    return result


@router.get("/health")
def health() -> dict[str, Any]:
    """网关健康探测（免鉴权，仅暴露启停状态）。"""
    return {"enabled": bool(get_settings().mcp_gateway_enabled)}
