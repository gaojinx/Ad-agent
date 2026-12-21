"""模型角色与兜底模型测试。"""

from types import SimpleNamespace

import pytest

from app.config import (
    fallback_model_profile,
    video_model_profile,
    vision_model_profile,
    web_model_profile,
)
from app.core import nodes
from app.core.llm import LLMClient


def _settings(**overrides):
    values = {
        "llm_models": [
            {
                "name": "主模型",
                "base_url": "https://main.example/v1",
                "model": "main",
                "api_key": "main-key",
                "timeout_sec": 30,
            },
            {
                "name": "备用模型",
                "base_url": "https://backup.example/v1",
                "model": "backup",
                "api_key": "backup-key",
                "timeout_sec": 20,
            },
        ],
        "llm_active_model": "主模型",
        "llm_model": "main",
        "llm_base_url": "https://main.example/v1",
        "llm_api_key": "main-key",
        "llm_timeout_sec": 30,
        "llm_configured": True,
        "llm_vision_profile": "",
        "llm_web_profile": "",
        "llm_fallback_profile": "",
        "vision_model": "",
        "vision_base_url": "",
        "vision_api_key": "",
        "vision_timeout_sec": 60,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_role_profiles_resolve_by_name():
    settings = _settings(
        llm_vision_profile="备用模型",
        llm_web_profile="主模型",
        llm_fallback_profile="备用模型",
    )

    assert vision_model_profile(settings)["model"] == "backup"
    assert web_model_profile(settings)["model"] == "main"
    assert fallback_model_profile(settings)["model"] == "backup"


def test_vision_profile_falls_back_to_legacy_env_then_active():
    legacy = _settings(vision_model="legacy-vision")
    assert vision_model_profile(legacy)["name"] == "vision-env"
    assert vision_model_profile(legacy)["model"] == "legacy-vision"

    active = _settings()
    assert vision_model_profile(active)["name"] == "主模型"


def test_video_profile_prefers_role_then_vision_model():
    explicit = _settings(llm_video_profile="备用模型", llm_vision_profile="主模型")
    assert video_model_profile(explicit)["model"] == "backup"

    # 未指定视频模型时沿用视觉模型角色
    inherited = _settings(llm_video_profile="", llm_vision_profile="主模型")
    assert video_model_profile(inherited)["model"] == "main"

    # 视频角色指向不存在的配置时回退到视觉模型（再回退主模型）
    missing = _settings(llm_video_profile="已删除模型", vision_model="legacy-vision")
    assert video_model_profile(missing)["name"] == "vision-env"
    assert video_model_profile(_settings())["name"] == "主模型"


def test_chat_uses_fallback_profile_after_primary_failure(monkeypatch):
    settings = _settings(llm_fallback_profile="备用模型")
    monkeypatch.setattr("app.core.llm.get_settings", lambda: settings)
    client = LLMClient()
    calls: list[str] = []

    def fake_call(profile, messages, **kwargs):
        calls.append(profile["name"])
        if profile["name"] == "主模型":
            raise RuntimeError("主模型不可用")
        return "兜底回答"

    monkeypatch.setattr(client, "_call_profile", fake_call)

    assert client.chat("系统", "问题") == "兜底回答"
    assert calls == ["主模型", "备用模型"]


def test_chat_does_not_repeat_same_profile_as_fallback(monkeypatch):
    settings = _settings(llm_fallback_profile="主模型")
    monkeypatch.setattr("app.core.llm.get_settings", lambda: settings)
    client = LLMClient()
    calls: list[str] = []

    def fake_call(profile, messages, **kwargs):
        calls.append(profile["name"])
        raise RuntimeError("不可用")

    monkeypatch.setattr(client, "_call_profile", fake_call)

    with pytest.raises(RuntimeError, match="LLM 调用失败"):
        client.chat("系统", "问题")
    assert calls == ["主模型"]


def test_chat_can_disable_fallback_for_single_profile_test(monkeypatch):
    settings = _settings(llm_fallback_profile="备用模型")
    monkeypatch.setattr("app.core.llm.get_settings", lambda: settings)
    client = LLMClient()
    calls: list[str] = []

    def fake_call(profile, messages, **kwargs):
        calls.append(profile["name"])
        raise RuntimeError("主模型不可用")

    monkeypatch.setattr(client, "_call_profile", fake_call)

    with pytest.raises(RuntimeError, match="LLM 调用失败"):
        client.chat("系统", "问题", allow_fallback=False)
    assert calls == ["主模型"]


def test_general_answer_routes_live_question_to_web_profile(monkeypatch):
    class FakeLLM:
        available = True
        last_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        last_meta = {}

        def __init__(self):
            self.profile = None
            self.system = ""

        def chat(self, system="", user="", **kwargs):
            self.system = system
            self.profile = kwargs.get("profile")
            return "杭州今天多云。"

    fake = FakeLLM()
    monkeypatch.setattr(nodes, "llm_client", fake)
    monkeypatch.setattr(nodes, "_needs_web_lookup", lambda _question: True)
    monkeypatch.setattr(nodes, "_web_lookup_context", lambda _question: ("", {}))
    monkeypatch.setattr(
        nodes,
        "web_model_profile",
        lambda settings: {"name": "联网模型", "model": "web"},
    )

    result = nodes.general_answer_node(
        {"question": "今天杭州天气怎么样", "original_question": "今天杭州天气怎么样", "trace": []}
    )

    assert result["general_answer"] is True
    assert fake.profile["name"] == "联网模型"
    assert "联网检索" in fake.system
