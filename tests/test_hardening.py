"""上线加固回归测试：SSRF、匿名信息收敛、限流、登录锁定、并发上限、附件归属与解析限制、日志清理、脚本审计钩子。"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core import attachments, auth, graph, notifier, security
from app.main import app

# ---------- SSRF：通知 webhook 校验 ----------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8000/health",
        "http://localhost:8501/",
        "http://10.0.0.5/hook",
        "http://192.168.1.10/hook",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/x",
        "http://[::1]:8000/x",
        "http://[::ffff:127.0.0.1]/x",
        "file:///etc/passwd",
        "ftp://example.com/hook",
        "http://user:pass@example.com/hook",
    ],
)
def test_webhook_url_rejects_private_and_non_http_targets(url):
    with pytest.raises(security.UnsafeUrlError):
        security.validate_webhook_url(url)


def test_webhook_url_accepts_public_https():
    assert (
        security.validate_webhook_url("https://example.com/webhook") == "https://example.com/webhook"
    )


def test_notifier_send_blocks_private_target_without_network(monkeypatch):
    called = {"urlopen": False}

    def _fake_urlopen(*args, **kwargs):  # pragma: no cover - 不应被调用
        called["urlopen"] = True
        raise AssertionError("不应向内网地址发起请求")

    monkeypatch.setattr(notifier, "_validate_target", lambda url: security.validate_webhook_url(url))
    monkeypatch.setattr(notifier.urllib.request, "urlopen", _fake_urlopen)
    ok, reason = notifier.send("http://127.0.0.1:8000/internal", {"msg": "x"})
    assert ok is False and "拒绝" in reason
    assert called["urlopen"] is False


def test_notifier_send_does_not_follow_redirects(monkeypatch):
    """公网 webhook 302 到内网/云元数据时不能被跟随（防重定向绕过 SSRF 校验）。"""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hit = {"secret": False}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            if self.path == "/secret":
                hit["secret"] = True
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.send_response(302)
            self.send_header(
                "Location", f"http://127.0.0.1:{self.server.server_port}/secret"
            )
            self.end_headers()

        def log_message(self, *args):  # noqa: D102 - 测试静默
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(notifier, "_validate_target", lambda url: None)
        ok, reason = notifier.send(
            f"http://127.0.0.1:{server.server_port}/hook", {"msg": "x"}, timeout=3
        )
    finally:
        server.shutdown()
        server.server_close()
    assert ok is False
    assert hit["secret"] is False
    assert "302" in reason


# ---------- 匿名信息收敛 ----------


def test_docs_disabled_by_default():
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_anonymous_health_is_minimal_when_auth_enabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        body = client.get("/health").json()
    assert set(body) == {"status"}
    assert body["status"] in {"ok", "degraded"}


def test_authenticated_health_returns_full_details(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    user = auth.create_user("healthcheck_user", "abc12345", "user")
    token = auth.issue_token(user)
    try:
        with TestClient(app) as client:
            body = client.get("/health", headers={"X-Auth-Token": token}).json()
        assert "security" in body and "status" in body
    finally:
        auth.delete_user(user.id)


def test_prometheus_metrics_requires_auth(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "metrics_public", False)
    monkeypatch.setattr(settings, "api_token", "metrics-api-token")
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        assert client.get("/prometheus/metrics").status_code == 401
        ok = client.get(
            "/prometheus/metrics", headers={"Authorization": "Bearer metrics-api-token"}
        )
        assert ok.status_code == 200


# ---------- 限流覆盖 ----------


def test_login_path_has_own_rate_limit(monkeypatch):
    from app.core.ratelimit import rate_limiter

    rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_login_rate_per_min", 2)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        statuses = []
        for _ in range(3):
            response = client.post(
                "/auth/login",
                json={"username": "nobody", "password": "wrong-pass", "captcha_id": "x", "captcha_code": "0000"},
            )
            statuses.append(response.status_code)
    assert statuses[2] == 429, statuses


def test_captcha_get_is_rate_limited(monkeypatch):
    """GET /auth/captcha 会生成 SVG 并落存储，必须同样按 IP 限流。"""
    from app.core.ratelimit import rate_limiter

    rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_login_rate_per_min", 2)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        statuses = [client.get("/auth/captcha").status_code for _ in range(3)]
    assert statuses[2] == 429, statuses


def test_task_writes_are_rate_limited(monkeypatch):
    from app.core.ratelimit import rate_limiter

    rate_limiter.reset()
    settings = get_settings()
    monkeypatch.setattr(settings, "rate_limit_per_min", 2)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    with TestClient(app) as client:
        statuses = []
        for _ in range(3):
            response = client.post("/tasks/fake-id/run")
            statuses.append(response.status_code)
    assert statuses[2] == 429, statuses


# ---------- 登录失败锁定策略 ----------


def test_login_lockout_schedule(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auth_max_login_fail", 5)
    monkeypatch.setattr(settings, "auth_lock_minutes", 5)
    monkeypatch.setattr(settings, "auth_lock_extra_minutes", 10)
    name = "lock_policy_user"
    auth._fails.pop(name, None)
    try:
        for _ in range(4):
            auth.register_failure(name)
            assert auth.locked_remaining(name) == 0
        auth.register_failure(name)
        assert 280 <= auth.locked_remaining(name) <= 300
        # 模拟首轮锁定到期，再错一次 → 锁定 10 分钟
        auth._fails[name]["locked_until"] = 0.0
        auth.register_failure(name)
        assert 580 <= auth.locked_remaining(name) <= 600
        # 未到期又错一次 → 在剩余锁定上再叠加 10 分钟
        auth.register_failure(name)
        assert 1180 <= auth.locked_remaining(name) <= 1200
        # 登录成功清零
        auth.reset_failures(name)
        assert auth.locked_remaining(name) == 0
    finally:
        auth._fails.pop(name, None)


# ---------- 任务脚本通道仅管理员可用 ----------


def test_task_script_channel_is_admin_only(monkeypatch):
    # 管理员限制只在账号体系开启时生效；单机模式视为本机管理员，豁免脚本通道
    monkeypatch.setenv("AUTH_ENABLED", "true")
    get_settings.cache_clear()
    regular = auth.User(id="u_regular", username="friend", role="user", status="active", token_version=1)
    # 用登录中间件解析出的普通用户身份：auth 开启时中间件要求有效令牌
    monkeypatch.setattr(auth, "user_from_token", lambda token: regular if token else None)
    headers = {"X-Auth-Token": "test-token"}
    try:
        with TestClient(app) as client:
            script_resp = client.post("/tasks/t_any/script", headers=headers)
            mode_resp = client.put("/tasks/t_any/mode", json={"mode": "script"}, headers=headers)
        assert script_resp.status_code == 403
        assert mode_resp.status_code == 403
    finally:
        monkeypatch.delenv("AUTH_ENABLED", raising=False)
        get_settings.cache_clear()


# ---------- 全局并发上限 ----------


def test_agent_concurrency_limit_returns_busy(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_max_concurrency", 1)
    monkeypatch.setattr(graph, "get_settings", lambda: settings)
    slot = graph._acquire_agent_slot()
    try:
        with pytest.raises(graph.AgentBusyError):
            graph.run_agent("今天消耗多少")
        with pytest.raises(graph.AgentBusyError):
            next(graph.stream_agent("今天消耗多少"))
    finally:
        graph._release_agent_slot(slot)
    assert graph.active_agent_runs() == 0


def test_agent_slot_released_on_error(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_max_concurrency", 2)
    monkeypatch.setattr(graph, "get_settings", lambda: settings)

    def _boom(**kwargs):
        raise ValueError("boom")

    monkeypatch.setattr(graph, "_run_agent_inner", _boom)
    with pytest.raises(ValueError):
        graph.run_agent("x")
    assert graph.active_agent_runs() == 0


# ---------- 附件归属与解析限制 ----------


def test_attachment_owner_binding():
    record = attachments.parse_upload(
        "note.txt", "hello world".encode(), "text/plain", owner_id="u_alice"
    )
    file_id = record["file_id"]
    context, names = attachments.build_attachment_context([file_id], owner_id="u_alice")
    assert names == ["note.txt"] and "hello world" in context
    with pytest.raises(attachments.AttachmentError):
        attachments.build_attachment_context([file_id], owner_id="u_bob")


def test_attachment_table_row_limit(monkeypatch):
    monkeypatch.setattr(attachments, "MAX_TABLE_ROWS", 2)
    csv_bytes = "a,b\n1,2\n3,4\n5,6\n".encode()
    with pytest.raises(attachments.AttachmentError):
        attachments.parse_upload("big.csv", csv_bytes, "text/csv", owner_id="u1")


def test_attachment_office_zip_bomb_guard(monkeypatch):
    monkeypatch.setattr(attachments, "MAX_OFFICE_UNCOMPRESSED_BYTES", 10)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "x" * 200)
    with pytest.raises(attachments.AttachmentError):
        attachments.parse_upload("a.docx", buffer.getvalue(), "", owner_id="u1")


# ---------- trace 日志轮转 ----------


def test_prune_old_traces_removes_only_expired(tmp_path, monkeypatch):
    from datetime import date

    from app.core import usage

    class _S:
        log_dir = str(tmp_path)
        log_retention_days = 30

    monkeypatch.setattr(usage, "get_settings", lambda: _S())
    old = tmp_path / "trace-20200101.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    fresh = tmp_path / f"trace-{date.today():%Y%m%d}.jsonl"
    fresh.write_text("{}\n", encoding="utf-8")
    assert usage.prune_old_traces() == 1
    assert not old.exists() and fresh.exists()


# ---------- 脚本子进程审计钩子 ----------


def test_script_runner_audit_hook_blocks_file_and_network():
    root = Path(__file__).resolve().parents[1]
    snippet = (
        f"import sys, socket; sys.path.insert(0, r'{root}')\n"
        "from app.core import task_script_runner as r\n"
        "r._install_audit_hook()\n"
        "try:\n"
        "    open('x.txt', 'w')\n"
        "    print('OPENED')\n"
        "except PermissionError:\n"
        "    print('OPEN_BLOCKED')\n"
        "s = socket.socket(); s.settimeout(0.2)\n"
        "try:\n"
        "    s.connect(('127.0.0.1', 9))\n"
        "    print('CONNECTED')\n"
        "except PermissionError:\n"
        "    print('CONNECT_BLOCKED')\n"
        "except OSError:\n"
        "    print('CONNECT_OTHER')\n"
    )
    env = dict(os.environ)
    env["AD_AGENT_SCRIPT_CHILD"] = "1"
    env["MYSQL_PORT"] = "3306"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-c", snippet],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OPEN_BLOCKED" in proc.stdout, proc.stdout + proc.stderr
    assert "CONNECT_BLOCKED" in proc.stdout, proc.stdout + proc.stderr


def test_script_runner_audit_hook_allows_runtime_readonly_open_only():
    """惰性 import 的运行时只读 open 放行；项目业务目录读写仍拦截。"""
    root = Path(__file__).resolve().parents[1]
    snippet = (
        f"import sys, os; sys.path.insert(0, r'{root}')\n"
        "from app.core import task_script_runner as r\n"
        "r._RUNTIME_READ_PREFIXES = r._runtime_read_prefixes()\n"
        "r._install_audit_hook()\n"
        "try:\n"
        "    with open(os.__file__, 'rb') as f:\n"
        "        f.read(1)\n"
        "    print('RUNTIME_READ_OK')\n"
        "except PermissionError:\n"
        "    print('RUNTIME_READ_BLOCKED')\n"
        f"try:\n"
        f"    open(r'{root / 'config' / 'runtime_settings.json'}', 'rb')\n"
        "    print('PROJECT_READ_ALLOWED')\n"
        "except PermissionError:\n"
        "    print('PROJECT_READ_BLOCKED')\n"
    )
    env = dict(os.environ)
    env["AD_AGENT_SCRIPT_CHILD"] = "1"
    env["MYSQL_PORT"] = "3306"
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-I", "-c", snippet],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "RUNTIME_READ_OK" in proc.stdout, proc.stdout + proc.stderr
    assert "PROJECT_READ_BLOCKED" in proc.stdout, proc.stdout + proc.stderr
