"""通知外发（notifier）：平台识别、脱敏、payload 结构与推送去重。"""

from __future__ import annotations

import json

from app.core import notices, notifier


class _Settings:
    def __init__(self, url: str = "", enabled: bool = True) -> None:
        self.notify_webhook_url = url
        self.notify_webhook_enabled = enabled


class _ImmediateThread:
    """把后台线程改成同步执行，避免测试里和时间赛跑。"""

    def __init__(self, target=None, args=(), name="", daemon=False) -> None:
        self._target = target
        self._args = args

    def start(self) -> None:
        if self._target:
            self._target(*self._args)


WECOM = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abcd1234"
FEISHU = "https://open.feishu.cn/open-apis/bot/v2/hook/1234abcd-5678"
DINGTALK = "https://oapi.dingtalk.com/robot/send?access_token=tok-9999"


def test_platform_of_recognizes_known_hooks():
    assert notifier.platform_of(WECOM) == "wecom"
    assert notifier.platform_of(FEISHU) == "feishu"
    assert notifier.platform_of(DINGTALK) == "dingtalk"
    assert notifier.platform_of("https://example.com/notify") == "generic"
    assert notifier.platform_of("") == "generic"


def test_mask_webhook_hides_query_secret():
    masked = notifier.mask_webhook(WECOM)
    assert masked.startswith("https://qyapi.weixin.qq.com/cgi-bin/webhook/send")
    assert "abcd" not in masked
    assert masked.endswith("****1234")
    assert notifier.mask_webhook("") == ""
    assert notifier.mask_webhook("not-a-url") == ""


def test_mask_webhook_hides_feishu_hook_path():
    masked = notifier.mask_webhook(FEISHU)
    assert "1234abcd" not in masked
    assert masked.endswith("****5678")


def test_build_payload_matches_platform():
    assert notifier.build_payload(WECOM, "hello") == {
        "msgtype": "markdown",
        "markdown": {"content": "hello"},
    }
    assert notifier.build_payload(FEISHU, "hello") == {
        "msg_type": "text",
        "content": {"text": "hello"},
    }
    dingtalk = notifier.build_payload(DINGTALK, "hello")
    assert dingtalk["msgtype"] == "markdown"
    assert dingtalk["markdown"]["text"] == "hello"
    generic = notifier.build_payload(
        "https://example.com/hook",
        "hello",
        event="notice",
        extra={"kind": "error", "title": "标题"},
    )
    assert generic == {"event": "notice", "text": "hello", "kind": "error", "title": "标题"}


def test_format_notice_has_kind_label_and_detail():
    text = notifier.format_notice("anomaly", "抖音 CPL 超阈值", "154.01 元 / 阈值 120 元")
    assert "指标异常" in text
    assert "抖音 CPL 超阈值" in text
    assert "154.01" in text
    assert "时间：" in text
    assert "测试推送" in notifier.format_notice("test", "这是一条测试通知")


def test_push_notice_skips_without_url(monkeypatch):
    monkeypatch.setattr(notifier, "get_settings", lambda: _Settings(""))
    assert notifier.push_notice("error", "标题", "细节") is False


def test_push_notice_skips_when_disabled(monkeypatch):
    url = "https://example.com/hook"
    sent: list[tuple] = []
    monkeypatch.setattr(notifier, "get_settings", lambda: _Settings(url, enabled=False))
    monkeypatch.setattr(notifier, "_send_quiet", lambda target, payload: sent.append((target, payload)))
    assert notifier.push_notice("error", "标题", "细节", "u1", "disabled-1") is False
    assert sent == []


def test_test_push_still_works_when_auto_push_disabled(monkeypatch):
    monkeypatch.setattr(notifier, "get_settings", lambda: _Settings("https://example.com/hook", enabled=False))
    monkeypatch.setattr(notifier, "send", lambda url, payload, timeout=8: (True, "ok"))
    result = notifier.test_push()
    assert result["ok"] is True


def test_push_notice_sends_generic_payload(monkeypatch):
    sent: dict = {}
    url = "https://example.com/hook"
    monkeypatch.setattr(notifier, "get_settings", lambda: _Settings(url))
    monkeypatch.setattr(notifier.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(
        notifier,
        "_send_quiet",
        lambda target, payload: sent.update({"url": target, "payload": payload}),
    )
    notifier.reset_sent()

    assert notifier.push_notice("error", "执行失败", "超时", "u1", "n1") is True
    assert sent["url"] == url
    payload = sent["payload"]
    assert payload["event"] == "notice"
    assert payload["kind"] == "error"
    assert "执行失败" in payload["text"]
    assert payload["owner_id"] == "u1"


def test_push_notice_dedupes_same_notice(monkeypatch):
    monkeypatch.setattr(notifier, "get_settings", lambda: _Settings("https://example.com/hook"))
    monkeypatch.setattr(notifier.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(notifier, "_send_quiet", lambda target, payload: None)
    notifier.reset_sent()

    assert notifier.push_notice("error", "标题", "细节", "u1", "dup-1") is True
    # 同一 id 重写（ON DUPLICATE KEY）不再重复外发
    assert notifier.push_notice("error", "标题", "细节", "u1", "dup-1") is False


def test_add_notice_triggers_webhook_push(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        notifier,
        "push_notice",
        lambda *args, **kwargs: calls.append(args) or True,
    )
    notices.reset_memory()
    notices.add_notice("u1", "skill", "自动学习", "沉淀 1 份知识", notice_id="notice-1")

    assert calls
    assert calls[0][0] == "skill"
    assert calls[0][3] == "u1"
    assert calls[0][4] == "notice-1"


def test_add_notice_survives_push_failure(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("外发炸了")

    monkeypatch.setattr(notifier, "push_notice", boom)
    notices.reset_memory()
    notice = notices.add_notice("u1", "error", "标题", "细节", notice_id="notice-2")
    # 外发异常不能影响站内通知返回
    assert notice["id"] == "notice-2"
    assert notices.list_notices("u1")


def test_test_push_without_url(monkeypatch):
    monkeypatch.setattr(notifier, "get_settings", lambda: _Settings(""))
    result = notifier.test_push()
    assert result["ok"] is False
    assert "未配置" in result["message"]


def test_test_push_reports_failure(monkeypatch):
    monkeypatch.setattr(notifier, "get_settings", lambda: _Settings("https://example.com/hook"))
    monkeypatch.setattr(notifier, "send", lambda url, payload, timeout=8: (False, "HTTP 404"))
    result = notifier.test_push()
    assert result["ok"] is False
    assert result["platform"] == "generic"
    assert result["message"] == "HTTP 404"


def test_send_reports_errcode(monkeypatch):
    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _size=0):
            return json.dumps({"errcode": 93000, "errmsg": "invalid webhook url"}).encode("utf-8")

    monkeypatch.setattr(notifier.urllib.request, "urlopen", lambda request, timeout=0: FakeResponse())
    ok, message = notifier.send(WECOM, {"msgtype": "markdown", "markdown": {"content": "x"}})
    assert ok is False
    assert "93000" in message
