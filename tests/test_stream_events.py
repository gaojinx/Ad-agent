"""流式事件通道测试：JSON answer 抽取、事件总线、流式调用与节点接线。"""

from types import SimpleNamespace

from app.core import nodes, stream_bus
from app.core.llm import llm_client


# ---------------------------------------------------------------- JsonAnswerStreamer
def test_streamer_outputs_only_answer_body():
    streamer = stream_bus.JsonAnswerStreamer()
    assert streamer.feed('{"answer": "你') == "你"
    assert streamer.feed("好，先看") == "好，先看"
    assert streamer.feed('结论"}') == "结论"
    assert streamer.answer == "你好，先看结论"
    # answer 结束后的 suggestions 不应进入正文
    assert streamer.feed('{"suggestions": ["x"]}') == ""


def test_streamer_handles_escaped_newlines_split_across_chunks():
    streamer = stream_bus.JsonAnswerStreamer()
    assert streamer.feed('{"answer": "第一行\\') == "第一行"
    assert streamer.feed("n第二行") == "\n第二行"
    assert streamer.feed('\\n第三行"}') == "\n第三行"


def test_streamer_handles_unicode_escape_split():
    streamer = stream_bus.JsonAnswerStreamer()
    assert streamer.feed('{"answer": "\\u4e') == ""
    assert streamer.feed("2d") == "中"


def test_streamer_ignores_json_without_answer():
    streamer = stream_bus.JsonAnswerStreamer()
    assert streamer.feed('{"suggestions": ["a"]}') == ""
    assert streamer.answer == ""


# ---------------------------------------------------------------- 事件总线
def test_emit_is_noop_without_sink():
    stream_bus.content("不会抛错")
    stream_bus.thinking("")
    assert stream_bus.active() is False


def test_bind_collects_three_event_kinds():
    events: list[dict] = []
    token = stream_bus.bind(events.append)
    try:
        assert stream_bus.active() is True
        stream_bus.thinking("推理")
        stream_bus.content("正文")
        stream_bus.tool("feishu/read", args='{"a": 1}', status="success", summary="ok")
        stream_bus.reset()
    finally:
        stream_bus.unbind(token)
    assert [item["type"] for item in events] == ["thinking", "content", "tool", "reset"]
    assert events[2]["name"] == "feishu/read"
    assert events[2]["status"] == "success"
    assert stream_bus.active() is False


def test_sink_failure_does_not_break_node():
    def boom(_event):
        raise RuntimeError("连接已断开")

    token = stream_bus.bind(boom)
    try:
        stream_bus.content("照常返回")
    finally:
        stream_bus.unbind(token)


# ---------------------------------------------------------------- LLM 流式调用
class _StubStream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if kwargs.get("stream"):
            return iter(self.chunks)
        return self.chunks


def _delta_chunk(content=None, reasoning=None):
    delta = SimpleNamespace(content=content, reasoning_content=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _stream_settings(monkeypatch, chunks, model="m1"):
    profile = {
        "name": "p1",
        "base_url": "http://stub",
        "model": model,
        "api_key": "k",
        "timeout_sec": 30,
    }
    settings = SimpleNamespace(
        llm_models=[profile],
        llm_active_model="p1",
        llm_model=model,
        llm_base_url="http://stub",
        llm_api_key="k",
        llm_timeout_sec=30,
        llm_thinking="",
    )
    monkeypatch.setattr("app.core.llm.get_settings", lambda: settings)
    stub = _StubStream(chunks)
    llm_client._client = SimpleNamespace(chat=SimpleNamespace(completions=stub))
    return stub


def teardown_function():
    llm_client.reset()


def test_chat_stream_forwards_reasoning_then_content(monkeypatch):
    chunks = [
        _delta_chunk(reasoning="先想"),
        _delta_chunk(reasoning="一下"),
        _delta_chunk(content="答案"),
        _delta_chunk(content="分两段"),
    ]
    stub = _stream_settings(monkeypatch, chunks)
    seen: list[tuple[str, str]] = []
    text = llm_client.chat_stream(
        "s", "u", on_delta=lambda kind, piece: seen.append((kind, piece))
    )
    assert text == "答案分两段"
    assert seen[:2] == [("reasoning", "先想"), ("reasoning", "一下")]
    assert stub.kwargs["stream"] is True
    assert llm_client.last_reasoning["text"] == "先想一下"


def test_chat_stream_passes_thinking_override_for_longcat(monkeypatch):
    stub = _stream_settings(monkeypatch, [_delta_chunk(content="ok")], model="LongCat-2.5")
    llm_client.chat_stream("s", "u", on_delta=lambda *_: None, thinking="enabled")
    assert stub.kwargs["extra_body"] == {"thinking": {"type": "enabled"}}


def test_chat_stream_returns_empty_when_only_reasoning(monkeypatch):
    # 思考占满 max_tokens、正文为空：返回空串交给上层降级，不静默编造内容
    _stream_settings(monkeypatch, [_delta_chunk(reasoning="只有思考")])
    assert llm_client.chat_stream("s", "u", on_delta=lambda *_: None) == ""


# ---------------------------------------------------------------- 节点接线
def test_llm_reply_falls_back_to_plain_chat_without_sink(monkeypatch):
    calls: list[str] = []

    def fake_chat(system, user, **kwargs):
        calls.append("chat")
        return "普通回答"

    monkeypatch.setattr(llm_client, "chat", fake_chat)
    monkeypatch.setattr(type(llm_client), "available", property(lambda self: True))
    assert nodes._llm_reply("s", "u") == "普通回答"
    assert calls == ["chat"]


def test_llm_reply_streams_and_emits_header_once(monkeypatch):
    events: list[dict] = []

    def fake_stream(system, user, *, on_delta, **kwargs):
        on_delta("content", '{"answer": "结论')
        on_delta("content", '正文"}')
        return '{"answer": "结论正文"}'

    monkeypatch.setattr(llm_client, "chat_stream", fake_stream)
    monkeypatch.setattr(type(llm_client), "available", property(lambda self: True))
    token = stream_bus.bind(events.append)
    try:
        headers: list[str] = []
        raw = nodes._llm_reply(
            "s", "u", json_answer=True, on_first=lambda: headers.append("h")
        )
    finally:
        stream_bus.unbind(token)
    assert raw == '{"answer": "结论正文"}'
    assert headers == ["h"]
    assert "".join(item["text"] for item in events) == "结论正文"


def test_llm_reply_resets_when_stream_breaks_after_output(monkeypatch):
    events: list[dict] = []

    def fake_stream(system, user, *, on_delta, **kwargs):
        on_delta("content", "半截")
        raise RuntimeError("连接中断")

    monkeypatch.setattr(llm_client, "chat_stream", fake_stream)
    monkeypatch.setattr(type(llm_client), "available", property(lambda self: True))
    token = stream_bus.bind(events.append)
    try:
        result = nodes._llm_reply("s", "u")
    finally:
        stream_bus.unbind(token)
    assert result == ""
    assert [item["type"] for item in events] == ["content", "reset"]
