import sys

sys.path.insert(0, r"D:\AllProject\MY\Ad-agent")

from app.core import nodes, web_search
from app.core.graph import public_response

captured = {}


def fake_chat(system, user, **kwargs):
    captured["system"] = system
    captured["user"] = user
    return "根据最新检索，杭州今天多云，18℃。"


def fake_search(query):
    return web_search.WebSearchResult(
        ok=True,
        provider="bocha",
        results=[
            {
                "title": "杭州天气预报",
                "url": "https://example.com/weather",
                "snippet": "今天多云，18℃",
                "date": "2026-12-11",
            }
        ],
    )


# 1) 开启 + 命中联网关键词：应检索并注入
nodes.llm_client.chat = fake_chat
web_search.search = fake_search
nodes.web_search.search = fake_search

state = {"question": "今天杭州天气怎么样", "original_question": "今天杭州天气怎么样", "trace": []}
result = nodes.general_answer_node(state)
print("1) web_lookup:", result.get("web_lookup"))
print("   提示词含检索片段:", "【联网检索结果】" in captured.get("user", ""))
print("   提示词含来源链接:", "example.com/weather" in captured.get("user", ""))
print("   public_response:", public_response(result).get("web_lookup"))

# 2) 关闭开关：不检索
nodes.get_settings().web_search_enabled = False
captured.clear()
result2 = nodes.general_answer_node(
    {"question": "今天杭州天气怎么样", "original_question": "今天杭州天气怎么样", "trace": []}
)
print("2) 关闭后 web_lookup:", result2.get("web_lookup"))
print("   提示词无检索片段:", "【联网检索结果】" not in captured.get("user", ""))
nodes.get_settings().web_search_enabled = True

# 3) 检索失败：不注入、不抛异常、仍正常回答
def fail_search(query):
    return web_search.WebSearchResult(ok=False, error="未配置联网检索 API Key")


nodes.web_search.search = fail_search
captured.clear()
result3 = nodes.general_answer_node(
    {"question": "今天杭州天气怎么样", "original_question": "今天杭州天气怎么样", "trace": []}
)
print("3) 失败时 web_lookup:", result3.get("web_lookup"))
print("   仍有回答:", bool(result3.get("report")))
print("   提示词无检索片段:", "【联网检索结果】" not in captured.get("user", ""))
