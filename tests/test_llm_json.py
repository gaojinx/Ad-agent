"""JSON 容错解析测试：模型输出被截断时尽量抢救可用字段。"""

from types import SimpleNamespace

import pytest

from app.core.llm import extract_json_any, llm_client


class _StubCompletions:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def _response(content="ok", finish_reason="stop", completion=5, reasoning=0):
    message = SimpleNamespace(content=content)
    choice = SimpleNamespace(message=message, finish_reason=finish_reason)
    usage = SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=completion,
        total_tokens=15,
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
    )
    return SimpleNamespace(choices=[choice], usage=usage)


def _setup_chat(monkeypatch, response, thinking, model="m1", llm_thinking=""):
    profile = {
        "name": "p1",
        "base_url": "http://stub",
        "model": model,
        "api_key": "k",
        "timeout_sec": 30,
    }
    if thinking is not None:
        profile["thinking"] = thinking
    settings = SimpleNamespace(
        llm_models=[profile],
        llm_active_model="p1",
        llm_model=model,
        llm_base_url="http://stub",
        llm_api_key="k",
        llm_timeout_sec=30,
        llm_thinking=llm_thinking,
    )
    monkeypatch.setattr("app.core.llm.get_settings", lambda: settings)
    monkeypatch.setattr("app.core.llm.time.sleep", lambda seconds: None)
    stub = _StubCompletions(response)
    llm_client._client = SimpleNamespace(chat=SimpleNamespace(completions=stub))
    return stub


def teardown_function():
    llm_client.reset()


def test_extracts_sql_when_reason_truncated():
    raw = '{"sql": "SELECT 1 FROM ad_stat", "reason": "说明文字被截断'
    data = extract_json_any(raw)
    assert data["sql"] == "SELECT 1 FROM ad_stat"


def test_extracts_answer_when_truncated():
    raw = '```json\n{"answer": "上周消耗最高的是抖音'
    data = extract_json_any(raw)
    assert data["answer"] == "上周消耗最高的是抖音"


def test_extracts_partial_suggestions():
    raw = '{"answer": "ok", "suggestions": ["建议一", "建议二", "建议三'
    data = extract_json_any(raw)
    assert data["suggestions"] == ["建议一", "建议二"]


def test_unclosed_sql_is_not_used():
    raw = '{"sql": "SELECT plan_name FROM ad_stat WHERE'
    with pytest.raises(ValueError):
        extract_json_any(raw)


def test_complete_json_still_works():
    raw = '{"sql": "SELECT 1", "reason": "ok"}'
    assert extract_json_any(raw)["sql"] == "SELECT 1"


def test_invalid_text_raises():
    with pytest.raises(ValueError):
        extract_json_any("no json here")


def test_chat_disables_thinking_when_profile_says_so(monkeypatch):
    stub = _setup_chat(monkeypatch, _response(), thinking="disabled")
    assert llm_client.chat("s", "u", max_tokens=1200) == "ok"
    assert stub.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
    assert stub.kwargs["max_tokens"] == 1200
    assert llm_client.last_meta["finish_reason"] == "stop"
    assert llm_client.last_meta["reasoning_tokens"] == 0


def test_chat_scales_max_tokens_when_thinking_enabled(monkeypatch):
    stub = _setup_chat(monkeypatch, _response(), thinking="enabled")
    llm_client.chat("s", "u", max_tokens=1200)
    assert stub.kwargs["extra_body"] == {"thinking": {"type": "enabled"}}
    # 思考 token 计入 max_tokens，开启思考时留 4 倍余量
    assert stub.kwargs["max_tokens"] == 4800


def test_chat_without_thinking_field_sends_no_extra_body(monkeypatch):
    stub = _setup_chat(monkeypatch, _response(), thinking=None)
    llm_client.chat("s", "u", max_tokens=1200)
    assert "extra_body" not in stub.kwargs
    assert stub.kwargs["max_tokens"] == 1200


def test_chat_defaults_longcat_thinking_disabled(monkeypatch):
    # LongCat 系模型未配置 thinking 时默认关闭（其 API 默认开思考且 reasoning 计入 max_tokens）
    stub = _setup_chat(monkeypatch, _response(), thinking=None, model="LongCat-2.5")
    llm_client.chat("s", "u", max_tokens=1200)
    assert stub.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
    assert stub.kwargs["max_tokens"] == 1200


def test_chat_env_thinking_fallback(monkeypatch):
    # 非LongCat 网关：档位未配置时 LLM_THINKING 环境变量兜底
    stub = _setup_chat(monkeypatch, _response(), thinking=None, model="deepseek-chat",
                       llm_thinking="disabled")
    llm_client.chat("s", "u", max_tokens=1200)
    assert stub.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}


def test_chat_profile_thinking_overrides_env(monkeypatch):
    # 档位显式配置优先于环境变量
    stub = _setup_chat(monkeypatch, _response(), thinking="enabled", model="LongCat-2.5",
                       llm_thinking="disabled")
    llm_client.chat("s", "u", max_tokens=1200)
    assert stub.kwargs["extra_body"] == {"thinking": {"type": "enabled"}}
    assert stub.kwargs["max_tokens"] == 4800


def test_chat_request_level_thinking_overrides_profile(monkeypatch):
    # 深度思考走请求级覆盖：不改全局档位，本次调用临时开思考
    stub = _setup_chat(monkeypatch, _response(), thinking="disabled", model="LongCat-2.5")
    llm_client.chat("s", "u", max_tokens=1600, thinking="enabled")
    assert stub.kwargs["extra_body"] == {"thinking": {"type": "enabled"}}
    assert stub.kwargs["max_tokens"] == 6400


def test_chat_thinking_override_ignored_by_non_longcat(monkeypatch):
    # 非 LongCat 网关不支持 thinking 参数，请求级覆盖不能让它收到非法字段
    stub = _setup_chat(monkeypatch, _response(), thinking=None, model="deepseek-chat")
    llm_client.chat("s", "u", max_tokens=1200, thinking="enabled")
    assert "extra_body" not in stub.kwargs


def test_chat_records_reasoning_text(monkeypatch):
    response = _response(completion=70, reasoning=61)
    response.choices[0].message.reasoning_content = "先核对口径，再看环比与基线"
    _setup_chat(monkeypatch, response, thinking="disabled", model="LongCat-2.5")
    llm_client.chat("s", "u", max_tokens=1200, thinking="enabled")
    info = llm_client.last_reasoning
    assert info["mode"] == "deep"
    assert info["text"] == "先核对口径，再看环比与基线"
    assert info["chars"] == len(info["text"])
    assert info["tokens"] == 61
    assert info["seconds"] >= 0


def test_chat_fast_mode_has_no_reasoning_text(monkeypatch):
    _setup_chat(monkeypatch, _response(), thinking="disabled", model="LongCat-2.5")
    llm_client.chat("s", "u", max_tokens=1200)
    assert llm_client.last_reasoning["mode"] == "fast"
    assert llm_client.last_reasoning["text"] == ""


def test_chat_empty_content_reports_response_meta(monkeypatch):
    response = _response(content="", finish_reason="length", completion=1200, reasoning=1200)
    _setup_chat(monkeypatch, response, thinking=None)
    with pytest.raises(RuntimeError) as excinfo:
        llm_client.chat("s", "u", max_tokens=1200)
    assert "finish_reason=length" in str(excinfo.value)
    assert "reasoning_tokens=1200" in str(excinfo.value)
