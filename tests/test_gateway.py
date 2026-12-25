"""MCP 网关测试：白名单 / 鉴权 / 限流 / 审计 / 版本管理 / Key 管理 / HTTP 面。

进程内 facade 与 MCP 协议端点（streamable-http）共用同一套策略链，
这里两条路都测：facade 直调 + TestClient 走完整 HTTP + MCP JSON-RPC。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import get_settings
from app.gateway import keys as gateway_keys
from app.gateway.facade import GatewayError, call_tool, tool_catalog
from app.gateway.policy import PolicyError, allowed_tools, check_tool


@pytest.fixture(autouse=True)
def _clean_gateway_state(monkeypatch, tmp_path):
    """隔离 Key 与限流状态；runtime_settings 写入临时文件，绝不碰真实配置。"""
    import app.config as config

    monkeypatch.setattr(config, "RUNTIME_SETTINGS_FILE", tmp_path / "runtime_settings.json")
    monkeypatch.setattr(get_settings(), "mcp_gateway_keys", [])
    monkeypatch.setattr(get_settings(), "mcp_gateway_rate_per_min", 60)
    monkeypatch.setattr(get_settings(), "mcp_disabled_tools", [])
    from app.core import ratelimit

    ratelimit.rate_limiter.reset()
    yield
    ratelimit.rate_limiter.reset()
    get_settings.cache_clear()


# ---------------------------------------------------------------- 策略
def test_role_tool_whitelist():
    assert "query_report_tool" in allowed_tools("analyst")
    assert "query_report_tool" not in allowed_tools("viewer")
    assert allowed_tools("no-such-role") == []
    with pytest.raises(PolicyError):
        check_tool("viewer", "query_report_tool")
    check_tool("viewer", "list_reports_tool")  # viewer 可看目录


def test_facade_whitelist_and_audit(tmp_path):
    monkeypatch_holder = pytest.MonkeyPatch()
    monkeypatch_holder.setattr(get_settings(), "log_dir", str(tmp_path))
    try:
        with pytest.raises(GatewayError, match="白名单"):
            call_tool("query_report_tool", {"report": "channel_summary"}, role="viewer")
        # 审计记录了这次拒绝
        audit_file = tmp_path / f"mcp_audit-{__import__('datetime').date.today():%Y%m%d}.jsonl"
        assert audit_file.exists()
        entry = json.loads(audit_file.read_text(encoding="utf-8").strip().splitlines()[-1])
        assert entry["tool"] == "query_report_tool" and entry["ok"] is False and entry["role"] == "viewer"
    finally:
        monkeypatch_holder.undo()


def test_facade_rate_limit_only_for_key_sessions(tmp_path):
    """限流只约束网关 Key 会话；进程内受信调用不占配额（站内有并发闸与 IP 限流兜底）。"""
    monkeypatch_holder = pytest.MonkeyPatch()
    monkeypatch_holder.setattr(get_settings(), "mcp_gateway_rate_per_min", 2)
    monkeypatch_holder.setattr(get_settings(), "log_dir", str(tmp_path))
    try:
        # 进程内受信调用：远超配额也不触发
        for _ in range(5):
            call_tool("get_semantic_version_tool", {}, role="agent")
        # Key 会话：第 3 次触发限流
        key = gateway_keys.create_key("limit-bot", "analyst")["key"]
        assert call_tool("get_semantic_version_tool", {}, api_key=key)["version"] >= 1
        assert call_tool("get_semantic_version_tool", {}, api_key=key)["version"] >= 1
        with pytest.raises(GatewayError, match="限流"):
            call_tool("get_semantic_version_tool", {}, api_key=key)
    finally:
        monkeypatch_holder.undo()


def test_facade_audit_records_row_count(tmp_path):
    """query_report_tool 的审计带 row_count，便于运营核对取数量级。"""
    monkeypatch_holder = pytest.MonkeyPatch()
    monkeypatch_holder.setattr(get_settings(), "log_dir", str(tmp_path))
    try:
        from app.mcp import report_tools

        original = report_tools.query_report_impl
        report_tools.query_report_impl = lambda *a, **kw: {**original(*a, **kw), "rows": [{"x": 1}]}
        try:
            call_tool("query_report_tool", {"report": "channel_summary", "dry_run": False}, role="agent")
        finally:
            report_tools.query_report_impl = original
        audit_file = tmp_path / f"mcp_audit-{__import__('datetime').date.today():%Y%m%d}.jsonl"
        last = audit_file.read_text(encoding="utf-8").strip().splitlines()[-1]
        assert json.loads(last)["row_count"] == 1
    finally:
        monkeypatch_holder.undo()


def test_facade_version_pinning():
    version = call_tool("get_semantic_version_tool", {}, role="agent")["version"]
    # 锁定当前版本：通过
    call_tool("get_semantic_version_tool", {}, role="agent", required_version=version)
    # 锁定过去版本：拒绝
    with pytest.raises(GatewayError, match="版本不匹配"):
        call_tool("get_semantic_version_tool", {}, role="agent", required_version=version - 1)


def test_facade_rejects_unknown_tool():
    # 未知工具不在任何角色的白名单内，先被白名单拦下并告知可用工具
    with pytest.raises(GatewayError, match="白名单"):
        call_tool("drop_table", {}, role="agent")


def test_tool_catalog_scoped_by_role():
    names_analyst = {item["name"] for item in tool_catalog(role="analyst")}
    names_viewer = {item["name"] for item in tool_catalog(role="viewer")}
    expected_read = {
        "list_reports_tool",
        "get_report_schema_tool",
        "get_semantic_version_tool",
        "list_data_sources_tool",
        "get_data_schema_tool",
        "get_metric_definitions_tool",
    }
    assert expected_read <= names_analyst
    assert {"query_report_tool", "query_ad_stat_tool", "query_ad_plan_tool", "query_ad_creative_tool", "query_imported_data_tool"} <= names_analyst
    assert names_viewer == expected_read
    assert "query_report_tool" not in names_viewer


def test_facade_invalid_api_key():
    with pytest.raises(GatewayError, match="Key 无效"):
        call_tool("list_reports_tool", {}, api_key="mcp_not_a_real_key")


def test_audit_log_retention(tmp_path):
    """审计文件按 LOG_RETENTION_DAYS 清理：过期删除、保留期内不动、0 表示不清理。"""
    import datetime as dt

    from app.gateway import audit as gateway_audit

    monkeypatch_holder = pytest.MonkeyPatch()
    monkeypatch_holder.setattr(get_settings(), "log_dir", str(tmp_path))
    today = dt.date.today()
    stale_date = today - dt.timedelta(days=40)
    (tmp_path / f"mcp_audit-{today:%Y%m%d}.jsonl").write_text("{}", encoding="utf-8")
    (tmp_path / f"mcp_audit-{stale_date:%Y%m%d}.jsonl").write_text("{}", encoding="utf-8")
    try:
        assert gateway_audit.prune_old_audit(30) == 1  # 40 天前的删掉
        assert (tmp_path / f"mcp_audit-{today:%Y%m%d}.jsonl").exists()
        assert gateway_audit.prune_old_audit(0) == 0  # 0 = 不清理
    finally:
        monkeypatch_holder.undo()


# ---------------------------------------------------------------- Key 管理
def test_key_lifecycle():
    record = gateway_keys.create_key("ci-bot", "viewer")
    assert record["key"].startswith("mcp_") and record["role"] == "viewer"
    found = gateway_keys.find_key(record["key"])
    assert found and found["name"] == "ci-bot"
    # 摘要不回显完整 Key
    listing = gateway_keys.list_keys()
    assert listing and listing[0]["key"].endswith("…") and record["key"] not in listing[0]["key"]
    # 停用立即失效
    assert gateway_keys.set_key_enabled("ci-bot", False)
    assert gateway_keys.find_key(record["key"]) is None
    assert gateway_keys.delete_key("ci-bot")
    assert not gateway_keys.delete_key("ci-bot")


def test_keys_stored_hashed_not_plaintext(tmp_path):
    """落盘只存哈希：runtime_settings.json 被读取/备份/误提交时不泄露可用凭据。"""
    import app.config as config

    record = gateway_keys.create_key("hash-bot", "analyst")
    stored = json.loads(config.RUNTIME_SETTINGS_FILE.read_text(encoding="utf-8"))
    entries = [item for item in stored["mcp_gateway_keys"] if item["name"] == "hash-bot"]
    assert entries, "Key 未持久化"
    entry = entries[0]
    assert "key" not in entry and record["key"] not in json.dumps(stored, ensure_ascii=False)
    assert entry["key_hash"] and len(entry["key_hash"]) == 64  # sha256 hex
    assert entry["key_prefix"] == record["key"][:8]
    # 哈希口径的查找仍然工作
    assert gateway_keys.find_key(record["key"])["name"] == "hash-bot"
    assert gateway_keys.find_key(record["key"] + "x") is None


def test_key_expires_automatically(monkeypatch):
    """带有效期的 Key 到期即失效（轮换不依赖人工删除）；永久 Key 不受影响。"""
    permanent = gateway_keys.create_key("perm-bot")["key"]
    # 直接注入一条已过期记录（expires_at 在过去）
    stale_record = {
        "key_hash": gateway_keys._hash_key("mcp_stale_key"),
        "key_prefix": "mcp_stal",
        "name": "stale-bot",
        "role": "analyst",
        "enabled": True,
        "created_at": "2026-01-01 00:00:00",
        "expires_at": "2026-01-08 00:00:00",
    }
    current = list(get_settings().mcp_gateway_keys or []) + [stale_record]
    monkeypatch.setattr(get_settings(), "mcp_gateway_keys", current)
    assert gateway_keys.find_key("mcp_stale_key") is None  # 过期即失效
    assert gateway_keys.find_key(permanent) is not None
    listing = {item["name"]: item for item in gateway_keys.list_keys()}
    assert listing["stale-bot"]["expired"] is True
    assert listing["perm-bot"]["expired"] is False
    # 非法有效期被拒绝（0/负数/非数字）
    with pytest.raises(ValueError, match="有效期"):
        gateway_keys.create_key("bad-expiry", "analyst", expires_days=0)


def test_key_role_must_be_known():
    with pytest.raises(ValueError, match="角色"):
        gateway_keys.create_key("bad", "superuser")


# ---------------------------------------------------------------- HTTP 面
@pytest.fixture()
def gateway_app():
    from app.gateway import router as gateway_router

    test_app = FastAPI()
    test_app.include_router(gateway_router.router)
    return test_app


def test_http_health_and_info(gateway_app):
    client = TestClient(gateway_app)
    health = client.get("/mcp/gateway/health")
    assert health.status_code == 200 and health.json()["enabled"] is True
    info = client.get("/mcp/gateway/info")
    assert info.status_code == 200
    payload = info.json()
    assert payload["endpoint"] == "/mcp/report/mcp"
    roles = {item["role"]: item["tools"] for item in payload["roles"]}
    assert "query_report_tool" in roles["analyst"] and "query_report_tool" not in roles["viewer"]


def test_http_catalog_exposes_tool_suffix(gateway_app):
    client = TestClient(gateway_app)
    response = client.get("/mcp/gateway/catalog")
    assert response.status_code == 200
    tools = response.json()["tools"]
    assert len(tools) == 11
    assert all(item["name"].endswith("_tool") for item in tools)
    assert all({"category", "category_label", "enabled"} <= set(item) for item in tools)


def test_http_tool_management_toggle(gateway_app):
    client = TestClient(gateway_app)
    listing = client.get("/mcp/gateway/tools")
    assert listing.status_code == 200
    payload = listing.json()
    assert payload["total"] == 11 and payload["enabled"] == 11
    assert all(item["enabled"] for item in payload["tools"])

    disabled = client.put(
        "/mcp/gateway/tools", json={"disabled_tools": ["list_reports_tool"]}
    )
    assert disabled.status_code == 200
    result = disabled.json()
    assert result["enabled"] == 10
    assert result["disabled_tools"] == ["list_reports_tool"]
    by_name = {item["name"]: item for item in result["tools"]}
    assert by_name["list_reports_tool"]["enabled"] is False
    assert by_name["query_ad_stat_tool"]["enabled"] is True

    # 目录 / 角色白名单 / 进程内调用立即生效（热更新）
    catalog_names = {
        item["name"] for item in client.get("/mcp/gateway/catalog").json()["tools"]
    }
    assert "list_reports_tool" not in catalog_names
    info = client.get("/mcp/gateway/info").json()
    roles = {item["role"]: item["tools"] for item in info["roles"]}
    assert "list_reports_tool" not in roles["analyst"]
    with pytest.raises(GatewayError, match="已停用"):
        call_tool("list_reports_tool", {}, role="agent")
    with pytest.raises(PolicyError, match="已停用"):
        check_tool("agent", "list_reports_tool")

    # 未知工具被拒绝，不写入配置
    assert (
        client.put("/mcp/gateway/tools", json={"disabled_tools": ["drop_table_tool"]}).status_code
        == 422
    )
    restored = client.put("/mcp/gateway/tools", json={"disabled_tools": []})
    assert restored.status_code == 200 and restored.json()["enabled"] == 11


def test_tool_management_partial_disable_in_mcp_protocol(full_app):
    key = gateway_keys.create_key("protocol-manage", "analyst")["key"]
    with TestClient(full_app) as client:
        init = _rpc(
            client,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
            key,
        )
        session_id = init.headers.get("mcp-session-id")
        disabled = client.put(
            "/mcp/gateway/tools", json={"disabled_tools": ["query_ad_stat_tool"]}
        )
        assert disabled.status_code == 200
        tools = _rpc(client, "tools/list", {}, key, session_id).json()
        names = {item["name"] for item in tools["result"]["tools"]}
        assert "query_ad_stat_tool" not in names
        assert len(names) == 10
        denied = _rpc(
            client,
            "tools/call",
            {"name": "query_ad_stat_tool", "arguments": {"metrics": ["cost"]}},
            key,
            session_id,
        ).json()
        assert denied["result"]["isError"] is True
        assert "已停用" in denied["result"]["content"][0]["text"]
        client.put("/mcp/gateway/tools", json={"disabled_tools": []})


def test_http_key_management(gateway_app):
    client = TestClient(gateway_app)
    created = client.post("/mcp/gateway/keys", json={"name": "http-bot", "role": "viewer"})
    assert created.status_code == 201
    token = created.json()["key"]
    assert token.startswith("mcp_")
    listing = client.get("/mcp/gateway/keys").json()["keys"]
    assert any(item["name"] == "http-bot" for item in listing)
    assert client.patch("/mcp/gateway/keys/http-bot", json={"enabled": False}).status_code == 200
    assert client.delete("/mcp/gateway/keys/http-bot").status_code == 200
    assert client.delete("/mcp/gateway/keys/http-bot").status_code == 404


def test_http_query_endpoint_monkeypatched(gateway_app, monkeypatch):
    from app.mcp import report_tools

    monkeypatch.setattr(
        report_tools,
        "query_report_impl",
        lambda *a, **kw: {"sql": "SELECT 1", "columns": ["x"], "rows": [{"x": 1}], "truncated": False},
    )
    client = TestClient(gateway_app)
    response = client.post(
        "/mcp/gateway/query", json={"report": "channel_summary", "metrics": ["cost"]}
    )
    assert response.status_code == 200
    assert response.json()["rows"] == [{"x": 1}]


# ---------------------------------------------------------------- MCP 协议端点
@pytest.fixture()
def full_app():
    """主应用形态：挂载 /mcp/report 协议端点 + lifespan 启动会话管理器（同 main.py）。"""
    from contextlib import asynccontextmanager

    from app.gateway import router as gateway_router

    gateway_router.mcp_endpoint_app()  # 确保会话管理器已构建

    @asynccontextmanager
    async def lifespan(_app):
        async with gateway_router.session_manager().run():
            yield

    test_app = FastAPI(lifespan=lifespan)
    test_app.include_router(gateway_router.router)
    test_app.mount("/mcp/report", gateway_router.mcp_endpoint_app())
    return test_app


def _rpc(client, method, params, key, session_id=None):
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    return client.post(
        "/mcp/report/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        headers=headers,
    )


def test_mcp_endpoint_requires_key(full_app):
    # 不进 lifespan：鉴权在会话管理器之前拒绝（会话管理器每实例只能 run 一次，留给往返用例）
    client = TestClient(full_app)
    response = client.post(
        "/mcp/report/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        headers={"Accept": "application/json, text/event-stream"},
    )
    assert response.status_code == 401
    assert "网关 Key" in response.json()["detail"]


def test_mcp_protocol_roundtrip_and_role_scoping(full_app):
    analyst_key = gateway_keys.create_key("protocol-analyst", "analyst")["key"]
    viewer_key = gateway_keys.create_key("protocol-viewer", "viewer")["key"]
    with TestClient(full_app) as client:
        # analyst：initialize → tools/list 可见 11 个工具（名称统一 _tool 后缀），list_reports_tool 正常返回
        init = _rpc(
            client,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
            analyst_key,
        )
        assert init.status_code == 200
        body = init.json()
        assert body["result"]["serverInfo"]["name"] == "ad-reports"
        session_id = init.headers.get("mcp-session-id")

        tools = _rpc(client, "tools/list", {}, analyst_key, session_id).json()
        tool_names = {item["name"] for item in tools["result"]["tools"]}
        expected_all = {
            "list_reports_tool",
            "get_report_schema_tool",
            "query_report_tool",
            "get_semantic_version_tool",
            "list_data_sources_tool",
            "get_data_schema_tool",
            "query_ad_stat_tool",
            "query_ad_plan_tool",
            "query_ad_creative_tool",
            "query_imported_data_tool",
            "get_metric_definitions_tool",
        }
        assert tool_names == expected_all

        called = _rpc(
            client,
            "tools/call",
            {"name": "list_reports_tool", "arguments": {}},
            analyst_key,
            session_id,
        ).json()
        assert called["result"]["isError"] is False
        reports = json.loads(called["result"]["content"][0]["text"])
        assert len(reports) == 5

        # viewer：tools/list 只见 6 个只读工具（query_report_tool 被白名单隐藏），直呼也被拒
        viewer_init = _rpc(
            client,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
            viewer_key,
        )
        viewer_session = viewer_init.headers.get("mcp-session-id")
        viewer_tools = _rpc(client, "tools/list", {}, viewer_key, viewer_session).json()
        viewer_names = {item["name"] for item in viewer_tools["result"]["tools"]}
        assert viewer_names == {
            "list_reports_tool",
            "get_report_schema_tool",
            "get_semantic_version_tool",
            "list_data_sources_tool",
            "get_data_schema_tool",
            "get_metric_definitions_tool",
        }
        viewer_denied_data = _rpc(
            client,
            "tools/call",
            {"name": "query_ad_stat_tool", "arguments": {"metrics": ["cost"]}},
            viewer_key,
            viewer_session,
        ).json()
        assert viewer_denied_data["result"]["isError"] is True
        assert "网关拒绝" in viewer_denied_data["result"]["content"][0]["text"]

        denied = _rpc(
            client,
            "tools/call",
            {"name": "query_report_tool", "arguments": {"report": "channel_summary"}},
            viewer_key,
            viewer_session,
        ).json()
        assert denied["result"]["isError"] is True
        assert "网关拒绝" in denied["result"]["content"][0]["text"]


# ---------------------------------------------------------------- 治理型 server
def test_governed_list_tools_filters_by_role():
    from app.mcp import report_server

    async def run():
        report_server.current_role.set("viewer")
        return [tool.name for tool in await report_server.server.list_tools()]

    names = asyncio.run(run())
    assert "query_report_tool" not in names
    assert "list_reports_tool" in names
