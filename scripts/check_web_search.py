import json
import urllib.request

BASE = "http://127.0.0.1:8000"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=15) as r:
        return json.loads(r.read().decode())


def put(path, payload):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def post(path, payload=None):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        return {"http_error": exc.code, "body": exc.read().decode()[:200]}


s = get("/settings")
print("1) settings 含联网字段:", {k: s.get(k) for k in s if k.startswith("web_search")})

print("2) 关闭开关保存:", end=" ")
res = put("/settings", {"web_search_enabled": False})
print(res.get("web_search_enabled"))
s2 = get("/settings")
print("   回读 enabled:", s2.get("web_search_enabled"))

print("3) 关闭时关键词问题不触发检索（节点判定）")
import subprocess

code = (
    "import os,sys;sys.path.insert(0,r'D:\\AllProject\\MY\\Ad-agent');"
    "from app.core import nodes;"
    "print('enabled=' , nodes.get_settings().web_search_enabled);"
    "print('needs_web(关闭)=', nodes._needs_web_lookup('今天的天气怎么样'));"
    "print('ctx=', nodes._web_lookup_context('今天的天气怎么样'))"
)
print(subprocess.run([r"D:\AllProject\MY\Ad-agent\.venv\Scripts\python.exe", "-c", code],
                     capture_output=True, text=True).stdout)

print("4) 重新开启:", put("/settings", {"web_search_enabled": True}).get("web_search_enabled"))
print("   回读:", get("/settings").get("web_search_enabled"))

print("5) 无 Key 时测试检索接口:", post("/settings/web-search/test"))
print("6) Key 留空不覆盖已存值（当前无 Key，configured 应保持 False）:",
      get("/settings").get("web_search_configured"))
