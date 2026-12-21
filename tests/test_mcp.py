"""MCP 外部工具接入：路由改道 / 工具选择 / 降级 / API 端点。"""

import json

import pytest
from fastapi.testclient import TestClient

from app.core import mcp_hub, nodes
from app.core.graph import public_response, run_agent
from app.main import app


class SequentialLLM:
    """按调用顺序依次返回预设输出：gen_sql 意图判定 → MCP 工具路由 → 结果总结。"""

    available = True
    last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.calls: list[str] = []

    def chat(self, system="", user="", *args, **kwargs):
        self.calls.append(user[:60])
        if not self.responses:
            raise RuntimeError("no more canned responses")
        return self.responses.pop(0)


OUT_OF_SCOPE_JSON = json.dumps(
    {"intent": "out_of_scope", "intent_reason": "会议室预订不属于投放数据", "sql": ""},
    ensure_ascii=False,
)
ROUTE_JSON = json.dumps(
    {
        "match": True,
        "server": "demo",
        "tool": "query_room",
        "args": {"room": "梦想"},
        "reason": "查询会议室",
    },
    ensure_ascii=False,
)
NO_MATCH_JSON = json.dumps(
    {"match": False, "server": "", "tool": "", "args": {}, "reason": "没有合适工具"},
    ensure_ascii=False,
)


@pytest.fixture(autouse=True)
def isolate_mcp(monkeypatch):
    monkeypatch.setenv("SKILL_AUTOLEARN", "0")
    monkeypatch.setattr(nodes.db, "fetch_schema_columns", lambda: None)
    monkeypatch.setattr(nodes.db, "execute_select", lambda sql, max_rows=None: ([], []))
    monkeypatch.setattr(
        nodes.meta_store,
        "search_meta",
        lambda question, top_k=None, engine=None: ["[表] ad_stat：投放日统计事实表"],
    )
    mcp_hub.invalidate_tool_cache()
    yield
    mcp_hub.invalidate_tool_cache()


def _enable_demo_server(monkeypatch):
    """伪造一个已启用的 MCP server 与它的工具目录。"""
    monkeypatch.setattr(
        mcp_hub,
        "list_servers",
        lambda **kw: [
            {
                "name": "demo",
                "transport": "stdio",
                "command": "python",
                "args": ["scripts/mcp_demo_server.py"],
                "enabled": True,
                "timeout_sec": 30,
                "allowed_tools": [],
            }
        ],
    )
    monkeypatch.setattr(
        mcp_hub,
        "collect_tool_catalog",
        lambda: [
            {
                "server": "demo",
                "name": "query_room",
                "description": "按会议室名称查询容量、设备与今日预订",
                "params": [
                    {"name": "room", "type": "string", "description": "名称关键词", "required": True}
                ],
            }
        ],
    )


def test_mcp_enabled_gate(monkeypatch):
    monkeypatch.setattr(mcp_hub, "list_servers", lambda **kw: [])
    assert mcp_hub.mcp_enabled() is False
    _enable_demo_server(monkeypatch)
    assert mcp_hub.mcp_enabled() is True


def test_out_of_scope_routes_to_mcp(monkeypatch):
    _enable_demo_server(monkeypatch)
    calls: list[tuple] = []
    monkeypatch.setattr(
        mcp_hub,
        "call_tool",
        lambda server, tool, args=None: calls.append((server, tool, args))
        or "| 会议室 | 容纳 |\n| --- | ---: |\n| 梦想大会议室 | 20 人 |",
    )
    fake = SequentialLLM(
        [
            OUT_OF_SCOPE_JSON,  # gen_sql 合并判定：域外
            ROUTE_JSON,  # mcp_answer 选工具
            "梦想大会议室可容纳 20 人。",  # 结果总结
        ]
    )
    monkeypatch.setattr(nodes, "llm_client", fake)

    result = run_agent("帮我查一下梦想大会议室今天能不能用")
    assert result["mcp_server"] == "demo"
    assert result["mcp_tool"] == "query_room"
    assert calls == [("demo", "query_room", {"room": "梦想"})]
    assert result["sql"] == ""
    assert result["sql_valid"] is True
    assert "梦想大会议室" in result["report"]
    executed = [item["node"] for item in result["trace"]]
    assert "mcp_answer" in executed
    assert "execute_sql" not in executed


