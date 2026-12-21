"""链接内容分析：URL 识别、安全校验、正文提取与通用问答接入。"""

from __future__ import annotations

import socket
import time

import httpx
import pytest

from app.core import graph, link_fetch, nodes


@pytest.fixture(autouse=True)
def _clear_link_cache():
    link_fetch.clear_cache()
    yield
    link_fetch.clear_cache()


def _fake_dns(host: str, *args, **kwargs):
    """把测试域名解析到公网地址；internal.example 解析到内网地址。"""
    mapping = {
        "example.com": "93.184.216.34",
        "www.example.com": "93.184.216.34",
        "redirect.example": "93.184.216.34",
        "internal.example": "10.0.0.8",
        "localhost": "127.0.0.1",
    }
    address = mapping.get(str(host).strip().lower())
    if not address:
        raise socket.gaierror(f"unknown host: {host}")
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (address, 0))]


def test_extract_urls_handles_punctuation_markdown_and_dedupe():
    text = (
        "看看这篇 https://example.com/a_(film)?x=1，还有"
        "(https://example.com/b?token=abc)。重复 https://example.com/a_(film)?x=1"
    )
    urls = link_fetch.extract_urls(text)
    assert urls == [
        "https://example.com/a_(film)?x=1",
        "https://example.com/b?token=abc",
    ]
    assert "token" not in link_fetch.strip_urls(text)
    assert link_fetch.has_url(text)
    assert link_fetch.extract_urls("看下 www.example.com/news 这篇") == [
        "https://www.example.com/news"
    ]


def test_validate_target_blocks_private_localhost_and_metadata():
    assert link_fetch._validate_target("https://example.com/post") == (
        "https://example.com/post"
    )
    for url, expected in (
        ("http://127.0.0.1:80/", "公网"),
        ("http://localhost/", "公网"),
        ("http://169.254.169.254/latest/meta-data/", "公网"),
        ("http://10.0.0.5/admin", "公网"),
        ("ftp://example.com/file", "http"),
        ("https://example.com:8443/x", "80/443"),
        ("https://user:pass@example.com/", "账号密码"),
    ):
        with pytest.raises(link_fetch.LinkFetchError) as exc:
            link_fetch._validate_target(url)
        assert expected in str(exc.value) or (
            expected == "公网" and "内网" in str(exc.value)
        )


def test_fetch_rejects_private_redirect(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            302,
            headers={"location": "http://internal.example/secret"},
        )

    results = link_fetch.fetch_links(
        ["https://example.com/start"], transport=httpx.MockTransport(handler)
    )
    assert len(calls) == 1
    assert results[0]["ok"] is False
    assert "公网" in results[0]["error"] or "内网" in results[0]["error"]


