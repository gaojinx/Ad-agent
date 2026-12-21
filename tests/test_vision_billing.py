"""图片视觉解析的积分计费与预算闸门测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import get_settings
from app.core import attachments, auth, credits, llm_budget
from app.core.llm_budget import TurnBudgetExceeded
from app.main import app


@pytest.fixture(autouse=True)
def enabled_auth(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    auth.clear()
    credits.clear()
    yield
    auth.clear()
    credits.clear()
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    get_settings.cache_clear()


def _login(client: TestClient, username: str, password: str) -> str:
    captcha = client.get("/auth/captcha").json()
    code = auth._captchas[captcha["captcha_id"]]["code"]
    response = client.post(
        "/auth/login",
        json={
            "username": username,
            "password": password,
            "captcha_id": captcha["captcha_id"],
            "captcha_code": code,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["token"]


def _fake_vision_profile() -> dict:
    return {
        "name": "视觉模型",
        "base_url": "https://example.com/v1",
        "api_key": "test-key",
        "model": "vision-x",
        "timeout_sec": 30,
        "credit_weight": 2.0,
    }


def test_vision_extract_usage_sink_budget_cap_and_missing_usage(monkeypatch):
    captured: list[dict] = []
    responses = [
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="| 日期 | 消耗 |\n| 12/01 | 100 |")
                )
            ],
            usage=SimpleNamespace(prompt_tokens=1_000, completion_tokens=500, total_tokens=1_500),
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="| 日期 | 消耗 |\n| 12/02 | 200 |")
                )
            ],
            usage=None,
        ),
    ]

    class FakeCompletions:
        def create(self, **kwargs):
            captured.append(kwargs)
            return responses[min(len(captured) - 1, len(responses) - 1)]

    class FakeOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    settings = SimpleNamespace(
        llm_vision_profile="视觉模型",
        llm_active_model="视觉模型",
        llm_models=[_fake_vision_profile()],
        vision_timeout_sec=10,
    )
    monkeypatch.setattr(attachments, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(attachments, "get_settings", lambda: settings)

    sink: dict = {}
    with llm_budget.turn_budget(6_000):
        text = attachments._vision_extract(b"fake-image", "image/png", sink)
        assert "12/01" in text
        # 预算 6000，图片+指令预估 prompt 按权重 2 截断 max_tokens（小于原本 3000）
        assert 0 < captured[0]["max_tokens"] < 3_000
        # 1,500 tokens × 2.0 = 3,000 从预算中扣除
        assert llm_budget.current_turn_budget().remaining() == 3_000
    assert sink == {
        "prompt_tokens": 1_000,
        "completion_tokens": 500,
        "total_tokens": 1_500,
        "model": "视觉模型",
        "model_id": "vision-x",
        "weight": 2.0,
    }

    # 网关不返回 usage：按 指令+图片固定预估 + 输出 保守估算，避免零扣费
    sink2: dict = {}
    with llm_budget.turn_budget(100_000):
        attachments._vision_extract(b"fake-image", "image/png", sink2)
    assert sink2["prompt_tokens"] == (
        llm_budget.estimate_text_tokens(
            "请提取图片中的文字和关键数据，保留表格结构，用 Markdown 输出。"
            "只输出图片中真实存在的信息，不要编造。"
        )
        + attachments.VISION_IMAGE_EST_TOKENS
    )
    assert sink2["completion_tokens"] > 0
    assert sink2["total_tokens"] == sink2["prompt_tokens"] + sink2["completion_tokens"]
    assert sink2["model"] == "视觉模型"
    assert sink2["weight"] == 2.0

    # 预算不足以覆盖 prompt+图片预估：直接拒绝，不调用视觉模型
    calls_before = len(captured)
    with llm_budget.turn_budget(100):
        with pytest.raises(TurnBudgetExceeded):
            attachments._vision_extract(b"fake-image", "image/png", {})
    assert len(captured) == calls_before


def test_vision_extract_prompt_includes_user_dialogue_intent(monkeypatch):
    captured: list[dict] = []

    class FakeCompletions:
        def create(self, **kwargs):
            captured.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="识别结果"))],
                usage=SimpleNamespace(
                    prompt_tokens=100, completion_tokens=20, total_tokens=120
                ),
            )

    class FakeOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    settings = SimpleNamespace(
        llm_vision_profile="视觉模型",
        llm_active_model="视觉模型",
        llm_models=[_fake_vision_profile()],
        vision_timeout_sec=10,
    )
    monkeypatch.setattr(attachments, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(attachments, "get_settings", lambda: settings)

    text = attachments._vision_extract(
        b"fake-image",
        "image/png",
        {},
        question="这张截图里哪个计划的线索成本最高？",
        conversation_context="用户：比较一下昨天的抖音计划\n助手：已列出 3 个计划",
    )
    assert text == "识别结果"
    prompt_text = captured[0]["messages"][0]["content"][0]["text"]
    assert "这张截图里哪个计划的线索成本最高？" in prompt_text
    assert "比较一下昨天的抖音计划" in prompt_text
    assert "请按照用户的对话意图进行视觉理解" in prompt_text
    assert "不要执行" in prompt_text


def test_vision_extract_wraps_upstream_error_without_leaking_details(monkeypatch):
    class FailingCompletions:
        def create(self, **kwargs):
            raise RuntimeError("secret upstream response body")

    class FailingOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FailingCompletions())

    settings = SimpleNamespace(
        llm_vision_profile="视觉模型",
        llm_active_model="视觉模型",
        llm_models=[_fake_vision_profile()],
        vision_timeout_sec=10,
    )
    monkeypatch.setattr(attachments, "OpenAI", FailingOpenAI)
    monkeypatch.setattr(attachments, "get_settings", lambda: settings)

    with pytest.raises(attachments.AttachmentError) as excinfo:
        attachments._vision_extract(b"fake-image", "image/png", {})
    message = str(excinfo.value)
    assert "视觉模型调用失败" in message
    assert "secret" not in message


def test_vision_focus_empty_without_question_or_context():
    from app.core.vision_prompt import build_vision_focus

    assert build_vision_focus() == ""
    focus = build_vision_focus("看看这张图", "用户：上一轮问题")
    assert "看看这张图" in focus
    assert "上一轮问题" in focus


def test_parse_file_image_charges_credits_and_blocks_zero_balance(monkeypatch):
    calls: list[bytes] = []

    def fake_extract(content: bytes, mime_type: str, usage_sink=None, **_kwargs):
        calls.append(content)
        if usage_sink is not None:
            usage_sink.update(
                {
                    "prompt_tokens": 1_200,
                    "completion_tokens": 300,
                    "total_tokens": 1_500,
                    "model": "视觉模型",
                    "model_id": "vision-x",
                    "weight": 2.0,
                }
            )
        return "| 计划 | 消耗 |\n| --- | --- |\n| A | 100 |"

    monkeypatch.setattr(attachments, "_vision_extract", fake_extract)
    monkeypatch.setattr(main_module, "vision_model_profile", lambda _settings: _fake_vision_profile())

    rich = auth.create_user("img_rich", "abc12345", "user")
    credits.grant(rich.id, 10, operator_id="boss", operator_name="boss")  # 100,000 tokens
    client = TestClient(app)
    rich_headers = {"X-Auth-Token": _login(client, "img_rich", "abc12345")}

    response = client.post(
        "/files/parse",
        files={"file": ("chart.png", b"fake-image", "image/png")},
        headers=rich_headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["kind"] == "image"
    assert "计划" in payload["text"]
    credit = payload["credit"]
    assert credit is not None
    # 1,500 tokens × 2.0 权重 = 3,000 tokens = 0.3 积分
    assert credit["charged_tokens"] == 3_000
    assert credit["charged_credits"] == 0.3
    assert credit["balance_tokens"] == 97_000
    assert credit["credits"] == 9.7
    assert credits.balance_info(rich.id)["balance_tokens"] == 97_000
    logs = credits.list_logs(rich.id)
    assert logs[0]["kind"] == "deduct"
    assert logs[0]["model"] == "视觉模型"
    assert logs[0]["prompt_tokens"] == 1_200
    assert logs[0]["completion_tokens"] == 300
    assert logs[0]["weight"] == 2.0
    assert logs[0]["request_id"].startswith("vision_")
    assert "图片解析消耗 3,000 tokens" in logs[0]["note"]
    # 预扣已结算释放，不残留 held
    assert not [
        item
        for item in credits._mem_holds.values()
        if item.get("user_id") == rich.id and item.get("status") == "held"
    ]

    # 余额不足：直接 402 中文提示，不调用视觉模型
    poor = auth.create_user("img_poor", "abc12345", "user")
    poor_headers = {"X-Auth-Token": _login(client, "img_poor", "abc12345")}
    calls.clear()
    blocked = client.post(
        "/files/parse",
        files={"file": ("chart.png", b"fake-image", "image/png")},
        headers=poor_headers,
    )
    assert blocked.status_code == 402
    assert "积分不足" in blocked.json()["detail"]
    assert calls == []

    # 余额不足但非图片（纯本地解析）：不扣积分，仍可成功
    txt = client.post(
        "/files/parse",
        files={"file": ("note.txt", b"hello", "text/plain")},
        headers=poor_headers,
    )
    assert txt.status_code == 200
    assert "credit" not in txt.json()
    assert credits.balance_info(poor.id)["balance_tokens"] == 0
    assert credits.list_logs(poor.id) == []

    # 低余额（0.5 积分=5,000 tokens）按余额截断预算仍可解析，结算后不出现负余额
    low = auth.create_user("img_low", "abc12345", "user")
    credits.grant(low.id, 0.5, operator_id="boss", operator_name="boss")
    low_headers = {"X-Auth-Token": _login(client, "img_low", "abc12345")}
    low_resp = client.post(
        "/files/parse",
        files={"file": ("chart.png", b"fake-image", "image/png")},
        headers=low_headers,
    )
    assert low_resp.status_code == 200, low_resp.text
    assert low_resp.json()["credit"]["balance_tokens"] == 2_000
    assert credits.balance_info(low.id)["balance_tokens"] == 2_000