def test_mcp_no_match_falls_back_to_general(monkeypatch):
    _enable_demo_server(monkeypatch)
    fake = SequentialLLM(
        [
            OUT_OF_SCOPE_JSON,  # gen_sql：域外
            NO_MATCH_JSON,  # mcp_answer：无合适工具
            "这个问题与会议室和投放数据都无关。",  # general_answer 兜底回答
        ]
    )
    monkeypatch.setattr(nodes, "llm_client", fake)

    result = run_agent("今天天气怎么样")
    assert result.get("mcp_server", "") == ""
    executed = [item["node"] for item in result["trace"]]
    assert "general_answer" in executed
    assert "mcp_answer" in executed  # 先进工具节点，未命中再降级
    assert result.get("general_answer") is True


def test_vague_question_does_not_hit_mcp_tool(monkeypatch):
    """追踪码 67f82892：「有哪些」没有对象，不能被外部工具路由硬套成会议室列表。"""
    _enable_demo_server(monkeypatch)
    called: list[tuple] = []
    monkeypatch.setattr(
        mcp_hub,
        "call_tool",
        lambda server, tool, args=None: called.append((server, tool, args)) or "[]",
    )
    fake = SequentialLLM([OUT_OF_SCOPE_JSON, ROUTE_JSON])
    monkeypatch.setattr(nodes, "llm_client", fake)

    result = run_agent("有哪些")
    assert called == []  # 未调用任何外部工具
    assert not result.get("mcp_tool")
    assert result.get("clarify_question") is True
    assert "你想问「有哪些」什么" in result["report"]
    assert fake.calls == []  # 更不会先走去生成 SQL / 选工具的模型调用
    executed = [item["node"] for item in result["trace"]]
    assert executed[:2] == ["intent", "reject"]
    assert "execute_sql" not in executed


def test_mcp_answer_guards_vague_question_directly(monkeypatch):
    """兜底：即使直接落到 mcp_answer 节点，「有哪些」也不会调用外部工具。"""
    _enable_demo_server(monkeypatch)
    called: list[tuple] = []
    monkeypatch.setattr(
        mcp_hub, "call_tool", lambda server, tool, args=None: called.append((server, tool)) or "[]"
    )
    fake = SequentialLLM(
        [
            json.dumps({"need_web": False, "query": "", "reason": "投放问题无需联网"}),
            "请问你想查哪方面的投放数据？",
        ]
    )
    monkeypatch.setattr(nodes, "llm_client", fake)

    result = nodes.mcp_answer_node(
        {"question": "有哪些", "original_question": "有哪些", "intent": "out_of_scope", "trace": []}
    )
    assert called == []
    assert not result.get("mcp_tool")
    assert result.get("general_answer") is True
    summaries = [item["summary"] for item in result["trace"]]
    assert any("问题缺少对象" in text for text in summaries)


def test_mcp_tool_error_degrades(monkeypatch):
    _enable_demo_server(monkeypatch)

    def boom(server, tool, args=None):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(mcp_hub, "call_tool", boom)
    fake = SequentialLLM([OUT_OF_SCOPE_JSON, ROUTE_JSON])
    monkeypatch.setattr(nodes, "llm_client", fake)

    result = run_agent("远航培训室今天有没有空")
    assert result["mcp_tool"] == "query_room"
    assert "调用失败" in result["report"]
    assert "connection refused" in result["report"]