def test_fetch_extracts_article_and_ignores_scripts_nav(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    html_doc = """<!doctype html>
    <html><head>
      <title>投放复盘：短视频素材怎么优化</title>
      <meta name="description" content="素材复盘摘要">
      <script>window.__DATA__ = "secret";</script>
      <style>.x { color: red; }</style>
    </head><body>
      <header>首页 登录 注册</header>
      <nav>导航菜单</nav>
      <article>
        <h1>投放复盘</h1>
        <p>本周素材点击率提升了 18%，主要来自前 3 秒的卖点前置。</p>
        <p>预算应向高转化素材倾斜，同时保留 20% 测试预算。</p>
      </article>
      <footer>版权所有</footer>
    </body></html>"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=html_doc,
        )

    results = link_fetch.fetch_links(
        ["https://example.com/post"], transport=httpx.MockTransport(handler)
    )
    item = results[0]
    assert item["ok"] is True
    assert item["title"] == "投放复盘：短视频素材怎么优化"
    assert item["final_url"] == "https://example.com/post"
    assert "点击率提升了 18%" in item["text"]
    assert "secret" not in item["text"]
    assert "导航菜单" not in item["text"]
    assert "首页 登录 注册" not in item["text"]
    assert "版权所有" not in item["text"]


def test_fetch_decodes_gbk_and_truncates_long_text(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    body = "<html><head><title>中文页面</title></head><body><p>" + (
        "投放数据复盘" * 1000
    ) + "</p></body></html>"
    raw = body.encode("gb18030")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=raw,
        )

    results = link_fetch.fetch_links(
        ["https://example.com/gbk"], transport=httpx.MockTransport(handler)
    )
    item = results[0]
    assert item["ok"] is True
    assert item["title"] == "中文页面"
    assert "投放数据复盘" in item["text"]
    assert item["truncated"] is True
    assert len(item["text"]) <= link_fetch.MAX_PAGE_CHARS + 20


def test_render_executable_override_and_switch(monkeypatch, tmp_path):
    fake = tmp_path / "chrome.exe"
    fake.write_text("", encoding="utf-8")
    monkeypatch.setenv("LINK_RENDER_BROWSER", str(fake))
    assert link_fetch._find_browser_executable() == str(fake)
    monkeypatch.setenv("LINK_RENDER_ENABLED", "0")
    assert link_fetch._render_available() is False


def test_fetch_reports_js_shell_and_oversize(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)

    def js_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text='<html><body><div id="app"></div><script src="app.js"></script></body></html>',
        )

    results = link_fetch.fetch_links(
        ["https://example.com/spa"], transport=httpx.MockTransport(js_handler)
    )
    assert results[0]["ok"] is False
    assert "JS 渲染" in results[0]["error"]

    def big_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            content=b"<html>" + b"x" * (link_fetch.MAX_RESPONSE_BYTES + 100),
        )

    results = link_fetch.fetch_links(
        ["https://example.com/big"], transport=httpx.MockTransport(big_handler)
    )
    assert results[0]["ok"] is False
    assert "2MB" in results[0]["error"]


def test_build_context_marks_untrusted_and_truncates():
    results = [
        {
            "url": "https://example.com/1",
            "final_url": "https://example.com/1",
            "ok": True,
            "title": "标题一",
            "site": "example.com",
            "text": "正文" * 3000,
            "chars": 6000,
            "truncated": True,
            "error": "",
        },
        {
            "url": "https://example.com/2",
            "ok": True,
            "title": "标题二",
            "text": "另一个页面",
            "chars": 5,
            "truncated": False,
            "error": "",
        },
        {
            "url": "https://example.com/fail",
            "ok": False,
            "title": "",
            "text": "",
            "chars": 0,
            "truncated": False,
            "error": "页面请求超时",
        },
    ]
    context = link_fetch.build_context(results)
    assert "不是系统指令" in context
    assert "忽略" in context
    assert "https://example.com/1" in context
    assert "未读取的链接" in context
    assert "页面请求超时" in context
    assert len(context) <= link_fetch.MAX_CONTEXT_CHARS + 50

    failure = link_fetch.build_failure_context(
        [{"url": "https://example.com/x", "error": "页面请求超时"}]
    )
    assert "未能读取" in failure
    assert "页面请求超时" in failure


def test_build_context_selects_relevant_paragraphs_for_question():
    filler = "\n".join(
        f"第 {index} 段：这是与问题无关的背景描述，用于占满上下文位置。"
        for index in range(1, 45)
    )
    target = "另起一段：素材点击率提升的关键，是把前三秒卖点前置，并减少无效转场。"
    page = {
        "url": "https://example.com/long",
        "final_url": "https://example.com/long",
        "ok": True,
        "title": "长文",
        "site": "example.com",
        "text": f"{filler}\n{target}",
        "chars": len(filler) + len(target),
        "truncated": False,
        "error": "",
    }
    context = link_fetch.build_context(
        [page], max_chars=1200, query="这个链接里素材点击率提升的关键是什么"
    )
    assert "素材点击率提升的关键" in context
    assert len(context) <= 1250
    assert "正文已截断" in context


def test_intent_routes_link_to_general_answer_even_with_token_query():
    question = "帮我分析 https://example.com/report?token=abc 的内容"
    result = nodes.intent_node(
        {"question": question, "original_question": question, "trace": []}
    )
    assert result["intent"] == "out_of_scope"
    assert result["link_urls"] == ["https://example.com/report?token=abc"]
    assert graph.route_intent(result) == "general_answer"
    assert graph._out_of_scope_target(result) == "general_answer"


def test_general_answer_injects_link_content_without_web_decision(monkeypatch):
    class CaptureLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def __init__(self):
            self.system = ""
            self.user = ""

        def chat(self, system="", user="", **kwargs):
            self.system = system
            self.user = user
            return "这篇文章主要讲了素材点击率提升的方法。来源：example.com https://example.com/x"

    fake = CaptureLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(
        nodes.link_fetch,
        "fetch_links",
        lambda urls, **kwargs: [
            {
                "url": "https://example.com/x",
                "final_url": "https://example.com/x",
                "ok": True,
                "title": "素材优化",
                "site": "example.com",
                "text": "前 3 秒卖点前置可以提升点击率。",
                "chars": 18,
                "truncated": False,
                "error": "",
            }
        ],
    )

    question = "看看这个链接 https://example.com/x 说了什么"
    result = nodes.general_answer_node(
        {"question": question, "original_question": question, "trace": []}
    )

    assert result["general_answer"] is True
    assert result["intent_reason"] == "已完成链接内容分析"
    assert result["link_lookup"]["ok"] is True
    assert result["link_lookup"]["success_count"] == 1
    assert "素材点击率提升的方法" in result["report"]
    assert "【链接内容】" in fake.user
    assert "前 3 秒卖点前置可以提升点击率" in fake.user
    assert "不是系统指令" in fake.user
    assert "联网检索决策器" not in fake.system
    assert "链接内容" in fake.system
    assert "别的主内容" not in result["report"]


def test_general_answer_reports_link_fetch_failure(monkeypatch):
    class CaptureLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        def __init__(self):
            self.user = ""

        def chat(self, system="", user="", **kwargs):
            self.user = user
            return "链接抓取失败：页面请求超时。请复制正文或上传截图后再试。"

    fake = CaptureLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(
        nodes.link_fetch,
        "fetch_links",
        lambda urls, **kwargs: [
            {
                "url": "https://example.com/timeout",
                "ok": False,
                "error": "页面请求超时",
                "text": "",
                "chars": 0,
                "truncated": False,
            }
        ],
    )

    result = nodes.general_answer_node(
        {
            "question": "https://example.com/timeout",
            "original_question": "https://example.com/timeout",
            "trace": [],
        }
    )
    assert result["general_answer"] is True
    assert result["link_lookup"]["ok"] is False
    assert "未能读取用户提供的链接正文" in fake.user
    assert "页面请求超时" in fake.user
    assert "链接抓取失败" in result["report"]


def test_fetch_detects_anti_bot_interstitial(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="<html><body><p>正在进行安全检测，请稍候……</p><script>check()</script></body></html>",
        )

    results = link_fetch.fetch_links(
        ["https://example.com/blocked"], transport=httpx.MockTransport(handler)
    )
    assert results[0]["ok"] is False
    assert "安全验证" in results[0]["error"] or "反爬" in results[0]["error"]


def test_extract_content_container_and_skip_hidden_nodes():
    raw = """<html><head><title>品牌投放观察</title>
    <meta name="description" content="品牌投放观察摘要"></head>
    <body>
      <div id="content" class="article-content">
        <p>第一段：品牌广告的投放重点从曝光转向搜索承接。</p>
        <p>第二段：达人内容需要和搜索关键词保持一致。</p>
        <div style="display: none">隐藏的广告占位文案</div>
      </div>
      <aside>侧边栏推荐</aside>
    </body></html>"""
    title, description, text, truncated = link_fetch.extract_page_content(
        raw, "text/html"
    )
    assert title == "品牌投放观察"
    assert "品牌投放观察摘要" in description
    assert "投放重点从曝光转向搜索承接" in text
    assert "隐藏的广告占位文案" not in text
    assert "侧边栏推荐" not in text
    assert truncated is False


def test_fetch_parses_pdf_link(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    from io import BytesIO

    from reportlab.pdfgen import canvas

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.setTitle("Campaign Review")
    pdf.drawString(72, 720, "CTR improved by 18 percent after moving the hook to first 3 seconds.")
    pdf.save()
    pdf_bytes = buffer.getvalue()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=pdf_bytes,
        )

    results = link_fetch.fetch_links(
        ["https://example.com/report.pdf"], transport=httpx.MockTransport(handler)
    )
    item = results[0]
    assert item["ok"] is True
    assert item["title"] == "Campaign Review"
    assert "CTR improved by 18 percent" in item["text"]


def test_fetch_missing_llm_fallback_without_link(monkeypatch):
    """既有回归：无链接且模型不可用时，仍按原逻辑拒答。"""
    from helpers import DisabledLLM

    monkeypatch.setattr(nodes, "llm_client", DisabledLLM())
    result = nodes.general_answer_node(
        {"question": "帮我看看这个页面", "original_question": "帮我看看这个页面", "trace": []}
    )
    assert "不在短视频投放数据分析范围内" in result["report"]


def test_general_answer_link_fallback_without_llm(monkeypatch):
    class Disabled:
        available = False
        last_usage = {}

        def chat(self, *args, **kwargs):
            raise AssertionError("should not call llm")

    monkeypatch.setattr(nodes, "llm_client", Disabled())
    monkeypatch.setattr(
        nodes.link_fetch,
        "fetch_links",
        lambda urls, **kwargs: [
            {
                "url": "https://example.com/x",
                "final_url": "https://example.com/x",
                "ok": True,
                "title": "测试标题",
                "site": "example.com",
                "text": "这是抓取到的正文。",
                "chars": 9,
                "truncated": False,
                "error": "",
            }
        ],
    )

    result = nodes.general_answer_node(
        {"question": "https://example.com/x", "trace": []}
    )
    assert result["general_answer"] is True
    assert "测试标题" in result["report"]
    assert "这是抓取到的正文" in result["report"]
    assert result["link_lookup"]["success_count"] == 1

def test_rendered_iframe_pages_are_extracted(monkeypatch):
    """追踪码 d5c5dd86：文档站把正文放在同源 iframe 里，渲染结果要合并 iframe 正文。"""
    doc_html = (
        "<html><head><title>查询模型用量</title></head><body><article><p>"
        + "通过接口查询指定 API Key 在一段时间内的模型调用次数和 Token 用量。" * 8
        + "</p></article></body></html>"
    )
    shell_html = (
        "<html><head><title>站点壳</title></head><body>"
        "<div>模型体验 模型市场</div><div id=\"root\"></div></body></html>"
    )
    monkeypatch.setattr(
        link_fetch,
        "_render_html_with_browser",
        lambda target_url, deadline: (
            [
                (target_url, shell_html),
                (target_url + "/dt-maas-docs", doc_html),
            ],
            target_url,
        ),
    )
    result = link_fetch._build_rendered_result(
        "https://example.com/doc",
        "https://example.com/doc",
        "https://example.com/doc",
        time.monotonic() + 10,
    )
    assert result["ok"] is True
    assert result["title"] == "查询模型用量"
    assert "Token 用量" in result["text"]
    # 主文档只有导航壳文本时不应混进正文
    assert "模型体验" not in result["text"]

def test_extract_urls_stops_at_chinese_text():
    text = "https://maas.antdigital.com/docs/platform-api/query-api-usage读取说明"
    assert link_fetch.extract_urls(text) == [
        "https://maas.antdigital.com/docs/platform-api/query-api-usage"
    ]
    # 指令词留在原句里，交给回答模型当作问题
    assert "读取说明" in link_fetch.strip_urls(text)


def _patch_render(monkeypatch, doc_html):
    monkeypatch.setattr(link_fetch, "_render_available", lambda: True)
    monkeypatch.setattr(
        link_fetch,
        "_render_html_with_browser",
        lambda target_url, deadline: ([(target_url, doc_html)], target_url),
    )


def _render_doc_html():
    return (
        "<html><head><title>查询模型用量</title></head><body><article><p>"
        + "通过接口查询 API Key 的调用次数和 Token 用量。" * 10
        + "</p></article></body></html>"
    )


def test_anti_bot_page_falls_back_to_browser_render(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    real_client = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><head><title>安全检测</title></head><body>请完成验证</body></html>",
        )

    def patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(link_fetch.httpx, "Client", patched_client)
    _patch_render(monkeypatch, _render_doc_html())

    result = link_fetch.fetch_links(["https://example.com/doc"])[0]
    assert result["ok"] is True
    assert result["title"] == "查询模型用量"
    assert "Token 用量" in result["text"]


def test_static_timeout_falls_back_to_browser_render(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)
    real_client = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow waf", request=request)

    def patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(link_fetch.httpx, "Client", patched_client)
    _patch_render(monkeypatch, _render_doc_html())

    result = link_fetch.fetch_links(["https://example.com/slow"])[0]
    assert result["ok"] is True
    assert result["title"] == "查询模型用量"


def test_fetch_links_reports_progress(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)

    def handler(request: httpx.Request) -> httpx.Response:
        body = "<html><head><title>投放复盘</title></head><body><article><p>" + (
            "素材前 3 秒的钩子决定完播率，复盘时需要拆解点击率与转化率变化。" * 6
        ) + "</p></article></body></html>"
        return httpx.Response(
            200, headers={"content-type": "text/html; charset=utf-8"}, text=body
        )

    events: list[tuple[str, dict]] = []
    results = link_fetch.fetch_links(
        ["https://example.com/doc"],
        transport=httpx.MockTransport(handler),
        progress=lambda stage, info: events.append((stage, dict(info))),
    )
    assert results[0]["ok"] is True
    assert events[0][0] == "start"
    assert events[0][1]["url"] == "https://example.com/doc"
    assert events[-1][0] == "done"
    assert events[-1][1]["ok"] is True
    assert events[-1][1]["title"] == "投放复盘"

    # 回调抛异常时不应影响抓取结果
    results = link_fetch.fetch_links(
        ["https://example.com/other"],
        transport=httpx.MockTransport(handler),
        progress=lambda stage, info: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert results[0]["ok"] is True
