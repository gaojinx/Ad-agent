"""MCP（Model Context Protocol）外部工具接入层。

职责：
- 读取 Settings.mcp_servers 配置，管理多个 MCP server（stdio 本地进程 / HTTP 远程端点）；
- 连接 server 列出工具清单（带缓存），供 Agent 路由与设置页展示；
- 按名称调用工具并返回文本结果；
- 全部异常在层内消化为空结果/异常上抛由调用方降级，绝不影响主链路。

依赖官方 mcp SDK 2.x 高层 Client API；HTTP 自定义头走 streamable_http_client +
ClientSession 低层组合（高层 Client 暂不支持 headers）。
同步接口（FastAPI def 端点跑在线程池、LangGraph 同步 invoke）通过 asyncio.run 驱动。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)

# 工具清单缓存：(server_name, 落盘时间秒, tools)
_TOOL_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_TOOL_CACHE_TTL = 300.0
# 单个工具结果最多保留的字符数，超长截断防止撑爆 prompt
MAX_RESULT_CHARS = 12000
# 域外路由时最多给 LLM 看的工具数（含名称/描述/参数摘要）
MAX_TOOLS_FOR_PROMPT = 30


def _sdk():
    """延迟导入 mcp SDK：未安装时返回 None，上层按“未配置外部工具”降级。"""
    try:
        import mcp  # noqa: F401
        from mcp import Client  # noqa: F401
        from mcp.client.stdio import StdioServerParameters  # noqa: F401

        return mcp
    except Exception:  # pragma: no cover - 环境缺依赖时的降级路径
        return None


def normalize_server(raw: dict[str, Any]) -> dict[str, Any] | None:
    """把任意 dict 收敛成合法的 server 配置；缺少必要字段返回 None。"""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    transport = str(raw.get("transport") or "stdio").strip().lower()
    if not name or transport not in {"stdio", "http"}:
        return None
    command = str(raw.get("command") or "").strip()
    url = str(raw.get("url") or "").strip()
    if transport == "stdio" and not command:
        return None
    if transport == "http" and not url.startswith(("http://", "https://")):
        return None
    args = [str(item) for item in (raw.get("args") or []) if str(item).strip()]
    env = {str(k): str(v) for k, v in (raw.get("env") or {}).items()} if isinstance(raw.get("env"), dict) else {}
    headers = (
        {str(k): str(v) for k, v in (raw.get("headers") or {}).items()}
        if isinstance(raw.get("headers"), dict)
        else {}
    )
    allowed = raw.get("allowed_tools")
    allowed_tools = [str(item) for item in allowed if str(item).strip()] if isinstance(allowed, list) else []
    try:
        timeout_sec = max(5, min(int(raw.get("timeout_sec") or 30), 120))
    except (TypeError, ValueError):
        timeout_sec = 30
    return {
        "name": name,
        "transport": transport,
        "command": command,
        "args": args,
        "env": env,
        "url": url,
        "headers": headers,
        "enabled": bool(raw.get("enabled", True)),
        "timeout_sec": timeout_sec,
        "allowed_tools": allowed_tools,
    }


def list_servers(*, only_enabled: bool = False) -> list[dict[str, Any]]:
    """读取配置中的 server 列表（已收敛）。"""
    servers = []
    for raw in get_settings().mcp_servers or []:
        server = normalize_server(raw)
        if server and (server["enabled"] or not only_enabled):
            servers.append(server)
    return servers


def mcp_enabled() -> bool:
    """是否存在启用且可用的 MCP server（Agent 域外改道的开关）。"""
    return bool(list_servers(only_enabled=True)) and _sdk() is not None


def _allowed(server: dict[str, Any], tool_name: str) -> bool:
    allowed = server.get("allowed_tools") or []
    return not allowed or tool_name in allowed


@contextlib.asynccontextmanager
async def _connect(server: dict[str, Any], timeout_sec: int):
    """按传输类型建立已初始化的 MCP 会话（高层 Client 或低层 ClientSession）。"""
    mcp = _sdk()
    if mcp is None:
        raise RuntimeError("mcp SDK 未安装")
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    if server["transport"] == "stdio":
        params = StdioServerParameters(
            command=server["command"],
            args=list(server.get("args") or []),
            env=dict(server.get("env") or {}) or None,
        )
        async with Client(params, read_timeout_seconds=timeout_sec) as client:
            yield client
        return

    # HTTP：无自定义头走高层 Client；有头用 streamable_http_client + ClientSession
    url = server["url"]
    headers = dict(server.get("headers") or {})
    if not headers:
        async with Client(url, read_timeout_seconds=timeout_sec) as client:
            yield client
        return
    import httpx
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(url, http_client=httpx.AsyncClient(headers=headers)) as (
        read,
        write,
        _,
    ):
        async with ClientSession(read, write, read_timeout_seconds=timeout_sec) as session:
            await session.initialize()
            yield session


def _tool_brief(tool: Any) -> dict[str, Any]:
    """把 SDK Tool 对象收敛为 {name, description, input_schema}。"""
    schema = getattr(tool, "input_schema", None)
    if not isinstance(schema, dict):
        schema = {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    params = [
        {
            "name": str(key),
            "type": str(value.get("type", "string")) if isinstance(value, dict) else "string",
            "description": str(value.get("description", ""))[:120]
            if isinstance(value, dict) and value.get("description")
            else "",
            "required": key in required,
        }
        for key, value in props.items()
    ]
    return {
        "name": str(getattr(tool, "name", "")),
        "description": str(getattr(tool, "description", "") or "")[:300],
        "params": params,
    }


def _result_text(result: Any) -> str:
    """把 CallToolResult 的 content 列表拼为文本；错误结果抛 RuntimeError。"""
    if getattr(result, "is_error", False):
        parts = []
        for item in getattr(result, "content", []) or []:
            text = getattr(item, "text", None)
            if text:
                parts.append(str(text))
        raise RuntimeError("工具返回错误：" + ("; ".join(parts) or "unknown")[:300])
    parts: list[str] = []
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict) and structured:
        parts.append(str(structured))
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text:
            parts.append(str(text))
    return "\n".join(part for part in parts if part)


def _run(coro):
    """在同步上下文驱动协程；已在事件循环内（不应发生）时退到新线程。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    # 理论上不会走到：Agent/API 均为线程池同步调用
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def invalidate_tool_cache(server_name: str | None = None) -> None:
    """配置变更后清缓存；不传名字清全部。"""
    if server_name is None:
        _TOOL_CACHE.clear()
    else:
        _TOOL_CACHE.pop(server_name, None)


