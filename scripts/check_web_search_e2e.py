import json
import urllib.request

payload = {
    "question": "今天杭州天气怎么样",
    "request_id": "e2e-websearch-1",
    "session_id": "e2e-websearch-s1",
}
req = urllib.request.Request(
    "http://127.0.0.1:8000/chat",
    data=json.dumps(payload).encode(),
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=120) as r:
    data = json.loads(r.read().decode())

print("intent:", data.get("intent"), "| general:", data.get("general_answer"))
print("web_lookup:", data.get("web_lookup"))
print("model:", data.get("model"))
print("report 前 120 字:", (data.get("report") or "")[:120].replace("\n", " "))
