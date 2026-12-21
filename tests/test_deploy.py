from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from app.core import deploy
from app.main import app


def test_deploy_id_stable_within_window_and_changes_after_restart(tmp_path, monkeypatch):
    marker = tmp_path / "deploy.json"
    monkeypatch.setenv("DEPLOY_ID_FILE", str(marker))
    monkeypatch.delenv("DEPLOY_ID", raising=False)
    deploy.reset_cache()
    first = deploy.current()
    assert first
    # 同一轮部署里的其他 worker（重新启动读同一份标记）复用同一个 id
    deploy.reset_cache()
    assert deploy.current() == first
    # 模拟上一轮部署留下的过期标记：重启后生成新的 id
    data = json.loads(marker.read_text(encoding="utf-8"))
    data["ts"] = time.time() - deploy._BOOT_WINDOW_SEC - 1
    marker.write_text(json.dumps(data), encoding="utf-8")
    deploy.reset_cache()
    second = deploy.current()
    assert second and second != first
    deploy.reset_cache()


def test_deploy_id_env_override(monkeypatch):
    monkeypatch.setenv("DEPLOY_ID", "release-2026-12-18")
    deploy.reset_cache()
    assert deploy.current() == "release-2026-12-18"
    deploy.reset_cache()


def test_auth_config_exposes_deploy_id(monkeypatch):
    monkeypatch.setenv("DEPLOY_ID", "deploy-ut")
    deploy.reset_cache()
    try:
        data = TestClient(app).get("/auth/config").json()
        assert data["deploy_id"] == "deploy-ut"
    finally:
        deploy.reset_cache()