def test_mcp_without_llm_still_rejects(monkeypatch):
    """模型不可用时即使配置了 MCP 也走拒答，不崩。"""

    class Unavailable:
        available = False
        last_usage = {}

        def chat(self, *args, **kwargs):
            raise RuntimeError("disabled")

    _enable_demo_server(monkeypatch)
    monkeypatch.setattr(nodes, "llm_client", Unavailable())
    result = run_agent("今天天气怎么样")
    executed = [item["node"] for item in result["trace"]]
    assert "mcp_answer" in executed
    assert "reject" in executed
    assert result["report"]


def test_public_response_carries_mcp_fields():
    payload = public_response(
        {
            "request_id": "r1",
            "question": "q",
            "intent": "out_of_scope",
            "mcp_server": "demo",
            "mcp_tool": "query_room",
            "report": "ok",
            "sql": "",
            "sql_valid": True,
            "rows": [],
            "columns": [],
            "trace": [],
        }
    )
    assert payload["mcp_server"] == "demo"
    assert payload["mcp_tool"] == "query_room"


def test_mcp_endpoints(monkeypatch):
    import app.main as main_module

    class FakeSettings:
        mcp_servers = [
            {
                "name": "demo",
                "transport": "stdio",
                "command": "python",
                "args": ["scripts/mcp_demo_server.py"],
                "env": {"APP_SECRET": "secret-value-123"},
                "url": "",
                "headers": {},
                "enabled": True,
                "timeout_sec": 30,
                "allowed_tools": [],
            }
        ]

        def __getattr__(self, name):
            # 中间件等路径会读限流/令牌等字段：统一给 falsy 默认值
            return 0

    saved: dict = {}
    monkeypatch.setattr(main_module, "get_settings", lambda: FakeSettings())
    # mcp_hub 内部使用自己 import 的 get_settings，需要一并替换；
    # conftest 已把 list_servers patch 成空列表，这里恢复为读 FakeSettings 的实现
    monkeypatch.setattr(mcp_hub, "get_settings", lambda: FakeSettings())

    def fake_list_servers(**kw):
        out = []
        for raw in FakeSettings().mcp_servers:
            server = mcp_hub.normalize_server(raw)
            if server and (server["enabled"] or not kw.get("only_enabled")):
                out.append(server)
        return out

    monkeypatch.setattr(mcp_hub, "list_servers", fake_list_servers)
    monkeypatch.setattr(main_module, "update_runtime_settings", lambda values: saved.update(values))
    monkeypatch.setattr(
        main_module.mcp_hub,
        "test_server",
        lambda name, **kw: {
            "ok": True,
            "latency_ms": 42,
            "tools": [{"name": "query_room", "description": "查会议室", "params": []}],
            "error": "",
        },
    )
    monkeypatch.setattr(main_module.mcp_hub, "invalidate_tool_cache", lambda *a, **k: None)

    with TestClient(app) as client:
        # 列表：密钥打码
        response = client.get("/mcp/servers")
        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["name"] == "demo"
        assert "****" in item["env"]["APP_SECRET"]

        # 保存：空 secret 继承旧值
        response = client.put(
            "/mcp/servers",
            json={
                "servers": [
                    {
                        "name": "demo",
                        "transport": "stdio",
                        "command": "python",
                        "args": ["scripts/mcp_demo_server.py"],
                        "env": {"APP_SECRET": ""},
                        "enabled": True,
                        "timeout_sec": 30,
                    }
                ]
            },
        )
        assert response.status_code == 200
        assert saved["mcp_servers"][0]["env"]["APP_SECRET"] == "secret-value-123"

        # 保存：非法配置被 422 拒绝
        response = client.put(
            "/mcp/servers", json={"servers": [{"name": "bad", "transport": "http", "url": ""}]}
        )
        assert response.status_code == 422

        # 测试连接
        response = client.post("/mcp/servers/demo/test")
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert response.json()["tools"][0]["name"] == "query_room"

        # 不存在的 server
        response = client.post("/mcp/servers/missing/test")
        assert response.status_code == 404