def _list_tools_uncached(server: dict[str, Any]) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        async with _connect(server, server["timeout_sec"]) as client:
            response = await client.list_tools()
            tools = getattr(response, "tools", None) or []
            return [_tool_brief(tool) for tool in tools]

    return _run(run())


def list_tools(server_name: str, *, refresh: bool = False) -> list[dict[str, Any]]:
    """列出某个 server 的工具清单（300s 缓存）；连接失败返回空列表。"""
    server = next((item for item in list_servers() if item["name"] == server_name), None)
    if server is None:
        return []
    if not refresh:
        cached = _TOOL_CACHE.get(server_name)
        if cached and time.time() - cached[0] < _TOOL_CACHE_TTL:
            return cached[1]
    try:
        tools = [tool for tool in _list_tools_uncached(server) if _allowed(server, tool["name"])]
    except Exception as exc:  # 连接失败不阻断主流程
        logger.warning("MCP server %s 列工具失败：%s", server_name, exc)
        tools = []
    _TOOL_CACHE[server_name] = (time.time(), tools)
    return tools


def collect_tool_catalog() -> list[dict[str, Any]]:
    """收集全部启用 server 的工具目录：[{server, name, description, params}]。"""
    catalog: list[dict[str, Any]] = []
    for server in list_servers(only_enabled=True):
        for tool in list_tools(server["name"]):
            catalog.append(
                {
                    "server": server["name"],
                    "name": tool["name"],
                    "description": tool["description"],
                    "params": tool["params"],
                }
            )
    return catalog[:MAX_TOOLS_FOR_PROMPT]


def call_tool(server_name: str, tool_name: str, args: dict[str, Any] | None = None) -> str:
    """调用指定工具并返回文本结果；失败抛异常（由调用方降级为提示文案）。"""
    server = next((item for item in list_servers() if item["name"] == server_name), None)
    if server is None:
        raise RuntimeError(f"MCP server 不存在或未配置：{server_name}")
    if not _allowed(server, tool_name):
        raise RuntimeError(f"工具 {tool_name} 不在 server {server_name} 的允许列表中")

    async def run() -> str:
        async with _connect(server, server["timeout_sec"]) as client:
            result = await client.call_tool(
                tool_name, dict(args or {}), read_timeout_seconds=server["timeout_sec"]
            )
            return _result_text(result)

    text = _run(run())
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + "\n…（结果过长已截断）"
    return text


def test_server(server_name: str, *, refresh: bool = True) -> dict[str, Any]:
    """设置页「测试连接」：连接并列出工具，返回耗时与工具清单。"""
    started = time.perf_counter()
    server = next((item for item in list_servers() if item["name"] == server_name), None)
    if server is None:
        return {"ok": False, "latency_ms": 0, "tools": [], "error": "server 不存在"}
    try:
        tools = list_tools(server_name, refresh=refresh)
    except Exception as exc:
        return {
            "ok": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "tools": [],
            "error": str(exc)[:300],
        }
    if not tools:
        return {
            "ok": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "tools": [],
            "error": "连接成功但未发现工具（或全部被允许列表过滤）",
        }
    return {
        "ok": True,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "tools": tools,
        "error": "",
    }
