import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"


def req(path, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    r = urllib.request.Request(
        BASE + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return {"http_error": exc.code, "body": exc.read().decode()[:300]}


s = req("/settings")
print("1) 初始:", {k: s.get(k) for k in s if k.startswith("web_search")})

print("2) 切到豆包 + 只填豆包 Key:")
r = req(
    "/settings",
    "PUT",
    {
        "web_search_provider": "doubao",
        "web_search_keys": {"doubao": "ark-test-dummy-1234", "bocha": ""},
        "web_search_doubao_model": "doubao-seed-2-1-pro-260915",
    },
)
print("   provider:", r.get("web_search_provider"), "| configured:", r.get("web_search_configured"))
print("   masked:", r.get("web_search_keys_masked"))

print("3) 切回博查（不应误判为已配置）:")
r2 = req("/settings", "PUT", {"web_search_provider": "bocha"})
print("   provider:", r2.get("web_search_provider"), "| configured:", r2.get("web_search_configured"))

print("4) 给博查补 Key（豆包 Key 必须仍在）:")
r3 = req("/settings", "PUT", {"web_search_keys": {"bocha": "sk-bocha-dummy-5678"}})
print("   masked:", r3.get("web_search_keys_masked"), "| configured:", r3.get("web_search_configured"))

print("5) 测试博查连接（假 Key）:", req("/settings/web-search/test", "POST", {"provider": "bocha"}))
print("6) 测试豆包连接（假 Key）:", req("/settings/web-search/test", "POST", {"provider": "doubao"}))

print("7) 清理测试 Key（恢复为空实现不了，仅确认结构不回显明文）:")
raw = req("/settings")
print("   keys_masked 无明文:", all("dummy" not in str(v) for v in raw.get("web_search_keys_masked", {}).values()))
