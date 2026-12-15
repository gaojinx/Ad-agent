"""临时探针：直连 /chat/stream，检查 thinking / content / tool 事件时序。"""

import json
import sys
import time

import httpx

sys.path.insert(0, r"D:\AllProject\MY\Ad-agent")
from app.core import auth  # noqa: E402

question = sys.argv[1] if len(sys.argv) > 1 else "解释一下 CPL 和 CVR 的区别"
mode = sys.argv[2] if len(sys.argv) > 2 else "deep"

token = auth.issue_token(auth.list_users()[-1])
payload = {
    "question": question,
    "request_id": f"probe{int(time.time())}",
    "thinking_mode": mode,
}

timeline = []
thinking_chars = content_chars = 0
first_thinking = first_content = None
started = time.perf_counter()
report = ""
deltas: list[str] = []

with httpx.stream(
    "POST",
    "http://127.0.0.1:8000/chat/stream",
    json=payload,
    headers={"Authorization": f"Bearer {token}"},
    timeout=180,
) as response:
    print("status:", response.status_code)
    buffer = ""
    for chunk in response.iter_text():
        buffer += chunk
        while "\n\n" in buffer:
            frame, buffer = buffer.split("\n\n", 1)
            data = next(
                (line[5:] for line in frame.split("\n") if line.startswith("data:")), ""
            )
            if not data:
                continue
            event = json.loads(data)
            kind = event.get("type")
            elapsed = round(time.perf_counter() - started, 2)
            if kind == "thinking":
                thinking_chars += len(event.get("text") or "")
                first_thinking = first_thinking or elapsed
            elif kind == "content":
                content_chars += len(event.get("text") or "")
                deltas.append(event.get("text") or "")
                first_content = first_content or elapsed
            elif kind == "tool":
                timeline.append((elapsed, "tool", event.get("name"), event.get("status")))
            elif kind in {"node", "node_start"}:
                timeline.append((elapsed, kind, event.get("node")))
            elif kind == "done":
                final = event["response"]
                report = final.get("report") or ""
                timeline.append((elapsed, "done", len(report)))
            elif kind == "reset":
                timeline.append((elapsed, "reset"))

print("thinking_chars =", thinking_chars, "first_at =", first_thinking)
print("content_chars  =", content_chars, "first_at =", first_content)
for item in timeline:
    print(item)
streamed = "".join(deltas)
print("流式正文长度:", len(streamed), "最终 report 长度:", len(report))
print("流式正文 == report :", streamed.strip() == report.strip())
print("--- report head ---")
print(report[:160].replace("\n", "\\n"))